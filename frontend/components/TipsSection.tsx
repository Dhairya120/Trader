"use client";

import { useEffect, useState } from "react";
import {
  API_URL,
  type AnalysisPayload,
  type Quote,
  type TipScanResponse,
  type TipVerificationResponse,
  type VerifiedTipPayload,
} from "../lib/types";

export type TrackedTip = VerifiedTipPayload & {
  id: string;
  status: "ACTIVE" | "TARGET_HIT" | "STOP_HIT";
  hitTargetIndex?: number; // 1, 2, or 3
  priceTrail: number[];
  resolvedAtIst?: string;
  resolvedPrice?: number;
  isPractice?: boolean;
};

type Props = {
  selected: Quote | null;
  quotesPool: Quote[];
  analysis: AnalysisPayload | null;
  timeframe: string;
  isSimulated: boolean;
};

const STORAGE_KEY = "terminal:tracked_tips_v2";

const INDEX_TARGETS = [
  { key: "SCAN_ALL", exchange: "ALL", tradingsymbol: "ALL", label: "All 3 (NIFTY / BANK / SENSEX)" },
  { key: "NSE:NIFTY 50", exchange: "NSE", tradingsymbol: "NIFTY 50", label: "NIFTY 50" },
  { key: "NSE:NIFTY BANK", exchange: "NSE", tradingsymbol: "NIFTY BANK", label: "NIFTY BANK" },
  { key: "BSE:SENSEX", exchange: "BSE", tradingsymbol: "SENSEX", label: "SENSEX" },
] as const;

function nowIstTime(): string {
  return new Intl.DateTimeFormat("en-IN", {
    timeZone: "Asia/Kolkata",
    hour: "numeric",
    minute: "2-digit",
    hour12: true,
  }).format(new Date());
}

/** Approximate European option delta-adjusted price move for live tracking when no live option feed is connected. */
function estimateOptionMark(tip: TrackedTip, spotNow: number, baseSpot: number): number {
  if (tip.optionType === "SPOT" || !tip.strike) return spotNow;
  const spotDiff = spotNow - baseSpot;
  const deltaApprox = tip.optionType === "CE" ? 0.52 : -0.48;
  const midEntry = (tip.entryLow + tip.entryHigh) / 2;
  return Math.max(1, Number((midEntry + spotDiff * deltaApprox).toFixed(1)));
}

export default function TipsSection({
  selected,
  quotesPool,
  analysis,
  timeframe,
  isSimulated,
}: Props) {
  const [tips, setTips] = useState<TrackedTip[]>([]);
  const [tipMode, setTipMode] = useState<"FNO" | "SPOT">("FNO");
  const [targetKey, setTargetKey] = useState<string>("SCAN_ALL");
  const [allowPractice, setAllowPractice] = useState(false);
  const [allowModerateRisk, setAllowModerateRisk] = useState(true);
  const [reports, setReports] = useState<TipVerificationResponse[]>([]);
  const [loading, setLoading] = useState(false);
  const [tipError, setTipError] = useState("");

  useEffect(() => {
    try {
      const raw = window.localStorage.getItem(STORAGE_KEY);
      if (raw) {
        const parsed = JSON.parse(raw);
        if (Array.isArray(parsed)) setTips(parsed);
      }
    } catch {
      // Ignore storage errors
    }
  }, []);

  useEffect(() => {
    try {
      window.localStorage.setItem(STORAGE_KEY, JSON.stringify(tips));
    } catch {
      // Ignore storage errors
    }
  }, [tips]);

  // Monitor live/updated quotes and update priceTrail + GREEN (TARGET_HIT) / RED (STOP_HIT)
  useEffect(() => {
    if (quotesPool.length === 0) return;
    setTips((prev) => {
      let changed = false;
      const next = prev.map((tip) => {
        if (tip.status !== "ACTIVE") return tip;
        const match = quotesPool.find(
          (q) => q.exchange === tip.exchange && q.tradingsymbol === tip.tradingsymbol,
        );
        const spotPx = match?.last_price ? Number(match.last_price) : NaN;
        if (!Number.isFinite(spotPx) || spotPx <= 0) return tip;

        const baseSpot = tip.strike ?? spotPx;
        const currentMark =
          tip.optionType === "SPOT" ? spotPx : estimateOptionMark(tip, spotPx, baseSpot);

        const lastTrail = tip.priceTrail[tip.priceTrail.length - 1];
        const nextTrail =
          lastTrail !== currentMark ? [...tip.priceTrail, currentMark].slice(-8) : tip.priceTrail;
        if (nextTrail !== tip.priceTrail) changed = true;

        const [t1, t2, t3] = tip.targets;
        if (tip.direction === "BUY") {
          if (currentMark >= t1) {
            changed = true;
            const hitIdx = currentMark >= t3 ? 3 : currentMark >= t2 ? 2 : 1;
            return {
              ...tip,
              priceTrail: nextTrail,
              status: "TARGET_HIT" as const,
              hitTargetIndex: hitIdx,
              resolvedAtIst: nowIstTime(),
              resolvedPrice: currentMark,
            };
          }
          if (currentMark <= tip.stopLoss) {
            changed = true;
            return {
              ...tip,
              priceTrail: nextTrail,
              status: "STOP_HIT" as const,
              resolvedAtIst: nowIstTime(),
              resolvedPrice: currentMark,
            };
          }
        } else {
          if (currentMark <= t1) {
            changed = true;
            const hitIdx = currentMark <= t3 ? 3 : currentMark <= t2 ? 2 : 1;
            return {
              ...tip,
              priceTrail: nextTrail,
              status: "TARGET_HIT" as const,
              hitTargetIndex: hitIdx,
              resolvedAtIst: nowIstTime(),
              resolvedPrice: currentMark,
            };
          }
          if (currentMark >= tip.stopLoss) {
            changed = true;
            return {
              ...tip,
              priceTrail: nextTrail,
              status: "STOP_HIT" as const,
              resolvedAtIst: nowIstTime(),
              resolvedPrice: currentMark,
            };
          }
        }
        return nextTrail !== tip.priceTrail ? { ...tip, priceTrail: nextTrail } : tip;
      });
      return changed ? next : prev;
    });
  }, [quotesPool]);

  const selectedCustomKey =
    selected &&
    !INDEX_TARGETS.some(
      (idx) => idx.exchange === selected.exchange && idx.tradingsymbol === selected.tradingsymbol,
    )
      ? `${selected.exchange}:${selected.tradingsymbol}`
      : null;

  const verifyAndGetTips = async () => {
    setTipError("");
    setLoading(true);
    try {
      let nextReports: TipVerificationResponse[] = [];
      if (targetKey === "SCAN_ALL") {
        const res = await fetch(`${API_URL}/api/tips/scan-indices`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            timeframe,
            mode: tipMode,
            allow_simulated: allowPractice,
            allow_moderate_risk: allowModerateRisk,
          }),
        });
        if (!res.ok) {
          const errBody = (await res.json().catch(() => ({}))) as { detail?: string };
          setTipError(errBody.detail ?? `Verification failed (HTTP ${res.status})`);
          return;
        }
        const scan = (await res.json()) as TipScanResponse;
        nextReports = scan.results;
      } else {
        const [ex, ...symParts] = targetKey.split(":");
        const sym = symParts.join(":");
        const res = await fetch(`${API_URL}/api/tips/verify`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            exchange: ex || selected?.exchange || "NSE",
            tradingsymbol: sym || selected?.tradingsymbol || "NIFTY 50",
            timeframe,
            mode: tipMode,
            allow_simulated: allowPractice,
            allow_moderate_risk: allowModerateRisk,
          }),
        });
        if (!res.ok) {
          const errBody = (await res.json().catch(() => ({}))) as { detail?: string };
          setTipError(errBody.detail ?? `Verification failed (HTTP ${res.status})`);
          return;
        }
        const single = (await res.json()) as TipVerificationResponse;
        nextReports = [single];
      }

      setReports(nextReports);

      const passedTips: TrackedTip[] = nextReports
        .filter((rep): rep is TipVerificationResponse & { tip: VerifiedTipPayload } => rep.tip !== null)
        .map((rep) => ({
          ...rep.tip,
          id: `tip-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`,
          status: "ACTIVE" as const,
          priceTrail: [rep.tip.entryLow],
          isPractice: rep.is_practice,
        }));

      if (passedTips.length > 0) {
        setTips((prev) => [...passedTips, ...prev].slice(0, 24));
      }
    } catch (err) {
      setTipError(err instanceof Error ? err.message : "Could not reach backend verification engine.");
    } finally {
      setLoading(false);
    }
  };

  const removeTip = (id: string) => {
    setTips((prev) => prev.filter((t) => t.id !== id));
  };

  const clearResolved = () => {
    setTips((prev) => prev.filter((t) => t.status === "ACTIVE"));
  };

  const hits = tips.filter((t) => t.status === "TARGET_HIT").length;
  const misses = tips.filter((t) => t.status === "STOP_HIT").length;
  const activeCount = tips.filter((t) => t.status === "ACTIVE").length;
  const actionLabel =
    targetKey === "SCAN_ALL"
      ? "Verify All 3 (NIFTY / BANK / SENSEX)"
      : `Verify & Get Tip (${targetKey.split(":")[1] ?? targetKey})`;

  return (
    <section className="glass-panel p-5">
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-white/[0.08] pb-4">
        <div>
          <div className="flex flex-wrap items-center gap-2.5">
            <h2 className="text-sm font-semibold tracking-wide text-white">
              Verified F&amp;O &amp; Index Tips
            </h2>
            <span className="rounded-full border border-up/40 bg-up/10 px-2.5 py-0.5 text-[10px] font-semibold text-up">
              8-GATE STRICT VERIFICATION
            </span>
            <span className="rounded-full border border-white/10 bg-white/5 px-2.5 py-0.5 text-[10px] text-white/60">
              {activeCount} Active · {hits} Target Hit · {misses} Stop Hit
            </span>
          </div>
          <p className="mt-1 text-xs text-white/50">
            Verifies <strong>NIFTY 50</strong>, <strong>NIFTY BANK</strong> &amp;{" "}
            <strong>SENSEX</strong> across 8 checks (Live Data, Session, Trend + Higher-TF, ADX &ge;
            20, 4/5 Indicator Alignment, Catalysts &amp; R:R). Refuses to issue a tip when unsafe.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <div className="flex rounded-xl border border-white/10 bg-white/[0.03] p-0.5 text-xs">
            <button
              type="button"
              onClick={() => setTipMode("FNO")}
              className={`rounded-lg px-2.5 py-1 font-medium transition-all ${
                tipMode === "FNO" ? "glass-pill-active" : "text-white/55 hover:text-white"
              }`}
            >
              F&amp;O (CE/PE)
            </button>
            <button
              type="button"
              onClick={() => setTipMode("SPOT")}
              className={`rounded-lg px-2.5 py-1 font-medium transition-all ${
                tipMode === "SPOT" ? "glass-pill-active" : "text-white/55 hover:text-white"
              }`}
            >
              Spot / Index
            </button>
          </div>
          {hits + misses > 0 ? (
            <button
              type="button"
              onClick={clearResolved}
              className="glass-btn px-3 py-2 text-xs text-white/65"
            >
              Clear Completed
            </button>
          ) : null}
          <button
            type="button"
            disabled={loading}
            onClick={() => void verifyAndGetTips()}
            className="btn-primary px-4 py-2 text-xs"
          >
            {loading ? "Verifying market..." : actionLabel}
          </button>
        </div>
      </div>

      {/* Index / Symbol Target Picker + Practice Toggle */}
      <div className="mt-3 flex flex-wrap items-center justify-between gap-2 text-xs">
        <div className="flex flex-wrap items-center gap-1.5">
          {INDEX_TARGETS.map((item) => (
            <button
              key={item.key}
              type="button"
              onClick={() => setTargetKey(item.key)}
              className={`rounded-lg px-2.5 py-1 text-xs font-medium transition-all ${
                targetKey === item.key ? "glass-pill-active" : "glass-btn"
              }`}
            >
              {item.label}
            </button>
          ))}
          {selectedCustomKey ? (
            <button
              type="button"
              onClick={() => setTargetKey(selectedCustomKey)}
              className={`rounded-lg px-2.5 py-1 text-xs font-medium transition-all ${
                targetKey === selectedCustomKey ? "glass-pill-active" : "glass-btn"
              }`}
            >
              Chart: {selected?.tradingsymbol}
            </button>
          ) : null}
        </div>

        <div className="flex flex-wrap items-center gap-4">
          <label className="flex cursor-pointer items-center gap-2 text-[11px] text-white/65">
            <input
              type="checkbox"
              checked={allowModerateRisk}
              onChange={(e) => setAllowModerateRisk(e.target.checked)}
              className="rounded border-slate-300 text-[#00b386] focus:ring-[#00b386]"
            />
            <span>
              Allow Moderate-Risk setups (borderline ADX &ge; 15 / R:R &ge; 1.2, tagged clearly)
            </span>
          </label>
          <label className="flex cursor-pointer items-center gap-2 text-[11px] text-white/55">
            <input
              type="checkbox"
              checked={allowPractice}
              onChange={(e) => setAllowPractice(e.target.checked)}
              className="rounded border-slate-300 text-[#00b386] focus:ring-[#00b386]"
            />
            <span>
              Practice mode (allows simulated feed)
            </span>
          </label>
        </div>
      </div>

      {isSimulated && !allowPractice ? (
        <div className="mt-3 rounded-xl border border-amber-300/40 bg-amber-400/10 px-3.5 py-2 text-xs text-amber-300">
          Feed is currently <strong>SIMULATED</strong> ({analysis?.freshness ?? "OFFLINE"}). Strict
          verification will rightly block real-money calls until live market data is connected.
        </div>
      ) : null}

      {tipError ? <p className="mt-3 text-xs text-down">{tipError}</p> : null}

      {/* Latest Verification Checklists (shows PASS/FAIL reasons transparently) */}
      {reports.length > 0 ? (
        <div
          className={`mt-4 grid gap-3 ${
            reports.length === 1 ? "grid-cols-1 max-w-2xl" : "md:grid-cols-3"
          }`}
        >
          {reports.map((rep) => {
            const isNoCall = rep.verdict === "NO_CALL";
            return (
              <div
                key={`rep-${rep.exchange}:${rep.tradingsymbol}`}
                className={`rounded-xl border p-3.5 text-xs ${
                  isNoCall
                    ? "border-amber-300/40 bg-amber-400/10"
                    : "border-emerald-400/40 bg-emerald-500/10"
                }`}
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex flex-wrap items-center gap-2">
                    <strong className="text-sm font-semibold">{rep.short_name}</strong>
                    {rep.expiry_label ? (
                      <span
                        className={`rounded-full border px-2 py-0.5 text-[10px] font-medium ${
                          rep.is_expiry_day
                            ? "border-amber-400/50 bg-amber-400/15 text-amber-300"
                            : "border-white/15 bg-white/5 text-white/65"
                        }`}
                      >
                        Exp {rep.expiry_label}
                      </span>
                    ) : null}
                  </div>
                  <span
                    className={`rounded-full border px-2 py-0.5 text-[10px] font-semibold ${
                      isNoCall
                        ? "border-down/40 bg-down/10 text-down"
                        : "border-up/40 bg-up/10 text-up"
                    }`}
                  >
                    {isNoCall ? "NO TIP (PROTECTED)" : rep.verdict.replace("_", " ")}
                  </span>
                </div>
                <p className="mt-1.5 text-[11px] font-medium text-white/75">{rep.summary}</p>
                <ul className="mt-2 space-y-1 text-[11px]">
                  {rep.checks.map((chk) => (
                    <li key={chk.id} className="flex items-start justify-between gap-2">
                      <span className={chk.passed ? "text-up font-medium" : "text-down font-medium"}>
                        {chk.passed ? "PASS" : "FAIL"} · {chk.label}
                      </span>
                      <span className="text-right text-[10px] text-white/55">{chk.detail}</span>
                    </li>
                  ))}
                </ul>
              </div>
            );
          })}
        </div>
      ) : null}

      {/* Issued & Tracked Verified Tip Cards */}
      {tips.length === 0 ? (
        <div className="glass-card mt-4 p-8 text-center">
          <div className="text-sm font-medium text-white/80">No verified tips issued yet</div>
          <p className="mt-1 text-xs text-white/45">
            Click <strong>{actionLabel}</strong> above. A call card appears only if all 8
            market &amp; technical verification checks pass.
          </p>
        </div>
      ) : (
        <div className="mt-4 grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
          {tips.map((tip) => {
            const cardTone =
              tip.status === "TARGET_HIT"
                ? "tip-card-win"
                : tip.status === "STOP_HIT"
                  ? "tip-card-loss"
                  : "tip-card-active";

            const badgeTone =
              tip.status === "TARGET_HIT"
                ? "border-emerald-400/50 bg-emerald-500/15 text-up"
                : tip.status === "STOP_HIT"
                  ? "border-rose-400/50 bg-rose-500/15 text-down"
                  : "border-sky-400/40 bg-sky-500/10 text-sky-300";

            const statusLabel =
              tip.status === "TARGET_HIT"
                ? `TARGET ${tip.hitTargetIndex ?? 1} HIT`
                : tip.status === "STOP_HIT"
                  ? "SL HIT (WRONG)"
                  : "WATCHING";

            return (
              <div key={tip.id} className={`rounded-2xl border p-4 transition-all ${cardTone}`}>
                <div className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-1.5 text-[11px] font-medium text-sky-300">
                    <span>#{tip.timeframe.toUpperCase()}</span>
                    {tip.isSimulated ? (
                      <span className="text-amber-300">#PRACTICE_SIMULATED</span>
                    ) : tip.riskLevel === "MODERATE" ? (
                      <span className="text-amber-300">#MODERATE_RISK</span>
                    ) : (
                      <span className="text-emerald-300">#VERIFIED_LIVE</span>
                    )}
                  </div>
                  <div className="flex items-center gap-1.5">
                    <span className={`rounded-full border px-2 py-0.5 text-[10px] font-semibold ${badgeTone}`}>
                      {statusLabel}
                    </span>
                    <button
                      type="button"
                      onClick={() => removeTip(tip.id)}
                      className="text-xs text-white/35 hover:text-white"
                      title="Remove tip"
                    >
                      ✕
                    </button>
                  </div>
                </div>

                <div className="tip-box-inner mt-2.5 space-y-1.5 rounded-xl border p-3 font-mono">
                  <div className="flex flex-wrap items-center justify-between gap-1.5">
                    <span className="text-sm font-bold tracking-wide text-white">
                      {tip.contractLabel} FROM {tip.entryLow}
                      {"//"}
                      {tip.entryHigh}
                    </span>
                    {tip.expiryLabel ? (
                      <span
                        className={`rounded border px-1.5 py-0.5 font-sans text-[10px] font-semibold ${
                          tip.isExpiryDay
                            ? "border-amber-400/50 bg-amber-400/15 text-amber-300"
                            : "border-white/15 bg-white/5 text-white/65"
                        }`}
                      >
                        Exp {tip.expiryLabel}
                      </span>
                    ) : null}
                  </div>
                  <div className="text-xs font-semibold text-up">
                    TARGET - {tip.targets.join("  ")}
                  </div>
                  <div className="text-xs font-semibold text-down">SL - {tip.stopLoss}</div>
                  {tip.riskNote ? (
                    <div className="pt-1 font-sans text-[11px] font-medium text-amber-300">
                      Moderate Risk: {tip.riskNote} (use smaller lot &amp; strict SL)
                    </div>
                  ) : null}
                </div>

                {tip.priceTrail.length > 0 ? (
                  <div className="mt-2.5 flex flex-wrap items-center gap-1">
                    {tip.priceTrail.map((px, idx) => (
                      <span
                        key={`${tip.id}-px-${idx}`}
                        className="num rounded-md border border-white/10 bg-white/5 px-1.5 py-0.5 text-[10px] text-white/80"
                      >
                        {px}
                      </span>
                    ))}
                  </div>
                ) : null}

                <div className="mt-2.5 flex items-center justify-between gap-2 text-[11px] text-white/50">
                  <span>{tip.basis}</span>
                  <span className="shrink-0">{tip.createdAtIst} IST</span>
                </div>

                {tip.resolvedAtIst ? (
                  <div className="mt-1 text-[10px] font-medium text-white/70">
                    Resolved at {tip.resolvedAtIst} IST @ {tip.resolvedPrice}
                  </div>
                ) : null}
              </div>
            );
          })}
        </div>
      )}

      <p className="mt-4 text-[11px] text-white/40">
        Disclaimer: Strict 8-gate technical &amp; event verification reduces weak/choppy setups,
        but no indicator or AI system can guarantee market outcomes. Always size risk responsibly.
      </p>
    </section>
  );
}
