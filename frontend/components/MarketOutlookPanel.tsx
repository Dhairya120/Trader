"use client";

import { useCallback, useEffect, useState } from "react";
import {
  API_URL,
  fetchJson,
  type LlmDiagnosticsResponse,
  type OutlookContextResponse,
  type OutlookDiagnosticsResponse,
  type OutlookExplainResponse,
  type SchedulerJobsDiagnosticsResponse,
} from "../lib/types";

const INSTRUMENTS: { exchange: string; symbol: string; label: string }[] = [
  { exchange: "NSE", symbol: "NIFTY 50", label: "NIFTY 50" },
  { exchange: "NSE", symbol: "NIFTY BANK", label: "NIFTY BANK" },
  { exchange: "BSE", symbol: "SENSEX", label: "SENSEX" },
];

const HORIZONS: { key: "pre_market" | "intraday" | "next_session"; label: string }[] = [
  { key: "pre_market", label: "Pre-Market" },
  { key: "intraday", label: "Intraday 60m" },
  { key: "next_session", label: "Next Session" },
];

export default function MarketOutlookPanel() {
  const [selectedIdx, setSelectedIdx] = useState(0);
  const [horizon, setHorizon] = useState<"pre_market" | "intraday" | "next_session">("next_session");
  const [data, setData] = useState<OutlookContextResponse | null>(null);
  const [diag, setDiag] = useState<OutlookDiagnosticsResponse | null>(null);
  const [llmDiag, setLlmDiag] = useState<LlmDiagnosticsResponse | null>(null);
  const [jobDiag, setJobDiag] = useState<SchedulerJobsDiagnosticsResponse | null>(null);
  const [explainRes, setExplainRes] = useState<OutlookExplainResponse | null>(null);
  const [explainLoading, setExplainLoading] = useState(false);
  const [showDiagnostics, setShowDiagnostics] = useState(false);
  const [resolveNote, setResolveNote] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");

  const activeInst = INSTRUMENTS[selectedIdx] ?? INSTRUMENTS[0];

  const loadLatest = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const qs = new URLSearchParams({
        exchange: activeInst.exchange,
        tradingsymbol: activeInst.symbol,
        horizon,
      });
      const res = await fetchJson<OutlookContextResponse>(
        `${API_URL}/api/outlook/latest?${qs.toString()}`,
      );
      setData(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load outlook");
    } finally {
      setLoading(false);
    }
  }, [activeInst.exchange, activeInst.symbol, horizon]);

  const loadDiagnostics = useCallback(async () => {
    try {
      const qs = new URLSearchParams({
        exchange: activeInst.exchange,
        tradingsymbol: activeInst.symbol,
        horizon,
      });
      const [res, llmRes, jobsRes] = await Promise.all([
        fetchJson<OutlookDiagnosticsResponse>(
          `${API_URL}/api/outlook/diagnostics?${qs.toString()}`,
        ),
        fetchJson<LlmDiagnosticsResponse>(`${API_URL}/api/diagnostics/llm`).catch(() => null),
        fetchJson<SchedulerJobsDiagnosticsResponse>(`${API_URL}/api/diagnostics/jobs`).catch(
          () => null,
        ),
      ]);
      setDiag(res);
      setLlmDiag(llmRes);
      setJobDiag(jobsRes);
    } catch {
      setDiag(null);
    }
  }, [activeInst.exchange, activeInst.symbol, horizon]);

  useEffect(() => {
    void loadLatest();
  }, [loadLatest]);

  useEffect(() => {
    if (showDiagnostics) {
      void loadDiagnostics();
    }
  }, [showDiagnostics, loadDiagnostics]);

  const handleShadowRefresh = async () => {
    setLoading(true);
    setError("");
    try {
      const qs = new URLSearchParams({
        exchange: activeInst.exchange,
        tradingsymbol: activeInst.symbol,
        horizon,
      });
      const res = await fetchJson<OutlookContextResponse>(
        `${API_URL}/api/outlook/refresh?${qs.toString()}`,
        { method: "POST" },
      );
      setData(res);
      if (showDiagnostics) {
        await loadDiagnostics();
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Refresh failed");
    } finally {
      setLoading(false);
    }
  };

  const handleResolveDue = async () => {
    setResolveNote("");
    try {
      const res = await fetchJson<{
        checked: number;
        resolved: number;
        pending_bars: number;
      }>(`${API_URL}/api/outlook/resolve`, { method: "POST" });
      setResolveNote(`Resolved ${res.resolved}/${res.checked} (pending ${res.pending_bars})`);
      if (showDiagnostics) {
        await loadDiagnostics();
      }
    } catch (err) {
      setResolveNote(err instanceof Error ? err.message : "Resolve failed");
    }
  };

  const handleExplainOutlook = async () => {
    setExplainLoading(true);
    try {
      const qs = new URLSearchParams({
        exchange: activeInst.exchange,
        tradingsymbol: activeInst.symbol,
        horizon,
      });
      const res = await fetchJson<OutlookExplainResponse>(
        `${API_URL}/api/outlook/explain?${qs.toString()}`,
        { method: "POST" },
      );
      setExplainRes(res);
      if (showDiagnostics) {
        await loadDiagnostics();
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Explain failed");
    } finally {
      setExplainLoading(false);
    }
  };

  return (
    <section className="mx-4 mb-6 border border-line bg-panel p-3">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line pb-2">
        <div className="flex items-center gap-2">
          <strong className="text-xs uppercase tracking-wide text-muted">
            Market Outlook
          </strong>
          <span
            data-testid="outlook-context-only"
            className="border border-amber-300 px-1.5 py-0.5 text-[10px] text-amber-300"
          >
            {data?.edge_status === "EDGE" ? "EDGE VERIFIED" : "CONTEXT ONLY · NO PROVEN EDGE"}
          </span>
          {data?.ledger_status ? (
            <span className="border border-line px-1.5 py-0.5 text-[10px] text-muted">
              Ledger: {data.ledger_status}
            </span>
          ) : null}
        </div>
        <div className="flex flex-wrap items-center gap-2 text-xs">
          {INSTRUMENTS.map((inst, idx) => (
            <button
              key={inst.symbol}
              type="button"
              onClick={() => setSelectedIdx(idx)}
              className={`border px-2 py-0.5 ${
                idx === selectedIdx
                  ? "border-white bg-ink text-white"
                  : "border-line text-muted"
              }`}
            >
              {inst.label}
            </button>
          ))}
          {HORIZONS.map((h) => (
            <button
              key={h.key}
              type="button"
              onClick={() => setHorizon(h.key)}
              className={`border px-2 py-0.5 ${
                horizon === h.key
                  ? "border-white bg-ink text-white"
                  : "border-line text-muted"
              }`}
            >
              {h.label}
            </button>
          ))}
          <button
            type="button"
            disabled={loading}
            onClick={() => void handleShadowRefresh()}
            className="border border-line px-2 py-0.5 text-muted hover:border-white"
          >
            {loading ? "Running..." : "Log Snapshot"}
          </button>
          <button
            type="button"
            disabled={explainLoading}
            onClick={() => void handleExplainOutlook()}
            className="border border-line px-2 py-0.5 text-muted hover:border-white"
          >
            {explainLoading ? "Explaining..." : "Explain Outlook"}
          </button>
          <button
            type="button"
            onClick={() => setShowDiagnostics((prev) => !prev)}
            className="border border-line px-2 py-0.5 text-muted hover:border-white"
          >
            {showDiagnostics ? "Hide Diagnostics" : "Diagnostics (Shadow & Baselines)"}
          </button>
        </div>
      </div>

      {error ? <p className="mt-2 text-xs text-down">{error}</p> : null}

      {data ? (
        <div className="mt-3 space-y-3 text-xs">
          {data.is_no_call ? (
            <div className="border border-amber-300 bg-ink p-2 text-amber-300">
              <strong>NO_CALL:</strong> {data.no_call_reason}
            </div>
          ) : null}

          {data.ledger_error ? (
            <p className="text-amber-300">{data.ledger_error}</p>
          ) : null}

          {/* Requirement #1: Do NOT show directional probabilities on main UI while NO_PROVEN_EDGE */}
          <div className="grid gap-3 md:grid-cols-3">
            <div className="border border-line bg-ink p-2">
              <div className="text-[11px] uppercase text-muted">Structure Context</div>
              <div className="mt-1">
                Trend: <strong>{data.structure.trend}</strong> ({data.structure.structure_label})
              </div>
              <div className="mt-1 text-muted">
                Support:{" "}
                {data.structure.support_zones.length > 0
                  ? data.structure.support_zones.map((z) => z.level).join(", ")
                  : "—"}
              </div>
              <div className="text-muted">
                Resistance:{" "}
                {data.structure.resistance_zones.length > 0
                  ? data.structure.resistance_zones.map((z) => z.level).join(", ")
                  : "—"}
              </div>
            </div>

            <div className="border border-line bg-ink p-2">
              <div className="text-[11px] uppercase text-muted">Scheduled Events</div>
              <div className="mt-1">
                Window risk:{" "}
                <strong>
                  {data.events.event_in_horizon_window ? "EVENT_RISK ACTIVE" : "Clear"}
                </strong>
              </div>
              <div className="text-muted">
                Next high-impact:{" "}
                {data.events.minutes_to_next_high_event != null
                  ? `${data.events.minutes_to_next_high_event}m`
                  : "None in horizon"}
              </div>
              {data.events.unknown_events && data.events.unknown_events.length > 0 ? (
                <div className="text-amber-300">
                  {data.events.unknown_events.length} unscheduled event(s) flagged UNKNOWN
                </div>
              ) : null}
            </div>

            <div className="border border-line bg-ink p-2">
              <div className="text-[11px] uppercase text-muted">News Tilt & Volatility Context</div>
              <div className="mt-1">
                News tilt (context only):{" "}
                <strong>
                  {data.news_tilt.tilt != null
                    ? data.news_tilt.tilt.toFixed(2)
                    : data.news_tilt.status}
                </strong>
                {typeof data.news_tilt.cluster_count === "number" ? (
                  <span className="ml-1 text-[10px] text-muted">
                    ({data.news_tilt.cluster_count} clusters · excl {data.news_tilt.rumour_excluded_count ?? 0}R / {data.news_tilt.stale_excluded_count ?? 0}S)
                  </span>
                ) : null}
              </div>
              {data.news_tilt.top_3_items?.length ? (
                <ul className="mt-1 space-y-0.5 text-[10px] text-muted">
                  {data.news_tilt.top_3_items.map((n) => (
                    <li key={n.url} className="truncate">
                      [{n.explanation_source ?? "RULE_BASED"}] {n.source} ({n.age_hours}h):{" "}
                      <a href={n.url} target="_blank" rel="noreferrer" className="underline">
                        {n.title}
                      </a>
                    </li>
                  ))}
                </ul>
              ) : null}
              <div className="mt-1 text-muted">
                Expected range ({data.volatility_context.expected_range_source}):{" "}
                {data.volatility_context.status === "OK"
                  ? data.volatility_context.expected_abs_ret_pct != null
                    ? `|ret| ~${data.volatility_context.expected_abs_ret_pct}% · HL ~${data.volatility_context.expected_hl_range_pct}%`
                    : `ATR(14) HL ~${data.volatility_context.expected_hl_range_pct}%`
                  : data.volatility_context.status}
              </div>
              <div className="mt-1 text-muted">
                India VIX-implied move:{" "}
                {data.volatility_context.india_vix_reference?.status === "LIVE" ? (
                  <strong>
                    |ret| ~{data.volatility_context.india_vix_reference.implied_abs_ret_pct}% · HL ~
                    {data.volatility_context.india_vix_reference.implied_hl_range_pct}% (VIX{" "}
                    {data.volatility_context.india_vix_reference.vix_spot})
                  </strong>
                ) : (
                  <span title={data.volatility_context.india_vix_reference?.reason ?? undefined}>
                    UNAVAILABLE
                  </span>
                )}
              </div>
              <div className="text-[10px] text-muted">
                Direction probabilities hidden while edge status is {data.edge_status}.
              </div>
            </div>
          </div>

          {explainRes ? (
            <div className="space-y-1.5 border border-line bg-ink p-2">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <strong className="text-[11px] uppercase text-muted">
                    Grounded Outlook Explanation
                  </strong>
                  <span className="border border-line px-1 py-0.5 text-[10px]">
                    {explainRes.explanation_source}
                  </span>
                  <span className="border border-amber-300 px-1 py-0.5 text-[10px] text-amber-300">
                    {explainRes.edge_status} · {explainRes.direction_mode}
                  </span>
                </div>
                <span className="text-[10px] text-muted">
                  {explainRes.provider
                    ? `${explainRes.provider}:${explainRes.model}`
                    : explainRes.llm_status ?? "LLM not configured"}
                </span>
              </div>
              {explainRes.reason ? (
                <p className="text-[11px] text-amber-300">{explainRes.reason}</p>
              ) : null}
              {explainRes.output ? (
                <div className="space-y-1 text-xs">
                  <p>{explainRes.output.summary}</p>
                  <ul className="space-y-0.5 text-[11px] text-muted">
                    {explainRes.output.drivers.map((d, idx) => (
                      <li key={`${d.fact_id}-${idx}`}>
                        <span className="border border-line px-1 text-[10px]">{d.fact_id}</span>{" "}
                        {d.text}
                      </li>
                    ))}
                  </ul>
                  {explainRes.output.what_would_change_the_view.length > 0 ? (
                    <div className="text-[11px] text-muted">
                      Would change view: {explainRes.output.what_would_change_the_view.join(" · ")}
                    </div>
                  ) : null}
                </div>
              ) : null}
            </div>
          ) : null}

          <p className="text-[11px] text-muted">{data.disclaimer}</p>

          {/* Diagnostics View Only (Requirement #2): Shadow direction probabilities & Baselines */}
          {showDiagnostics && diag ? (
            <div className="space-y-2 border border-line bg-ink p-3">
                <div className="flex items-center justify-between border-b border-line pb-1">
                  <strong className="text-[11px] uppercase tracking-wide text-muted">
                    Diagnostics View (Shadow Mode & Baselines — Not Displayed on Main UI)
                  </strong>
                  <div className="flex items-center gap-2 text-[11px] text-muted">
                    <button
                      type="button"
                      onClick={() => void handleResolveDue()}
                      className="border border-line px-1.5 py-0.5 text-muted hover:border-white"
                    >
                      Resolve Due
                    </button>
                    {resolveNote ? <span className="text-up">{resolveNote}</span> : null}
                    <span>
                      Hash: {diag.snapshot_hash.slice(0, 12)} · Train N={diag.train_bar_count}
                    </span>
                  </div>
                </div>
              <div className="grid gap-2 md:grid-cols-3">
                <div className="border border-line p-2">
                  <div className="text-[11px] text-muted">Shadow: Multinomial Logistic</div>
                  {diag.shadow_direction_model.probs ? (
                    <div className="num mt-1">
                      UP {(diag.shadow_direction_model.probs.UP * 100).toFixed(1)}% · FLAT{" "}
                      {(diag.shadow_direction_model.probs.FLAT * 100).toFixed(1)}% · DOWN{" "}
                      {(diag.shadow_direction_model.probs.DOWN * 100).toFixed(1)}%
                    </div>
                  ) : (
                    <div className="mt-1 text-muted">Disabled (insufficient history)</div>
                  )}
                </div>
                <div className="border border-line p-2">
                  <div className="text-[11px] text-muted">Baseline: Climatology</div>
                  <div className="num mt-1">
                    UP {(diag.baselines.climatology.UP * 100).toFixed(1)}% · FLAT{" "}
                    {(diag.baselines.climatology.FLAT * 100).toFixed(1)}% · DOWN{" "}
                    {(diag.baselines.climatology.DOWN * 100).toFixed(1)}%
                  </div>
                </div>
                <div className="border border-line p-2">
                  <div className="text-[11px] text-muted">Baseline: Smoothed Persistence</div>
                  <div className="num mt-1">
                    UP {(diag.baselines.smoothed_persistence.UP * 100).toFixed(1)}% · FLAT{" "}
                    {(diag.baselines.smoothed_persistence.FLAT * 100).toFixed(1)}% · DOWN{" "}
                    {(diag.baselines.smoothed_persistence.DOWN * 100).toFixed(1)}%
                  </div>
                </div>
              </div>
              <div className="border border-line p-2">
                <div className="text-[11px] text-muted">
                  Shadow Volatility: HAR Log-Ridge (vs Active {diag.volatility_context.expected_range_source})
                </div>
                {diag.shadow_volatility_model.abs_ret_pct != null ? (
                  <div className="num mt-1">
                    HAR Shadow: |ret| {diag.shadow_volatility_model.abs_ret_pct}% · HL{" "}
                    {diag.shadow_volatility_model.hl_range_pct}% · Active{" "}
                    {diag.volatility_context.expected_abs_ret_pct != null
                      ? `|ret| ${diag.volatility_context.expected_abs_ret_pct}% · `
                      : ""}
                    HL {diag.volatility_context.expected_hl_range_pct}%
                  </div>
                ) : (
                  <div className="mt-1 text-muted">Shadow volatility model disabled (insufficient history)</div>
                )}
              </div>
              <div className="border border-line p-2">
                <div className="text-[11px] text-muted">
                  Forward Scorecard ({diag.ledger_status})
                </div>
                {diag.scorecard ? (
                  <div className="num mt-1">
                    Resolved N={diag.scorecard.resolved_n}/{diag.scorecard.min_edge_n} · Edge:{" "}
                    {diag.scorecard.edge_status} · Sim excluded:{" "}
                    {diag.scorecard.simulated_excluded_count}
                    {diag.scorecard.model_metrics && diag.scorecard.climatology_metrics
                      ? ` · Model LL ${diag.scorecard.model_metrics.log_loss.toFixed(4)} vs Clim LL ${diag.scorecard.climatology_metrics.log_loss.toFixed(4)}`
                      : ""}
                  </div>
                ) : (
                  <div className="mt-1 text-amber-300">
                    PostgreSQL/TimescaleDB offline — ledger and forward scorecard require live Postgres.
                  </div>
                )}
              </div>
              {diag.recent_ledger_rows.length > 0 ? (
                <div className="text-[11px] text-muted">
                  Recent ledger rows: {diag.recent_ledger_rows.length} (including sibling baselines)
                </div>
              ) : null}
              {llmDiag ? (
                <div className="border border-line p-2">
                  <div className="flex items-center justify-between text-[11px]">
                    <span className="text-muted">LLM Free-Tier Budget & Usage Diagnostics</span>
                    <span
                      className={
                        llmDiag.llm_configured ? "text-up" : "text-amber-300"
                      }
                    >
                      {llmDiag.status_label}
                    </span>
                  </div>
                  {llmDiag.configured_providers.length > 0 ? (
                    <div className="mt-1 text-[10px] text-muted">
                      Providers:{" "}
                      {llmDiag.configured_providers
                        .map(
                          (p) =>
                            `${p.name}(${p.model}, cap=${p.safety_rpm ?? "-"} RPM / ${p.safety_daily_budget ?? "-"} RPD)`,
                        )
                        .join(" -> ")}
                    </div>
                  ) : null}
                  {llmDiag.today_usage.length > 0 ? (
                    <div className="num mt-1 space-y-0.5 text-[11px]">
                      {llmDiag.today_usage.map((u) => (
                        <div key={`${u.provider}-${u.usage_date}`}>
                          {u.provider}: req {u.requests_count} · tokens {u.total_tokens} (in{" "}
                          {u.prompt_tokens} / out {u.completion_tokens}) · err {u.errors_count} ·
                          fallback {u.fallbacks_count} · cache {u.cache_hits_count}
                        </div>
                      ))}
                    </div>
                  ) : (
                    <div className="mt-1 text-[10px] text-muted">No LLM usage recorded today.</div>
                  )}
                  <div className="mt-1 text-[10px] text-muted">
                    Audit entries logged: {llmDiag.recent_audit_logs.length}
                  </div>
                </div>
              ) : null}
              {jobDiag ? (
                <div className="border border-line p-2">
                  <div className="flex flex-wrap items-center justify-between gap-2 text-[11px]">
                    <span className="text-muted">Worker Scheduler & Job Status (IST)</span>
                    <span
                      className={
                        jobDiag.unknown_calendar_guard_active
                          ? "text-down"
                          : jobDiag.holiday_guard_active
                            ? "text-amber-300"
                            : "text-up"
                      }
                    >
                      {jobDiag.session_state}
                      {jobDiag.unknown_calendar_guard_active
                        ? " · UNKNOWN CALENDAR GUARD (NO LIVE JOBS)"
                        : jobDiag.holiday_guard_active
                          ? " · HOLIDAY GUARD ACTIVE"
                          : ""}
                    </span>
                  </div>
                  <div className="mt-1 grid gap-1 sm:grid-cols-2 md:grid-cols-3">
                    {jobDiag.job_statuses.map((job) => (
                      <div
                        key={job.job_name}
                        className="border border-line bg-panel px-2 py-1 text-[10px]"
                      >
                        <div className="flex items-center justify-between">
                          <strong>{job.job_name}</strong>
                          <span
                            className={
                              job.status === "SUCCESS"
                                ? "text-up"
                                : job.status === "FAILED"
                                  ? "text-down"
                                  : "text-amber-300"
                            }
                          >
                            {job.status}
                          </span>
                        </div>
                        <div className="text-muted">
                          {job.run_key ?? "No run yet"}
                        </div>
                        {job.error_message ? (
                          <div className="truncate text-down" title={job.error_message}>
                            {job.error_message}
                          </div>
                        ) : null}
                      </div>
                    ))}
                  </div>
                </div>
              ) : null}
            </div>
          ) : null}
        </div>
      ) : null}
    </section>
  );
}

