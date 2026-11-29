"use client";

import { type FormEvent, useCallback, useEffect, useState } from "react";
import {
  API_URL,
  type BacktestRun,
  type CorporateActionItem,
  fetchJson,
  type JournalAnalytics,
  type JournalEntry,
  type PaperStats,
  type PaperTrade,
  type Quote,
  type RiskConfig,
  type RiskState,
  type ScenarioResponse,
  type SetupValidationReport,
  type TradeSetup,
} from "../lib/types";

type Props = {
  selected: Quote | null;
  timeframe: string;
  onSelectSetup?: (setup: TradeSetup | null) => void;
};

const INTRADAY_LIST = [
  "opening_range_breakout",
  "first_15m_range",
  "vwap_breakout",
  "sr_breakout",
  "trend_continuation",
  "pullback",
  "momentum",
  "volume_breakout",
  "reversal",
  "gap_up_down",
];
const SWING_LIST = ["sr_breakout", "trend_continuation", "pullback", "momentum", "reversal"];

export default function Phase45Panels({ selected, timeframe, onSelectSetup }: Props) {
  const [riskConfig, setRiskConfig] = useState<RiskConfig | null>(null);
  const [riskState, setRiskState] = useState<RiskState | null>(null);
  const [capitalInput, setCapitalInput] = useState("100000");
  const [riskPctInput, setRiskPctInput] = useState("1.0");
  const [dailyLossInput, setDailyLossInput] = useState("2000");
  const [maxTradesInput, setMaxTradesInput] = useState("3");

  const [sizeEntry, setSizeEntry] = useState("100");
  const [sizeStop, setSizeStop] = useState("98");
  const [sizeTarget, setSizeTarget] = useState("104");
  const [sizeResult, setSizeResult] = useState<string>("");

  const [setupStyle, setSetupStyle] = useState<"intraday" | "swing">("intraday");
  const [setupType, setSetupType] = useState("sr_breakout");
  const [setups, setSetups] = useState<TradeSetup[]>([]);
  const [setupValidation, setSetupValidation] = useState<SetupValidationReport | null>(null);
  const [showRuleValidation, setShowRuleValidation] = useState(true);

  const [trades, setTrades] = useState<PaperTrade[]>([]);
  const [paperStats, setPaperStats] = useState<PaperStats | null>(null);
  const [paperError, setPaperError] = useState("");

  const [journal, setJournal] = useState<JournalEntry[]>([]);
  const [analytics, setAnalytics] = useState<JournalAnalytics | null>(null);
  const [journalNotes, setJournalNotes] = useState("");
  const [journalEmotion, setJournalEmotion] = useState("");

  const [backtests, setBacktests] = useState<BacktestRun[]>([]);
  const [scenarios, setScenarios] = useState<ScenarioResponse | null>(null);
  const [corpActions, setCorpActions] = useState<CorporateActionItem[]>([]);
  const [corpType, setCorpType] = useState<"split" | "bonus" | "dividend">("split");
  const [corpDate, setCorpDate] = useState("2026-01-15");
  const [corpRatioNum, setCorpRatioNum] = useState("2");
  const [corpRatioDen, setCorpRatioDen] = useState("1");
  const [corpStatus, setCorpStatus] = useState("");

  const loadAll = useCallback(async () => {
    const [cfgRes, stRes, setupRes, paperRes, journalRes, btRes, valRes] = await Promise.allSettled([
      fetchJson<RiskConfig>(`${API_URL}/api/risk/config`),
      fetchJson<RiskState>(`${API_URL}/api/risk/state`),
      fetchJson<{ setups: TradeSetup[]; validation?: SetupValidationReport | null }>(`${API_URL}/api/setups`),
      fetchJson<{ trades: PaperTrade[]; stats: PaperStats }>(`${API_URL}/api/paper/trades`),
      fetchJson<{ entries: JournalEntry[]; analytics: JournalAnalytics }>(`${API_URL}/api/journal`),
      fetchJson<{ runs: BacktestRun[] }>(`${API_URL}/api/backtests`),
      fetchJson<SetupValidationReport>(`${API_URL}/api/setups/validation`),
    ]);
    if (cfgRes.status === "fulfilled") {
      const parsedCfg = cfgRes.value;
      setRiskConfig(parsedCfg);
      setCapitalInput(parsedCfg.capital);
      setRiskPctInput(parsedCfg.risk_per_trade_pct);
      setDailyLossInput(parsedCfg.max_daily_loss_inr);
      setMaxTradesInput(String(parsedCfg.max_trades_per_day));
    }
    if (stRes.status === "fulfilled") setRiskState(stRes.value);
    if (setupRes.status === "fulfilled") {
      setSetups(setupRes.value.setups ?? []);
      if (setupRes.value.validation) setSetupValidation(setupRes.value.validation);
    }
    if (valRes.status === "fulfilled") setSetupValidation(valRes.value);
    if (paperRes.status === "fulfilled") {
      setTrades(paperRes.value.trades ?? []);
      setPaperStats(paperRes.value.stats);
    }
    if (journalRes.status === "fulfilled") {
      setJournal(journalRes.value.entries ?? []);
      setAnalytics(journalRes.value.analytics);
    }
    if (btRes.status === "fulfilled") setBacktests(btRes.value.runs ?? []);
  }, []);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  const selectedExchange = selected?.exchange;
  const selectedSymbol = selected?.tradingsymbol;

  useEffect(() => {
    if (!selectedExchange || !selectedSymbol) return;
    const controller = new AbortController();
    const params = new URLSearchParams({
      exchange: selectedExchange,
      tradingsymbol: selectedSymbol,
      timeframe: timeframe === "1m" ? "1d" : timeframe,
    });
    fetch(`${API_URL}/api/scenarios?${params}`, { signal: controller.signal })
      .then((r) => (r.ok ? (r.json() as Promise<ScenarioResponse>) : null))
      .then((body) => {
        setScenarios(body);
      })
      .catch(() => {
        if (!controller.signal.aborted) setScenarios(null);
      });
    const caParams = new URLSearchParams({
      exchange: selectedExchange,
      tradingsymbol: selectedSymbol,
    });
    fetch(`${API_URL}/api/corporate-actions?${caParams}`, { signal: controller.signal })
      .then((r) => (r.ok ? (r.json() as Promise<{ actions: CorporateActionItem[] }>) : null))
      .then((body) => {
        setCorpActions(body?.actions ?? []);
      })
      .catch(() => {
        if (!controller.signal.aborted) setCorpActions([]);
      });
    return () => controller.abort();
  }, [selectedExchange, selectedSymbol, timeframe]);

  async function saveRiskConfig(event: FormEvent) {
    event.preventDefault();
    if (!riskConfig) return;
    await fetch(`${API_URL}/api/risk/config`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        ...riskConfig,
        capital: capitalInput,
        risk_per_trade_pct: riskPctInput,
        risk_per_trade_inr: String((Number(capitalInput) * Number(riskPctInput)) / 100),
        max_daily_loss_inr: dailyLossInput,
        max_trades_per_day: Number(maxTradesInput),
      }),
    });
    await loadAll();
  }

  async function calcSize(event: FormEvent) {
    event.preventDefault();
    const res = await fetch(`${API_URL}/api/risk/size`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        entry: sizeEntry,
        stop: sizeStop,
        target: sizeTarget || null,
        side: Number(sizeStop) < Number(sizeEntry) ? "long" : "short",
        style: setupStyle,
        exchange: selected?.exchange ?? "NSE",
        freshness: selected?.freshness ?? "UNAVAILABLE",
      }),
    });
    const body = (await res.json()) as {
      quantity: number;
      max_loss_inr: string;
      reward_risk: string | null;
      rejected_reason: string | null;
    };
    setSizeResult(
      body.rejected_reason
        ? `Rejected: ${body.rejected_reason}`
        : `Qty ${body.quantity} · Max loss ₹${body.max_loss_inr} · R:R ${body.reward_risk ?? "—"}`,
    );
  }

  async function evaluateCurrentSetup() {
    if (!selected) return;
    const res = await fetch(`${API_URL}/api/setups/evaluate`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        exchange: selected.exchange,
        tradingsymbol: selected.tradingsymbol,
        style: setupStyle,
        setup_type: setupType,
        timeframe: setupStyle === "intraday" ? "5m" : "1d",
      }),
    });
    if (res.ok) {
      const created = (await res.json()) as TradeSetup;
      onSelectSetup?.(created);
      await loadAll();
    }
  }

  async function openPaperFromSetup(setup: TradeSetup) {
    setPaperError("");
    if (
      setup.status !== "actionable" ||
      !setup.direction ||
      !setup.quantity ||
      !setup.stop_loss
    ) {
      return;
    }
    const res = await fetch(`${API_URL}/api/paper/trades`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        exchange: setup.exchange,
        tradingsymbol: setup.tradingsymbol,
        setup_id: setup.id,
        style: setup.style,
        setup_type: setup.setup_type,
        direction: setup.direction,
        quantity: setup.quantity,
        stop_loss: setup.stop_loss,
        target: setup.target_1,
      }),
    });
    if (!res.ok) {
      const body = (await res.json()) as { detail?: string };
      setPaperError(body.detail ?? "Could not open paper trade");
      return;
    }
    await loadAll();
  }

  async function closeTrade(trade: PaperTrade) {
    setPaperError("");
    const res = await fetch(`${API_URL}/api/paper/trades/${trade.id}/close`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({}),
    });
    if (!res.ok) {
      const body = (await res.json()) as { detail?: string };
      setPaperError(body.detail ?? "Could not close trade");
      return;
    }
    await loadAll();
  }

  async function addJournal(event: FormEvent) {
    event.preventDefault();
    if (!journalNotes.trim()) return;
    await fetch(`${API_URL}/api/journal`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        tradingsymbol: selected?.tradingsymbol ?? null,
        strategy: setupType,
        notes: journalNotes,
        emotional_notes: journalEmotion || null,
      }),
    });
    setJournalNotes("");
    setJournalEmotion("");
    await loadAll();
  }

  async function runBacktest() {
    if (!selected) return;
    await fetch(`${API_URL}/api/backtests/run`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        exchange: selected.exchange,
        tradingsymbol: selected.tradingsymbol,
        style: setupStyle,
        strategy: setupType,
        timeframe: setupStyle === "intraday" ? "5m" : "1d",
      }),
    });
    await loadAll();
  }

  async function saveCorporateAction(event: FormEvent) {
    event.preventDefault();
    if (!selected) return;
    setCorpStatus("");
    const res = await fetch(`${API_URL}/api/corporate-actions`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        exchange: selected.exchange,
        tradingsymbol: selected.tradingsymbol,
        action_type: corpType,
        ex_date: corpDate,
        ratio_numerator: corpType === "dividend" ? null : corpRatioNum,
        ratio_denominator: corpType === "dividend" ? null : corpRatioDen,
        cash_amount: corpType === "dividend" ? corpRatioNum : null,
        source: "manual_ui",
      }),
    });
    if (!res.ok) {
      setCorpStatus(`Failed (HTTP ${res.status})`);
      return;
    }
    setCorpStatus("Saved");
    const caParams = new URLSearchParams({
      exchange: selected.exchange,
      tradingsymbol: selected.tradingsymbol,
    });
    const listRes = await fetchJson<{ actions: CorporateActionItem[] }>(
      `${API_URL}/api/corporate-actions?${caParams}`,
    );
    setCorpActions(listRes.actions ?? []);
  }

  const setupTypes = setupStyle === "intraday" ? INTRADAY_LIST : SWING_LIST;

  return (
    <section className="grid gap-3 px-4 pb-8 lg:grid-cols-2">
      <div className="border border-line bg-panel p-3 text-xs">
        <div className="flex items-center justify-between border-b border-line pb-2">
          <strong className="uppercase tracking-wide text-muted">
            Risk Engine & Daily Lockout
          </strong>
          <span
            className={`border px-1.5 py-0.5 text-[10px] ${
              riskState?.can_trade ? "border-up text-up" : "border-down text-down"
            }`}
          >
            {riskState?.state ?? "TRADING"}
          </span>
        </div>
        <div className="mt-2 flex flex-wrap gap-3 text-muted">
          <span>
            Realized loss: ₹{riskState?.realized_loss_inr ?? "0"} / ₹
            {riskState?.max_daily_loss_inr ?? "2000"}
          </span>
          <span>
            Trades today: {riskState?.closed_trades_count ?? 0} /{" "}
            {riskState?.max_trades_per_day ?? 3}
          </span>
          <span>
            Costs verified: {riskConfig?.costs_verified_on ?? "UNVERIFIED"}
          </span>
        </div>
        <form onSubmit={saveRiskConfig} className="mt-3 grid grid-cols-2 gap-2 sm:grid-cols-4">
          <label className="block">
            <span className="text-[10px] text-muted">Capital (₹)</span>
            <input
              value={capitalInput}
              onChange={(e) => setCapitalInput(e.target.value)}
              className="num mt-0.5 w-full bg-ink px-2 py-1"
            />
          </label>
          <label className="block">
            <span className="text-[10px] text-muted">Risk / trade (%)</span>
            <input
              value={riskPctInput}
              onChange={(e) => setRiskPctInput(e.target.value)}
              className="num mt-0.5 w-full bg-ink px-2 py-1"
            />
          </label>
          <label className="block">
            <span className="text-[10px] text-muted">Max daily loss (₹)</span>
            <input
              value={dailyLossInput}
              onChange={(e) => setDailyLossInput(e.target.value)}
              className="num mt-0.5 w-full bg-ink px-2 py-1"
            />
          </label>
          <label className="block">
            <span className="text-[10px] text-muted">Max trades/day</span>
            <div className="mt-0.5 flex gap-1">
              <input
                value={maxTradesInput}
                onChange={(e) => setMaxTradesInput(e.target.value)}
                className="num w-full bg-ink px-2 py-1"
              />
              <button type="submit" className="border border-line px-2">
                Save
              </button>
            </div>
          </label>
        </form>
        <form onSubmit={calcSize} className="mt-3 flex flex-wrap items-end gap-2 border-t border-line pt-2">
          <label>
            <span className="block text-[10px] text-muted">Entry</span>
            <input
              value={sizeEntry}
              onChange={(e) => setSizeEntry(e.target.value)}
              className="num w-20 bg-ink px-2 py-1"
            />
          </label>
          <label>
            <span className="block text-[10px] text-muted">Stop</span>
            <input
              value={sizeStop}
              onChange={(e) => setSizeStop(e.target.value)}
              className="num w-20 bg-ink px-2 py-1"
            />
          </label>
          <label>
            <span className="block text-[10px] text-muted">Target</span>
            <input
              value={sizeTarget}
              onChange={(e) => setSizeTarget(e.target.value)}
              className="num w-20 bg-ink px-2 py-1"
            />
          </label>
          <button type="submit" className="border border-line px-2 py-1">
            Size trade
          </button>
          {sizeResult ? <span className="num text-amber-300">{sizeResult}</span> : null}
        </form>
      </div>

      <div className="border border-line bg-panel p-3 text-xs">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line pb-2">
          <strong className="uppercase tracking-wide text-muted">
            Deterministic Trade Setups
          </strong>
          <div className="flex flex-wrap items-center gap-1">
            <select
              value={setupStyle}
              onChange={(e) => {
                const next = e.target.value as "intraday" | "swing";
                setSetupStyle(next);
                setSetupType(next === "intraday" ? "sr_breakout" : "trend_continuation");
              }}
              className="bg-ink px-2 py-1"
            >
              <option value="intraday">Intraday</option>
              <option value="swing">Swing</option>
            </select>
            <select
              value={setupType}
              onChange={(e) => setSetupType(e.target.value)}
              className="bg-ink px-2 py-1"
            >
              {setupTypes.map((st) => {
                const ruleMeta = (
                  setupStyle === "swing"
                    ? setupValidation?.swing_rules
                    : setupValidation?.intraday_rules
                )?.find((r) => r.setup_type === st);
                const suffix =
                  ruleMeta?.status === "RULE_DISABLED_UNPROVEN"
                    ? " [DISABLED]"
                    : ruleMeta?.status === "NOT VERIFIED"
                      ? " [NOT VERIFIED]"
                      : "";
                return (
                  <option key={st} value={st}>
                    {st}
                    {suffix}
                  </option>
                );
              })}
            </select>
            <button
              type="button"
              onClick={() => setShowRuleValidation((p) => !p)}
              className="border border-line px-2 py-1 text-muted hover:border-white"
            >
              {showRuleValidation ? "Hide OOS Audit" : "Rule Audit"}
            </button>
            <button
              type="button"
              onClick={() => void evaluateCurrentSetup()}
              className="border border-line px-2 py-1 hover:border-white"
            >
              Evaluate
            </button>
          </div>
        </div>
        {showRuleValidation && setupValidation ? (
          <div className="mt-2 border border-line bg-ink p-2 text-[11px]">
            <div className="flex flex-wrap items-center justify-between gap-2 text-muted">
              <strong>
                Rule Walk-Forward Gate ({setupStyle === "swing" ? "Real Daily CSVs" : "Intraday"})
              </strong>
              <span>
                Swing: {setupValidation.summary?.swing_enabled ?? 0}/
                {setupValidation.summary?.swing_total ?? 5} enabled · Intraday:{" "}
                {setupValidation.summary?.intraday_not_verified ?? 10} NOT VERIFIED
              </span>
            </div>
            {setupStyle === "swing" ? (
              <div className="mt-1 space-y-1">
                {setupValidation.swing_rules.map((r) => (
                  <div
                    key={r.setup_type}
                    className="flex flex-wrap items-center justify-between gap-2 border-t border-line/50 pt-1"
                  >
                    <span className="font-mono text-[10px]">{r.setup_type}</span>
                    <span className="num text-[10px] text-muted">
                      n={r.oos_sample_size} · WR {r.oos_win_rate_pct ?? "—"}% · PF{" "}
                      {r.oos_profit_factor ?? "—"} · DD ₹{r.oos_max_drawdown_inr ?? 0} · Net ₹
                      {r.oos_net_pnl_after_costs_inr ?? 0} · 95% CI{" "}
                      {r.oos_expectancy_ci_95
                        ? `[${r.oos_expectancy_ci_95[0]}, ${r.oos_expectancy_ci_95[1]}]`
                        : "—"}
                    </span>
                    <span
                      className={`border px-1 py-0.5 text-[9px] ${
                        r.status === "VERIFIED_EDGE"
                          ? "border-up text-up"
                          : "border-down text-down"
                      }`}
                    >
                      {r.status}
                    </span>
                  </div>
                ))}
              </div>
            ) : (
              <p className="mt-1 text-amber-300">
                All {setupValidation.intraday_rules.length} intraday rules are marked{" "}
                <strong>NOT VERIFIED</strong> until ~3 months of real intraday data arrives.
              </p>
            )}
          </div>
        ) : null}
        <div className="mt-2 max-h-52 space-y-2 overflow-y-auto">
          {setups.slice(0, 4).map((s) => (
            <div key={s.id} className="border border-line bg-ink p-2">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span>
                  {s.exchange}:{s.tradingsymbol} · {s.setup_type} ({s.style})
                </span>
                <div className="flex items-center gap-1.5">
                  {s.validation_status ? (
                    <span className="border border-line px-1 py-0.5 text-[9px] text-muted">
                      {s.validation_status}
                    </span>
                  ) : null}
                  <span className={s.status === "actionable" ? "text-up" : "text-amber-300"}>
                    {s.status}
                  </span>
                </div>
              </div>
              {s.status === "actionable" ? (
                <div className="mt-1 space-y-1">
                  <div className="num">
                    {s.direction?.toUpperCase()} · Entry {s.entry_low}–{s.entry_high} · Stop{" "}
                    {s.stop_loss} · T1 {s.target_1} · R:R {s.reward_risk} · Qty {s.quantity}
                  </div>
                  <div className="flex items-center justify-between text-muted">
                    <span>{s.confidence_note}</span>
                    <button
                      type="button"
                      onClick={() => void openPaperFromSetup(s)}
                      className="border border-line px-2 py-0.5 text-white"
                    >
                      Paper Trade
                    </button>
                  </div>
                </div>
              ) : (
                <p className="mt-1 text-muted">{s.no_trade_reason}</p>
              )}
            </div>
          ))}
          {setups.length === 0 ? (
            <p className="text-muted">
              Click Evaluate to run deterministic setup rules on the selected symbol.
            </p>
          ) : null}
        </div>
      </div>

      <div className="border border-line bg-panel p-3 text-xs">
        <div className="flex items-center justify-between border-b border-line pb-2">
          <strong className="uppercase tracking-wide text-muted">
            Paper Trading & Journal
          </strong>
          <span className="text-muted">
            Closed: {paperStats?.closed_count ?? 0}/{paperStats?.min_trusted_trades ?? 30} · Net ₹
            {paperStats?.net_pnl_inr ?? "0.00"}
          </span>
        </div>
        {paperError ? <p className="mt-2 text-down">{paperError}</p> : null}
        <div className="mt-2 max-h-40 space-y-1 overflow-y-auto">
          {trades.map((t) => (
            <div key={t.id} className="flex items-center justify-between border border-line bg-ink p-2">
              <div>
                <span className="num">
                  {t.exchange}:{t.tradingsymbol} {t.direction} {t.quantity} @ {t.entry_price}
                </span>
                <div className="text-[10px] text-muted">
                  src={t.price_source} · status={t.status}{" "}
                  {t.pnl_inr ? `· P&L ₹${t.pnl_inr}` : ""}
                  {t.unrealized_pnl_inr ? `· MTM ₹${t.unrealized_pnl_inr}` : ""}
                </div>
              </div>
              {t.status === "open" ? (
                <button
                  type="button"
                  onClick={() => void closeTrade(t)}
                  className="border border-line px-2 py-0.5"
                >
                  Close
                </button>
              ) : null}
            </div>
          ))}
          {trades.length === 0 ? (
            <p className="text-muted">No paper trades recorded (requires LIVE prices).</p>
          ) : null}
        </div>
        <form onSubmit={addJournal} className="mt-3 flex flex-wrap gap-2 border-t border-line pt-2">
          <input
            value={journalNotes}
            onChange={(e) => setJournalNotes(e.target.value)}
            placeholder="Journal observation / reason..."
            className="flex-1 bg-ink px-2 py-1"
          />
          <input
            value={journalEmotion}
            onChange={(e) => setJournalEmotion(e.target.value)}
            placeholder="Emotion"
            className="w-28 bg-ink px-2 py-1"
          />
          <button type="submit" className="border border-line px-2 py-1">
            Log
          </button>
        </form>
        {analytics ? (
          <p className="mt-2 text-[11px] text-muted">
            Entries: {journal.length} · Overtrading days: {analytics.overtrading_days.length} ·
            Stop violations: {analytics.stop_violations}
          </p>
        ) : null}
      </div>

      <div className="border border-line bg-panel p-3 text-xs">
        <div className="flex items-center justify-between border-b border-line pb-2">
          <strong className="uppercase tracking-wide text-muted">
            Walk-Forward Backtest & Empirical Scenarios
          </strong>
          <button
            type="button"
            onClick={() => void runBacktest()}
            className="border border-line px-2 py-0.5 hover:border-white"
          >
            Run Walk-Forward
          </button>
        </div>
        <div className="mt-2 space-y-2">
          {backtests.slice(0, 2).map((run) => (
            <div key={run.id} className="border border-line bg-ink p-2">
              <div className="flex items-center justify-between">
                <span>
                  {run.tradingsymbol} · {run.strategy} (
                  {run.in_sample ? "In-Sample" : "Out-of-Sample"})
                </span>
                <span className={run.verdict === "OK" ? "text-up" : "text-amber-300"}>
                  {run.verdict} ({run.sample_size}/{run.min_sample_size})
                </span>
              </div>
              <div className="num mt-1 text-muted">
                Net ₹{run.net_profit} · WR {run.win_rate ?? "—"}% · DD ₹{run.max_drawdown} · PF{" "}
                {run.profit_factor ?? "—"}
              </div>
              {run.adjustment_warning ? (
                <div className="mt-1 text-[10px] text-amber-300">{run.adjustment_warning}</div>
              ) : null}
            </div>
          ))}
          {scenarios ? (
            <div className="border border-line bg-ink p-2">
              <div className="flex items-center justify-between">
                <span>
                  Scenarios ({scenarios.tradingsymbol} · regime {scenarios.current_regime})
                </span>
                <span className={scenarios.status === "OK" ? "text-up" : "text-amber-300"}>
                  {scenarios.status} (n={scenarios.sample_size}/{scenarios.min_sample_size})
                </span>
              </div>
              <div className="mt-1 grid grid-cols-2 gap-1 sm:grid-cols-4">
                {scenarios.scenarios.map((sc) => (
                  <div key={sc.scenario} className="border border-line p-1.5">
                    <div className="text-[10px] text-muted">{sc.scenario}</div>
                    <div className="num">
                      {sc.status === "OK" ? `${sc.probability_pct}%` : "INSUFFICIENT DATA"}
                    </div>
                  </div>
                ))}
              </div>
            </div>
          ) : selected ? (
            <div className="border border-line bg-ink p-2 text-muted">
              Scenarios unavailable for {selected.tradingsymbol} until historical candles are synced.
            </div>
          ) : null}
          {selected ? (
            <form
              onSubmit={(e) => void saveCorporateAction(e)}
              className="flex flex-wrap items-center gap-1.5 border border-line bg-ink p-2 text-[11px]"
            >
              <span className="text-muted">Corp Actions ({corpActions.length}):</span>
              <select
                aria-label="Corporate action type"
                value={corpType}
                onChange={(e) => setCorpType(e.target.value as "split" | "bonus" | "dividend")}
                className="bg-panel px-1.5 py-0.5"
              >
                <option value="split">split</option>
                <option value="bonus">bonus</option>
                <option value="dividend">dividend</option>
              </select>
              <input
                type="date"
                aria-label="Ex date"
                value={corpDate}
                onChange={(e) => setCorpDate(e.target.value)}
                className="bg-panel px-1.5 py-0.5"
              />
              <input
                aria-label={corpType === "dividend" ? "Cash amount" : "Ratio numerator"}
                value={corpRatioNum}
                onChange={(e) => setCorpRatioNum(e.target.value)}
                className="w-12 bg-panel px-1.5 py-0.5"
              />
              {corpType !== "dividend" ? (
                <input
                  aria-label="Ratio denominator"
                  value={corpRatioDen}
                  onChange={(e) => setCorpRatioDen(e.target.value)}
                  className="w-12 bg-panel px-1.5 py-0.5"
                />
              ) : null}
              <button type="submit" className="border border-line px-2 py-0.5 hover:border-white">
                Add Action
              </button>
              {corpStatus ? <span className="text-up">{corpStatus}</span> : null}
            </form>
          ) : null}
        </div>
      </div>
    </section>
  );
}

