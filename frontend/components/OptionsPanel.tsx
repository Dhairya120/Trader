"use client";

import { type FormEvent, useEffect, useState } from "react";
import {
  API_URL,
  fetchJson,
  type OptionsAnalyzeResponse,
  type OptionsConfigResponse,
  type Quote,
} from "../lib/types";

type Props = {
  selected: Quote | null;
};

type LiveChainRow = {
  strike: number;
  call_ltp: number | null;
  call_oi: number;
  call_iv: number | null;
  put_ltp: number | null;
  put_oi: number;
  put_iv: number | null;
};

type LiveChainPayload = {
  status: string;
  exchange?: string;
  tradingsymbol?: string;
  underlying_ltp?: number | null;
  expiry?: { expiry_label?: string } | null;
  rows: LiveChainRow[];
};

export default function OptionsPanel({ selected }: Props) {
  const [config, setConfig] = useState<OptionsConfigResponse | null>(null);
  const [liveChain, setLiveChain] = useState<LiveChainPayload | null>(null);
  const [spotInput, setSpotInput] = useState("24000");
  const [strikeInput, setStrikeInput] = useState("24000");
  const [daysInput, setDaysInput] = useState("7");
  const [optionType, setOptionType] = useState<"CE" | "PE">("CE");
  const [side, setSide] = useState<"BUY" | "SELL">("BUY");
  const [volPctInput, setVolPctInput] = useState("16");
  const [marketPriceInput, setMarketPriceInput] = useState("");
  const [lotSizeInput, setLotSizeInput] = useState("25");
  const [result, setResult] = useState<OptionsAnalyzeResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    void fetchJson<OptionsConfigResponse>(`${API_URL}/api/options/config`)
      .then(setConfig)
      .catch(() => undefined);
  }, []);

  useEffect(() => {
    const ex = selected?.exchange ?? "NSE";
    const sym = selected?.tradingsymbol ?? "NIFTY 50";
    void fetchJson<LiveChainPayload>(
      `${API_URL}/api/options/chain/live?exchange=${encodeURIComponent(ex)}&tradingsymbol=${encodeURIComponent(sym)}`,
    )
      .then(setLiveChain)
      .catch(() => setLiveChain(null));
  }, [selected?.exchange, selected?.tradingsymbol]);

  useEffect(() => {
    if (selected?.last_price && Number(selected.last_price) > 0) {
      const px = Number(selected.last_price);
      setSpotInput(String(px));
      setStrikeInput(String(Math.round(px / 50) * 50));
    }
  }, [selected?.tradingsymbol, selected?.last_price]);

  async function runAnalyze(e?: FormEvent) {
    e?.preventDefault();
    setLoading(true);
    setError("");
    try {
      const spot = Number(spotInput);
      const strike = Number(strikeInput);
      const days = Number(daysInput);
      const vol = Number(volPctInput) / 100;
      const mkt = marketPriceInput.trim() ? Number(marketPriceInput) : null;
      const lotSize = Math.max(1, Number(lotSizeInput) || 1);

      const res = await fetch(`${API_URL}/api/options/analyze`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          spot,
          strike,
          days_to_expiry: days,
          option_type: optionType,
          volatility: vol,
          market_price: mkt,
          lot_size: lotSize,
          legs: [
            {
              option_type: optionType,
              side,
              strike,
              premium: mkt ?? Math.max(1, Math.round(spot * 0.01)),
              quantity: 1,
            },
          ],
        }),
      });
      if (!res.ok) {
        const body = (await res.json()) as { detail?: string };
        setError(body.detail ?? `HTTP ${res.status}`);
        return;
      }
      const data = (await res.json()) as OptionsAnalyzeResponse;
      setResult(data);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to compute options analytics");
    } finally {
      setLoading(false);
    }
  }

  const disclosures = result?.disclosures ?? config?.disclosures ?? [
    "Options analytics are mathematical estimates only — not investment advice or guaranteed F&O signals.",
    "Time decay (Theta) erodes long option value daily and accelerates sharply into weekly/monthly expiry.",
    "Open Interest (OI), PCR, and Max Pain reflect positioning and do not guarantee future price direction.",
  ];

  return (
    <section className="glass-panel mx-4 mb-6 p-4 text-xs">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-white/[0.08] pb-3">
        <div className="flex flex-wrap items-center gap-2">
          <strong className="uppercase tracking-widest text-white/60">
            Options Analytics (Math Only · NSE European BSM)
          </strong>
          <span className="rounded-full border border-white/15 bg-white/5 px-2 py-0.5 text-[10px] text-white/55">
            Chain Feed: {config?.chain_feed_status ?? "UNAVAILABLE"}
          </span>
          {result ? (
            <span className="rounded-full border border-sky-400/40 bg-sky-400/10 px-2 py-0.5 text-[10px] text-sky-300">
              Greeks: {result.provenance.provenance}
            </span>
          ) : null}
        </div>
        <span className="text-[11px] text-white/45">
          {config
            ? `r=${(config.risk_free_rate * 100).toFixed(2)}% · q=${(config.dividend_yield * 100).toFixed(2)}% · Basis ${config.day_count_basis}d`
            : "Basis 365d · IST 15:30 expiry"}
        </span>
      </div>

      <div
        className={`mt-3 rounded-xl border px-3 py-2 text-[11px] ${
          config?.chain_feed_status === "ACTIVE"
            ? "border-up/40 bg-up/10 text-up"
            : "border-amber-300/25 bg-amber-400/10 text-amber-200"
        }`}
      >
        <strong>Option Chain Status: {config?.chain_feed_status ?? "UNAVAILABLE"}</strong> —{" "}
        {config?.chain_feed_reason ??
          "Live NSE/BSE option chain OI, PCR, and Max Pain require a live F&O feed. BSM pricing, Greeks, IV solver, and payoff math below are active."}
      </div>

      {liveChain?.status === "LIVE" && liveChain.rows.length > 0 ? (
        <div className="mt-3 overflow-x-auto rounded-xl border border-white/10">
          <div className="flex items-center justify-between border-b border-white/10 px-3 py-2 text-[11px]">
            <span className="font-semibold">
              Live Option Chain: {liveChain.tradingsymbol} ({liveChain.expiry?.expiry_label ?? "Current Expiry"})
            </span>
            <span className="num text-white/60">Spot: {liveChain.underlying_ltp ?? spotInput}</span>
          </div>
          <table className="w-full text-right text-[11px]">
            <thead>
              <tr className="border-b border-white/10 text-white/50">
                <th className="px-2.5 py-1.5">Call OI</th>
                <th className="px-2.5 py-1.5">Call LTP</th>
                <th className="px-2.5 py-1.5 text-center">Strike</th>
                <th className="px-2.5 py-1.5">Put LTP</th>
                <th className="px-2.5 py-1.5">Put OI</th>
              </tr>
            </thead>
            <tbody>
              {liveChain.rows.map((r) => (
                <tr key={r.strike} className="border-b border-white/[0.06] last:border-b-0">
                  <td className="num px-2.5 py-1 text-white/60">{r.call_oi.toLocaleString()}</td>
                  <td className="num px-2.5 py-1 font-semibold text-up">{r.call_ltp ?? "—"}</td>
                  <td className="num px-2.5 py-1 text-center font-bold">{r.strike}</td>
                  <td className="num px-2.5 py-1 font-semibold text-down">{r.put_ltp ?? "—"}</td>
                  <td className="num px-2.5 py-1 text-white/60">{r.put_oi.toLocaleString()}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : null}

      <form onSubmit={(e) => void runAnalyze(e)} className="mt-3 grid gap-2.5 sm:grid-cols-4 lg:grid-cols-8">
        <label className="block">
          <span className="text-[10px] text-white/50">Spot</span>
          <input
            value={spotInput}
            onChange={(e) => setSpotInput(e.target.value)}
            className="num glass-input mt-1 w-full px-2.5 py-1.5"
          />
        </label>
        <label className="block">
          <span className="text-[10px] text-white/50">Strike</span>
          <input
            value={strikeInput}
            onChange={(e) => setStrikeInput(e.target.value)}
            className="num glass-input mt-1 w-full px-2.5 py-1.5"
          />
        </label>
        <label className="block">
          <span className="text-[10px] text-white/50">Days to Exp</span>
          <input
            value={daysInput}
            onChange={(e) => setDaysInput(e.target.value)}
            className="num glass-input mt-1 w-full px-2.5 py-1.5"
          />
        </label>
        <label className="block">
          <span className="text-[10px] text-white/50">Type</span>
          <select
            value={optionType}
            onChange={(e) => setOptionType(e.target.value as "CE" | "PE")}
            className="glass-input mt-1 w-full px-2.5 py-1.5"
          >
            <option value="CE" className="glass-option">CE (Call)</option>
            <option value="PE" className="glass-option">PE (Put)</option>
          </select>
        </label>
        <label className="block">
          <span className="text-[10px] text-white/50">IV % (if no price)</span>
          <input
            value={volPctInput}
            onChange={(e) => setVolPctInput(e.target.value)}
            className="num glass-input mt-1 w-full px-2.5 py-1.5"
          />
        </label>
        <label className="block">
          <span className="text-[10px] text-white/50">Mkt Price (solve IV)</span>
          <input
            value={marketPriceInput}
            onChange={(e) => setMarketPriceInput(e.target.value)}
            placeholder="Optional"
            className="num glass-input mt-1 w-full px-2.5 py-1.5 placeholder:text-white/30"
          />
        </label>
        <label className="block">
          <span className="text-[10px] text-white/50">Side / Lot</span>
          <div className="mt-1 flex gap-1">
            <select
              value={side}
              onChange={(e) => setSide(e.target.value as "BUY" | "SELL")}
              className="glass-input px-1.5 py-1.5"
            >
              <option value="BUY" className="glass-option">BUY</option>
              <option value="SELL" className="glass-option">SELL</option>
            </select>
            <input
              value={lotSizeInput}
              onChange={(e) => setLotSizeInput(e.target.value)}
              className="num glass-input w-full px-2 py-1.5"
            />
          </div>
        </label>
        <div className="flex items-end">
          <button
            type="submit"
            disabled={loading}
            className="glass-pill-active w-full rounded-lg px-3 py-1.5 font-medium transition-all hover:brightness-110"
          >
            {loading ? "Computing..." : "Compute BSM"}
          </button>
        </div>
      </form>

      {error ? <p className="mt-2 text-down">{error}</p> : null}

      {result ? (
        <div className="mt-4 grid gap-3 md:grid-cols-2">
          <div className="glass-card p-3">
            <div className="flex items-center justify-between text-[11px] uppercase tracking-wider text-white/50">
              <span>BSM Fair Value &amp; Greeks</span>
              <span>IV {(result.volatility_used * 100).toFixed(2)}%</span>
            </div>
            <div className="mt-2 grid grid-cols-3 gap-2 sm:grid-cols-4">
              <div>
                <div className="text-[10px] text-white/45">Fair Price</div>
                <div className="num text-sm font-semibold text-white">₹{result.greeks.price.toFixed(2)}</div>
              </div>
              <div>
                <div className="text-[10px] text-white/45">Intrinsic</div>
                <div className="num text-sm text-white/85">₹{result.greeks.intrinsic_value.toFixed(2)}</div>
              </div>
              <div>
                <div className="text-[10px] text-white/45">Extrinsic</div>
                <div className="num text-sm text-white/85">₹{result.greeks.extrinsic_value.toFixed(2)}</div>
              </div>
              <div>
                <div className="text-[10px] text-white/45">Delta</div>
                <div className="num text-sm text-white/90">{result.greeks.delta.toFixed(4)}</div>
              </div>
              <div>
                <div className="text-[10px] text-white/45">Gamma</div>
                <div className="num text-sm text-white/90">{result.greeks.gamma.toFixed(6)}</div>
              </div>
              <div>
                <div className="text-[10px] text-white/45">Theta / day</div>
                <div className="num text-sm text-down">{result.greeks.theta_per_day.toFixed(2)}</div>
              </div>
              <div>
                <div className="text-[10px] text-white/45">Vega / 1%</div>
                <div className="num text-sm text-white/90">{result.greeks.vega_per_1pct.toFixed(2)}</div>
              </div>
              <div>
                <div className="text-[10px] text-white/45">Rho / 1%</div>
                <div className="num text-sm text-white/90">{result.greeks.rho_per_1pct.toFixed(2)}</div>
              </div>
            </div>
            {result.iv ? (
              <div className="mt-2 text-[11px] text-white/60">
                IV Solver:{" "}
                {result.iv.status === "OK"
                  ? `${result.iv.iv_pct}% (${result.iv.method}, ${result.iv.iterations} iters)`
                  : `UNAVAILABLE (${result.iv.reason})`}
              </div>
            ) : null}
          </div>

          <div className="glass-card p-3">
            <div className="text-[11px] uppercase tracking-wider text-white/50">
              Single-Leg Expiry Payoff Summary
            </div>
            {result.payoff ? (
              <div className="mt-2 grid grid-cols-2 gap-2 sm:grid-cols-4">
                <div>
                  <div className="text-[10px] text-white/45">Net Cashflow</div>
                  <div className="num text-sm text-white/90">₹{result.payoff.net_cashflow_inr}</div>
                </div>
                <div>
                  <div className="text-[10px] text-white/45">Max Profit</div>
                  <div className="num text-sm text-up">
                    {typeof result.payoff.max_profit_inr === "number"
                      ? `₹${result.payoff.max_profit_inr}`
                      : result.payoff.max_profit_inr}
                  </div>
                </div>
                <div>
                  <div className="text-[10px] text-white/45">Max Loss</div>
                  <div className="num text-sm text-down">
                    {typeof result.payoff.max_loss_inr === "number"
                      ? `₹${result.payoff.max_loss_inr}`
                      : result.payoff.max_loss_inr}
                  </div>
                </div>
                <div>
                  <div className="text-[10px] text-white/45">Breakeven(s)</div>
                  <div className="num text-sm text-white/90">
                    {result.payoff.breakevens.length ? result.payoff.breakevens.join(", ") : "—"}
                  </div>
                </div>
              </div>
            ) : null}
            <div className="mt-2 text-[11px] text-white/45">
              PCR / OI Change / Max Pain: <strong>UNAVAILABLE</strong> (awaiting live option chain feed)
            </div>
          </div>
        </div>
      ) : null}

      <div className="glass-card mt-3 p-3 text-[11px] text-white/55">
        <div className="font-semibold uppercase tracking-wider text-amber-300/90">
          Mandatory Options &amp; OI Risk Disclosures
        </div>
        <ul className="mt-1 list-inside list-disc space-y-0.5">
          {disclosures.map((item) => (
            <li key={item}>{item}</li>
          ))}
        </ul>
      </div>
    </section>
  );
}

