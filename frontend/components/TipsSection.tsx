"use client";

import { useEffect, useState } from "react";
import { type AnalysisPayload, type Quote } from "../lib/types";

export type TrackedTip = {
  id: string;
  exchange: string;
  tradingsymbol: string;
  direction: "BUY" | "SELL";
  entry: number;
  target: number;
  stopLoss: number;
  createdAtIst: string;
  timeframe: string;
  basis: string;
  isSimulated: boolean;
  status: "ACTIVE" | "TARGET_HIT" | "STOP_HIT";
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

const STORAGE_KEY = "terminal:tracked_tips_v1";

function nowIstString(): string {
  return new Intl.DateTimeFormat("en-IN", {
    timeZone: "Asia/Kolkata",
    day: "2-digit",
    month: "short",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  }).format(new Date());
}

export default function TipsSection({
  selected,
  quotesPool,
  analysis,
  timeframe,
  isSimulated,
}: Props) {
  const [tips, setTips] = useState<TrackedTip[]>([]);
  const [tipError, setTipError] = useState("");

  // Load saved tips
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

  // Persist tips
  useEffect(() => {
    try {
      window.localStorage.setItem(STORAGE_KEY, JSON.stringify(tips));
    } catch {
      // Ignore storage errors
    }
  }, [tips]);

  // Monitor live/simulated price ticks and automatically mark GREEN (TARGET_HIT) or RED (STOP_HIT)
  useEffect(() => {
    if (quotesPool.length === 0) return;
    setTips((prev) => {
      let changed = false;
      const next = prev.map((tip) => {
        if (tip.status !== "ACTIVE") return tip;
        const match = quotesPool.find(
          (q) => q.exchange === tip.exchange && q.tradingsymbol === tip.tradingsymbol,
        );
        const livePx = match?.last_price ? Number(match.last_price) : NaN;
        if (!Number.isFinite(livePx) || livePx <= 0) return tip;

        if (tip.direction === "BUY") {
          if (livePx >= tip.target) {
            changed = true;
            return {
              ...tip,
              status: "TARGET_HIT" as const,
              resolvedAtIst: nowIstString(),
              resolvedPrice: livePx,
            };
          }
          if (livePx <= tip.stopLoss) {
            changed = true;
            return {
              ...tip,
              status: "STOP_HIT" as const,
              resolvedAtIst: nowIstString(),
              resolvedPrice: livePx,
            };
          }
        } else {
          if (livePx <= tip.target) {
            changed = true;
            return {
              ...tip,
              status: "TARGET_HIT" as const,
              resolvedAtIst: nowIstString(),
              resolvedPrice: livePx,
            };
          }
          if (livePx >= tip.stopLoss) {
            changed = true;
            return {
              ...tip,
              status: "STOP_HIT" as const,
              resolvedAtIst: nowIstString(),
              resolvedPrice: livePx,
            };
          }
        }
        return tip;
      });
      return changed ? next : prev;
    });
  }, [quotesPool]);

  const generateTip = () => {
    setTipError("");
    if (!selected || !selected.last_price || Number(selected.last_price) <= 0) {
      setTipError("Select an instrument with a valid price first.");
      return;
    }

    const entry = Number(selected.last_price);
    const atrRaw = Number(analysis?.indicators?.atr_14?.value ?? 0);
    const step = Number.isFinite(atrRaw) && atrRaw > 0 ? atrRaw : Math.max(entry * 0.004, 1);

    const trend = analysis?.structure?.trend ?? "sideways";
    const rsiVal = Number(analysis?.indicators?.rsi_14?.value ?? 50);
    const direction: "BUY" | "SELL" =
      trend === "downtrend" || (trend === "sideways" && rsiVal > 55) ? "SELL" : "BUY";

    // Use nearest support/resistance if available, otherwise ATR-scaled 1:2 R:R
    const stopDist = Number((step * 1.2).toFixed(2));
    const targetDist = Number((step * 2.4).toFixed(2));

    const stopLoss =
      direction === "BUY"
        ? Number((entry - stopDist).toFixed(2))
        : Number((entry + stopDist).toFixed(2));
    const target =
      direction === "BUY"
        ? Number((entry + targetDist).toFixed(2))
        : Number((entry - targetDist).toFixed(2));

    const basis = `Trend: ${trend} · RSI(14): ${Number.isFinite(rsiVal) ? rsiVal.toFixed(1) : "—"} · ATR(14): ${step.toFixed(2)}`;

    const newTip: TrackedTip = {
      id: `tip-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`,
      exchange: selected.exchange,
      tradingsymbol: selected.tradingsymbol,
      direction,
      entry,
      target,
      stopLoss,
      createdAtIst: nowIstString(),
      timeframe,
      basis,
      isSimulated,
      status: "ACTIVE",
    };

    setTips((prev) => [newTip, ...prev].slice(0, 24));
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
          <div className="flex items-center gap-2.5">
            <h2 className="text-sm font-semibold tracking-wide text-white">
              Live Tip Tracker &amp; Levels
            </h2>
            <span className="rounded-full border border-white/10 bg-white/5 px-2.5 py-0.5 text-[10px] text-white/60">
              {activeCount} Active · {hits} Target Hit · {misses} Stop Hit
            </span>
          </div>
          <p className="mt-1 text-xs text-white/50">
            Click <strong>Get Tip</strong> to generate Entry, Target &amp; Stop-Loss from current
            market structure. Cards automatically turn <span className="text-emerald-300">Green</span>{" "}
            if Target hits or <span className="text-rose-300">Red</span> if Stop-Loss hits.
          </p>
        </div>

        <div className="flex items-center gap-2">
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
            onClick={generateTip}
            className="rounded-xl border border-sky-400/50 bg-gradient-to-r from-sky-500/25 to-emerald-500/20 px-4 py-2 text-xs font-semibold text-white shadow-lg shadow-sky-500/10 transition-all hover:border-sky-300 hover:brightness-110"
          >
            + Get Tip ({selected?.tradingsymbol ?? "Select Symbol"})
          </button>
        </div>
      </div>

      {tipError ? <p className="mt-3 text-xs text-down">{tipError}</p> : null}

      {tips.length === 0 ? (
        <div className="glass-card mt-4 p-8 text-center">
          <div className="text-sm font-medium text-white/80">No tips generated yet</div>
          <p className="mt-1 text-xs text-white/45">
            Click <strong>+ Get Tip</strong> above to generate a tracked call with time, entry,
            target, and stop-loss.
          </p>
        </div>
      ) : (
        <div className="mt-4 grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
          {tips.map((tip) => {
            const cardTone =
              tip.status === "TARGET_HIT"
                ? "border-emerald-400/60 bg-emerald-500/15 shadow-[0_0_24px_rgba(16,185,129,0.16)]"
                : tip.status === "STOP_HIT"
                  ? "border-rose-400/60 bg-rose-500/15 shadow-[0_0_24px_rgba(244,63,94,0.16)]"
                  : "border-white/10 bg-white/[0.04]";

            const badgeTone =
              tip.status === "TARGET_HIT"
                ? "border-emerald-400/50 bg-emerald-400/20 text-emerald-200"
                : tip.status === "STOP_HIT"
                  ? "border-rose-400/50 bg-rose-400/20 text-rose-200"
                  : "border-sky-400/40 bg-sky-400/15 text-sky-200";

            const statusLabel =
              tip.status === "TARGET_HIT"
                ? "TARGET HIT"
                : tip.status === "STOP_HIT"
                  ? "STOP HIT (WRONG)"
                  : "WATCHING";

            const liveMatch = quotesPool.find(
              (q) => q.exchange === tip.exchange && q.tradingsymbol === tip.tradingsymbol,
            );

            return (
              <div
                key={tip.id}
                className={`rounded-2xl border p-4 backdrop-blur-md transition-all ${cardTone}`}
              >
                <div className="flex items-start justify-between gap-2">
                  <div>
                    <div className="flex items-center gap-2">
                      <span className="text-sm font-semibold text-white">
                        {tip.exchange}:{tip.tradingsymbol}
                      </span>
                      <span
                        className={`rounded-full px-2 py-0.5 text-[10px] font-semibold ${
                          tip.direction === "BUY"
                            ? "bg-emerald-400/20 text-emerald-300"
                            : "bg-rose-400/20 text-rose-300"
                        }`}
                      >
                        {tip.direction}
                      </span>
                    </div>
                    <div className="mt-0.5 text-[11px] text-white/50">
                      {tip.createdAtIst} IST · {tip.timeframe}
                      {tip.isSimulated ? " · SIMULATED" : ""}
                    </div>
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

                <div className="mt-3 grid grid-cols-3 gap-2 rounded-xl border border-white/[0.07] bg-black/25 p-2.5 text-xs">
                  <div>
                    <div className="text-[10px] uppercase tracking-wider text-white/45">Entry</div>
                    <div className="num mt-0.5 font-semibold text-white">{tip.entry}</div>
                  </div>
                  <div>
                    <div className="text-[10px] uppercase tracking-wider text-emerald-300/75">
                      Target
                    </div>
                    <div className="num mt-0.5 font-semibold text-emerald-300">{tip.target}</div>
                  </div>
                  <div>
                    <div className="text-[10px] uppercase tracking-wider text-rose-300/75">
                      Stop-Loss
                    </div>
                    <div className="num mt-0.5 font-semibold text-rose-300">{tip.stopLoss}</div>
                  </div>
                </div>

                <div className="mt-2.5 flex items-center justify-between text-[11px] text-white/55">
                  <span className="truncate">{tip.basis}</span>
                  {liveMatch?.last_price ? (
                    <span className="num ml-2 shrink-0 text-white/80">
                      Now: {liveMatch.last_price}
                    </span>
                  ) : null}
                </div>

                {tip.resolvedAtIst ? (
                  <div className="mt-1.5 text-[10px] text-white/60">
                    Resolved at {tip.resolvedAtIst} IST @ {tip.resolvedPrice}
                  </div>
                ) : null}
              </div>
            );
          })}
        </div>
      )}

      <p className="mt-4 text-[11px] text-white/40">
        Disclaimer: Technical analysis levels for research &amp; simulation only — not investment
        advice or guaranteed returns.
      </p>
    </section>
  );
}

