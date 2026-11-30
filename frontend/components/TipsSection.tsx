"use client";

import { useEffect, useState } from "react";
import { API_URL, type AnalysisPayload, type OptionsAnalyzeResponse, type Quote } from "../lib/types";

export type TrackedTip = {
  id: string;
  exchange: string;
  tradingsymbol: string;
  contractLabel: string; // e.g. "NIFTY 24000 CE"
  optionType: "CE" | "PE" | "SPOT";
  strike?: number;
  direction: "BUY" | "SELL";
  entryLow: number;
  entryHigh: number;
  targets: [number, number, number];
  stopLoss: number;
  createdAtIst: string;
  timeframe: string;
  basis: string;
  isSimulated: boolean;
  status: "ACTIVE" | "TARGET_HIT" | "STOP_HIT";
  hitTargetIndex?: number; // 1, 2, or 3
  priceTrail: number[];
  resolvedAtIst?: string;
  resolvedPrice?: number;
};

type Props = {
  selected: Quote | null;
  quotesPool: Quote[];
  analysis: AnalysisPayload | null;
  timeframe: string;
  isSimulated: boolean;
};

const STORAGE_KEY = "terminal:tracked_tips_v2";

function nowIstTime(): string {
  return new Intl.DateTimeFormat("en-IN", {
    timeZone: "Asia/Kolkata",
    hour: "numeric",
    minute: "2-digit",
    hour12: true,
  }).format(new Date());
}

function strikeStepFor(symbol: string): number {
  const upper = symbol.toUpperCase();
  if (upper.includes("BANK") || upper.includes("SENSEX")) return 100;
  if (upper.includes("NIFTY")) return 50;
  return 10;
}

function shortUnderlyingName(symbol: string): string {
  const upper = symbol.toUpperCase();
  if (upper === "NIFTY 50") return "NIFTY";
  if (upper === "NIFTY BANK") return "BANKNIFTY";
  return upper;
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

  // Monitor price updates and update priceTrail + GREEN (TARGET_HIT) / RED (STOP_HIT)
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

  const generateTip = async () => {
    setTipError("");
    if (!selected || !selected.last_price || Number(selected.last_price) <= 0) {
      setTipError("Select an instrument with a valid price first.");
      return;
    }

    setLoading(true);
    try {
      const spot = Number(selected.last_price);
      const trend = analysis?.structure?.trend ?? "sideways";
      const rsiVal = Number(analysis?.indicators?.rsi_14?.value ?? 50);
      const atrRaw = Number(analysis?.indicators?.atr_14?.value ?? 0);
      const atr = Number.isFinite(atrRaw) && atrRaw > 0 ? atrRaw : Math.max(spot * 0.004, 1);

      if (tipMode === "FNO") {
        const optType: "CE" | "PE" =
          trend === "downtrend" || (trend === "sideways" && rsiVal > 55) ? "PE" : "CE";
        const step = strikeStepFor(selected.tradingsymbol);
        const strike = Math.round(spot / step) * step;

        let fairPrem = Math.max(30, Math.round(spot * 0.0045));
        try {
          const res = await fetch(`${API_URL}/api/options/analyze`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              spot,
              strike,
              days_to_expiry: 4,
              option_type: optType,
              volatility: 0.14,
            }),
          });
          if (res.ok) {
            const body = (await res.json()) as OptionsAnalyzeResponse;
            if (body.greeks?.price > 5) {
              fairPrem = Math.round(body.greeks.price);
            }
          }
        } catch {
          // Fall back to baseline estimate if backend temporarily unreachable
        }

        const entryLow = Math.max(10, fairPrem - 2);
        const entryHigh = entryLow + 5;
        const t1 = Math.round(entryHigh * 1.12);
        const t2 = Math.round(entryHigh * 1.25);
        const t3 = Math.round(entryHigh * 1.45);
        const sl = Math.max(5, Math.round(entryLow * 0.65));

        const newTip: TrackedTip = {
          id: `tip-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`,
          exchange: selected.exchange,
          tradingsymbol: selected.tradingsymbol,
          contractLabel: `${shortUnderlyingName(selected.tradingsymbol)} ${strike} ${optType}`,
          optionType: optType,
          strike,
          direction: "BUY",
          entryLow,
          entryHigh,
          targets: [t1, t2, t3],
          stopLoss: sl,
          createdAtIst: nowIstTime(),
          timeframe,
          basis: `${trend} · RSI ${Number.isFinite(rsiVal) ? rsiVal.toFixed(1) : "—"} · BSM 4d`,
          isSimulated,
          status: "ACTIVE",
          priceTrail: [entryLow],
        };
        setTips((prev) => [newTip, ...prev].slice(0, 24));
      } else {
        const direction: "BUY" | "SELL" =
          trend === "downtrend" || (trend === "sideways" && rsiVal > 55) ? "SELL" : "BUY";
        const sign = direction === "BUY" ? 1 : -1;
        const entryLow = Number(spot.toFixed(2));
        const entryHigh = Number((spot + sign * atr * 0.15).toFixed(2));
        const t1 = Number((spot + sign * atr * 1.2).toFixed(2));
        const t2 = Number((spot + sign * atr * 2.0).toFixed(2));
        const t3 = Number((spot + sign * atr * 3.0).toFixed(2));
        const sl = Number((spot - sign * atr * 1.1).toFixed(2));

        const newTip: TrackedTip = {
          id: `tip-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`,
          exchange: selected.exchange,
          tradingsymbol: selected.tradingsymbol,
          contractLabel: `${shortUnderlyingName(selected.tradingsymbol)} ${direction}`,
          optionType: "SPOT",
          direction,
          entryLow,
          entryHigh,
          targets: [t1, t2, t3],
          stopLoss: sl,
          createdAtIst: nowIstTime(),
          timeframe,
          basis: `${trend} · RSI ${Number.isFinite(rsiVal) ? rsiVal.toFixed(1) : "—"} · ATR ${atr.toFixed(1)}`,
          isSimulated,
          status: "ACTIVE",
          priceTrail: [entryLow],
        };
        setTips((prev) => [newTip, ...prev].slice(0, 24));
      }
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

  return (
    <section className="glass-panel p-5">
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-white/[0.08] pb-4">
        <div>
          <div className="flex flex-wrap items-center gap-2.5">
            <h2 className="text-sm font-semibold tracking-wide text-white">
              F&amp;O &amp; Intraday Tips Feed
            </h2>
            <span className="rounded-full border border-white/10 bg-white/5 px-2.5 py-0.5 text-[10px] text-white/60">
              {activeCount} Active · {hits} Target Hit · {misses} Stop Hit
            </span>
          </div>
          <p className="mt-1 text-xs text-white/50">
            Click <strong>+ Get Tip</strong> for a CE/PE or Spot call with Entry range, 3 Targets
            &amp; Stop-Loss. Turns <span className="text-emerald-300">Green</span> when Target hits
            and <span className="text-rose-300">Red</span> when SL hits.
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
              Spot / Stock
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
            onClick={() => void generateTip()}
            className="rounded-xl border border-sky-400/50 bg-gradient-to-r from-sky-500/25 to-emerald-500/20 px-4 py-2 text-xs font-semibold text-white shadow-lg shadow-sky-500/10 transition-all hover:border-sky-300 hover:brightness-110 disabled:opacity-50"
          >
            {loading ? "Generating..." : `+ Get Tip (${shortUnderlyingName(selected?.tradingsymbol ?? "NIFTY 50")})`}
          </button>
        </div>
      </div>

      {tipError ? <p className="mt-3 text-xs text-down">{tipError}</p> : null}

      {tips.length === 0 ? (
        <div className="glass-card mt-4 p-8 text-center">
          <div className="text-sm font-medium text-white/80">No tips generated yet</div>
          <p className="mt-1 text-xs text-white/45">
            Click <strong>+ Get Tip</strong> above to generate an F&amp;O CE/PE or Spot call card.
          </p>
        </div>
      ) : (
        <div className="mt-4 grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
          {tips.map((tip) => {
            const cardTone =
              tip.status === "TARGET_HIT"
                ? "border-emerald-400/60 bg-emerald-500/15 shadow-[0_0_24px_rgba(16,185,129,0.18)]"
                : tip.status === "STOP_HIT"
                  ? "border-rose-400/60 bg-rose-500/15 shadow-[0_0_24px_rgba(244,63,94,0.18)]"
                  : "border-white/10 bg-white/[0.04]";

            const badgeTone =
              tip.status === "TARGET_HIT"
                ? "border-emerald-400/50 bg-emerald-400/20 text-emerald-200"
                : tip.status === "STOP_HIT"
                  ? "border-rose-400/50 bg-rose-400/20 text-rose-200"
                  : "border-sky-400/40 bg-sky-400/15 text-sky-200";

            const statusLabel =
              tip.status === "TARGET_HIT"
                ? `TARGET ${tip.hitTargetIndex ?? 1} HIT`
                : tip.status === "STOP_HIT"
                  ? "SL HIT (WRONG)"
                  : "WATCHING";

            return (
              <div
                key={tip.id}
                className={`rounded-2xl border p-4 backdrop-blur-md transition-all ${cardTone}`}
              >
                <div className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-1.5 text-[11px] font-medium text-sky-300">
                    <span>#{tip.timeframe.toUpperCase()}</span>
                    {tip.isSimulated ? (
                      <span className="text-amber-300">#SIMULATED</span>
                    ) : (
                      <span className="text-emerald-300">#LIVE</span>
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

                <div className="mt-2.5 space-y-1.5 rounded-xl border border-white/[0.07] bg-black/25 p-3 font-mono">
                  <div className="text-sm font-bold tracking-wide text-white">
                    {tip.contractLabel} FROM {tip.entryLow}
                    {"//"}
                    {tip.entryHigh}
                  </div>
                  <div className="text-xs font-semibold text-emerald-300">
                    TARGET - {tip.targets.join("  ")}
                  </div>
                  <div className="text-xs font-semibold text-rose-300">
                    SL - {tip.stopLoss}
                  </div>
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

                <div className="mt-2.5 flex items-center justify-between text-[11px] text-white/50">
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
        Disclaimer: Mathematical BSM/indicator levels for research &amp; simulation only — not
        SEBI-registered investment advice or guaranteed accuracy.
      </p>
    </section>
  );
}
