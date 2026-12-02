"use client";

import {
  type FormEvent,
  type KeyboardEvent,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import PriceChart from "./PriceChart";
import Phase45Panels from "./Phase45Panels";
import MarketOutlookPanel from "./MarketOutlookPanel";
import OptionsPanel from "./OptionsPanel";
import TipsSection from "./TipsSection";
import AlertsDrawer from "./AlertsDrawer";
import {
  type AiSummaryResponse,
  type AlertsPayload,
  type AnalysisPayload,
  API_URL,
  type Candle,
  fetchJson,
  type Freshness,
  type InstrumentMatch,
  type MarketOverview,
  type NewsPayload,
  type ProviderStatus,
  type Quote,
  type QuotePayload,
  type TradeSetup,
  type WatchlistSummary,
} from "../lib/types";

const TIMEFRAMES = [
  { key: "1m", label: "1m" },
  { key: "3m", label: "3m" },
  { key: "5m", label: "5m" },
  { key: "15m", label: "15m" },
  { key: "30m", label: "30m" },
  { key: "1h", label: "1h" },
  { key: "4h", label: "4h" },
  { key: "1d", label: "D" },
  { key: "1w", label: "W" },
  { key: "1mo", label: "M" },
] as const;

type TimeframeKey = (typeof TIMEFRAMES)[number]["key"];

export default function Dashboard() {
  const [payload, setPayload] = useState<QuotePayload | null>(null);
  const [status, setStatus] = useState<ProviderStatus | null>(null);
  const [watchlists, setWatchlists] = useState<WatchlistSummary[]>([]);
  const [activeWatchlistId, setActiveWatchlistId] = useState<number | null>(null);
  const [newWatchlistName, setNewWatchlistName] = useState("");
  const [clock, setClock] = useState("");
  const [nowMs, setNowMs] = useState<number>(() => Date.now());
  const [lastContactMs, setLastContactMs] = useState<number>(() => Date.now());
  const [apiReachable, setApiReachable] = useState(true);
  const [httpError, setHttpError] = useState("");
  const [selected, setSelected] = useState<Quote | null>(null);
  const [timeframe, setTimeframe] = useState<TimeframeKey>("5m");
  const [mode, setMode] = useState<"candle" | "line">("candle");
  const [candles, setCandles] = useState<Candle[]>([]);
  const [chartError, setChartError] = useState("");
  const [analysis, setAnalysis] = useState<AnalysisPayload | null>(null);
  const [overview, setOverview] = useState<MarketOverview | null>(null);
  const [reportTab, setReportTab] = useState<"pre_market" | "closing" | "next_day_prep">(
    "pre_market",
  );
  const [news, setNews] = useState<NewsPayload | null>(null);
  const [newsLoading, setNewsLoading] = useState(false);
  const [aiResult, setAiResult] = useState<AiSummaryResponse | null>(null);
  const [aiLoading, setAiLoading] = useState(false);
  const [showFacts, setShowFacts] = useState(false);
  const [activeSetup, setActiveSetup] = useState<TradeSetup | null>(null);
  const [alerts, setAlerts] = useState<AlertsPayload | null>(null);
  const [alertsOpen, setAlertsOpen] = useState(false);
  const [isDark, setIsDark] = useState(false);
  const [activeTab, setActiveTab] = useState<
    "intraday" | "swing" | "fno" | "news" | "all"
  >("intraday");

  useEffect(() => {
    document.documentElement.classList.toggle("dark", isDark);
  }, [isDark]);
  const [toggles, setToggles] = useState({
    ema20: true,
    ema50: false,
    vwap: false,
    bb: false,
    sr: true,
  });
  const [symbol, setSymbol] = useState("");
  const [exchange, setExchange] = useState("NSE");
  const [suggestions, setSuggestions] = useState<InstrumentMatch[]>([]);
  const [formError, setFormError] = useState("");
  const [socketState, setSocketState] = useState<
    "connecting" | "connected" | "reconnecting" | "disconnected"
  >("connecting");
  const disconnectedAtRef = useRef<number | null>(null);

  const apply = useCallback((next: QuotePayload) => {
    const now = Date.now();
    setLastContactMs(now);
    setApiReachable(true);
    setPayload(next);
    setSelected((current) => {
      if (!current) return next.indices[0] ?? next.watchlist[0] ?? null;
      const pool = [...next.indices, ...next.sectors, ...next.watchlist];
      return (
        pool.find(
          (row) => row.exchange === current.exchange && row.tradingsymbol === current.tradingsymbol,
        ) ?? current
      );
    });
  }, []);

  useEffect(() => {
    const tick = () => {
      const now = new Date();
      setNowMs(now.getTime());
      setClock(
        new Intl.DateTimeFormat("en-IN", {
          timeZone: "Asia/Kolkata",
          hour: "2-digit",
          minute: "2-digit",
          second: "2-digit",
          hour12: false,
        }).format(now),
      );
    };
    tick();
    const id = window.setInterval(tick, 1000);
    return () => window.clearInterval(id);
  }, []);

  const refreshListsAndQuotes = useCallback(async () => {
    const [quotesRes, providerRes, listsRes, overviewRes, newsRes, alertsRes] =
      await Promise.allSettled([
        fetchJson<QuotePayload>(`${API_URL}/api/quotes`),
        fetchJson<ProviderStatus>(`${API_URL}/api/provider/status`),
        fetchJson<WatchlistSummary[]>(`${API_URL}/api/watchlists`),
        fetchJson<MarketOverview>(`${API_URL}/api/market/overview`),
        fetchJson<NewsPayload>(`${API_URL}/api/news`),
        fetchJson<AlertsPayload>(`${API_URL}/api/alerts`),
      ]);

    const anyOk = [quotesRes, providerRes, listsRes, overviewRes, newsRes, alertsRes].some(
      (r) => r.status === "fulfilled",
    );
    if (!anyOk) {
      setApiReachable(false);
      setHttpError(
        "HTTP API blocked or unreachable from this browser origin. Open http://127.0.0.1:3000 locally or configure CORS_ORIGINS on the backend.",
      );
      return;
    }

    setApiReachable(true);
    setHttpError("");
    if (quotesRes.status === "fulfilled") apply(quotesRes.value);
    if (providerRes.status === "fulfilled") setStatus(providerRes.value);
    if (overviewRes.status === "fulfilled") setOverview(overviewRes.value);
    if (newsRes.status === "fulfilled") setNews(newsRes.value);
    if (alertsRes.status === "fulfilled") setAlerts(alertsRes.value);
    if (listsRes.status === "fulfilled") {
      const parsedLists = listsRes.value;
      setWatchlists(parsedLists);
      setActiveWatchlistId((prev) =>
        prev && parsedLists.some((list) => list.id === prev) ? prev : (parsedLists[0]?.id ?? null),
      );
    }
  }, [apply]);

  useEffect(() => {
    const load = async () => {
      await refreshListsAndQuotes();
    };
    void load();
    const id = window.setInterval(() => void load(), 15000);
    return () => {
      window.clearInterval(id);
    };
  }, [refreshListsAndQuotes]);

  useEffect(() => {
    let closedByEffect = false;
    let attempt = 0;
    let timer: number | null = null;
    let socket: WebSocket | null = null;

    const connect = () => {
      if (closedByEffect) return;
      setSocketState(attempt === 0 ? "connecting" : "reconnecting");
      socket = new WebSocket(`${API_URL.replace(/^http/, "ws")}/ws/market`);
      socket.onopen = () => {
        attempt = 0;
        disconnectedAtRef.current = null;
        setSocketState("connected");
        setApiReachable(true);
        setLastContactMs(Date.now());
      };
      socket.onmessage = (event) => {
        const message = JSON.parse(event.data as string) as QuotePayload & { type?: string };
        if (message.indices) apply(message);
      };
      socket.onerror = () => {
        socket?.close();
      };
      socket.onclose = () => {
        if (closedByEffect) return;
        if (disconnectedAtRef.current === null) disconnectedAtRef.current = Date.now();
        const delayMs = Math.min(30000, 1000 * 2 ** attempt);
        attempt += 1;
        setSocketState("reconnecting");
        timer = window.setTimeout(connect, delayMs);
      };
    };

    connect();
    return () => {
      closedByEffect = true;
      if (timer !== null) window.clearTimeout(timer);
      socket?.close();
    };
  }, [apply]);

  const selectedExchange = selected?.exchange;
  const selectedSymbol = selected?.tradingsymbol;

  useEffect(() => {
    if (!selectedExchange || !selectedSymbol) return;
    const controller = new AbortController();
    const params = new URLSearchParams({
      exchange: selectedExchange,
      tradingsymbol: selectedSymbol,
      timeframe,
    });
    fetch(`${API_URL}/api/candles?${params}`, { signal: controller.signal })
      .then(async (res) => {
        if (!res.ok) {
          setCandles([]);
          setChartError("No candles for this symbol.");
          return;
        }
        const body = (await res.json()) as { candles: Candle[] };
        setCandles(body.candles);
        setChartError(body.candles.length ? "" : "No candles returned.");
      })
      .catch(() => {
        if (!controller.signal.aborted) setChartError("Candle request failed.");
      });

    fetch(`${API_URL}/api/analysis?${params}`, { signal: controller.signal })
      .then((res) => (res.ok ? res.json() : null))
      .then((body: AnalysisPayload | null) => {
        setAnalysis(body);
      })
      .catch(() => {
        if (!controller.signal.aborted) setAnalysis(null);
      });

    return () => controller.abort();
  }, [selectedExchange, selectedSymbol, timeframe]);

  useEffect(() => {
    const query = symbol.trim();
    if (query.length < 2) {
      setSuggestions([]);
      return;
    }
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      fetch(`${API_URL}/api/instruments/search?q=${encodeURIComponent(query)}`, {
        signal: controller.signal,
      })
        .then((res) => (res.ok ? res.json() : []))
        .then((rows: InstrumentMatch[]) => setSuggestions(rows.slice(0, 8)))
        .catch(() => undefined);
    }, 200);
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [symbol]);

  const effectiveFreshness = useCallback(
    (row: Quote, kind: "index" | "equity"): Freshness => {
      if (row.freshness === "SIMULATED") {
        if (!apiReachable && nowMs - lastContactMs > 30000) return "UNAVAILABLE";
        return "SIMULATED";
      }
      if (!apiReachable) {
        return nowMs - lastContactMs > 30000 ? "UNAVAILABLE" : "STALE";
      }
      const disconnectedAt = disconnectedAtRef.current;
      if (socketState !== "connected" && disconnectedAt !== null) {
        const downSec = (nowMs - disconnectedAt) / 1000;
        const staleLimit = kind === "index" ? 5 : 15;
        if (downSec > 30) return "UNAVAILABLE";
        if (downSec > staleLimit && row.freshness === "LIVE") return "STALE";
      }
      return row.freshness;
    },
    [apiReachable, lastContactMs, nowMs, socketState],
  );

  const effectiveRow = useCallback(
    (row: Quote, kind: "index" | "equity"): Quote => {
      const freshness = effectiveFreshness(row, kind);
      return freshness === row.freshness
        ? row
        : {
            ...row,
            freshness,
            value_label: freshness === "LIVE" ? row.value_label : "last_known",
          };
    },
    [effectiveFreshness],
  );

  const visibleIndices = useMemo(
    () => (payload?.indices ?? []).map((row) => effectiveRow(row, "index")),
    [payload?.indices, effectiveRow],
  );
  const visibleSectors = useMemo(
    () => (payload?.sectors ?? []).map((row) => effectiveRow(row, "index")),
    [payload?.sectors, effectiveRow],
  );
  const visibleWatchlist = useMemo(() => {
    const rows = (payload?.watchlist ?? []).map((row) => effectiveRow(row, "equity"));
    if (activeWatchlistId === null) return rows;
    return rows.filter((row) => row.watchlist_id === activeWatchlistId);
  }, [payload?.watchlist, activeWatchlistId, effectiveRow]);

  const simulated = useMemo(() => {
    const rows = [
      ...(payload?.indices ?? []),
      ...(payload?.sectors ?? []),
      ...(payload?.watchlist ?? []),
    ];
    return rows.some((row) => row.freshness === "SIMULATED" || row.source === "simulated");
  }, [payload]);

  async function addSymbol(event: FormEvent) {
    event.preventDefault();
    await submitSymbol(exchange, symbol);
  }

  async function submitSymbol(targetExchange: string, targetSymbol: string) {
    setFormError("");
    const watchlistId = activeWatchlistId ?? watchlists[0]?.id;
    if (!watchlistId) {
      setFormError("Watchlist is unavailable.");
      return;
    }
    const res = await fetch(`${API_URL}/api/watchlists/${watchlistId}/items`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ exchange: targetExchange, tradingsymbol: targetSymbol }),
    });
    if (!res.ok) {
      const body = (await res.json()) as { detail?: string };
      setFormError(body.detail ?? "Could not add that symbol.");
      return;
    }
    setSymbol("");
    setSuggestions([]);
    await refreshListsAndQuotes();
  }

  async function removeSymbol(row: Quote) {
    if (!row.watchlist_id || !row.instrument_id) return;
    await fetch(`${API_URL}/api/watchlists/${row.watchlist_id}/items/${row.instrument_id}`, {
      method: "DELETE",
    });
    await refreshListsAndQuotes();
  }

  async function createWatchlist(event: FormEvent) {
    event.preventDefault();
    const clean = newWatchlistName.trim();
    if (!clean) return;
    const res = await fetch(`${API_URL}/api/watchlists`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name: clean }),
    });
    if (res.ok) {
      const created = (await res.json()) as WatchlistSummary;
      setNewWatchlistName("");
      setActiveWatchlistId(created.id);
      await refreshListsAndQuotes();
    }
  }

  async function deleteCurrentWatchlist() {
    if (activeWatchlistId === null || watchlists.length <= 1) return;
    await fetch(`${API_URL}/api/watchlists/${activeWatchlistId}`, { method: "DELETE" });
    setActiveWatchlistId(null);
    await refreshListsAndQuotes();
  }

  async function refreshNewsFeeds() {
    setNewsLoading(true);
    try {
      const res = await fetch(`${API_URL}/api/news/refresh`, { method: "POST" });
      if (res.ok) {
        const body = (await res.json()) as NewsPayload;
        setNews(body);
      }
    } finally {
      setNewsLoading(false);
    }
  }

  async function runAiSummary() {
    setAiLoading(true);
    try {
      const res = await fetch(`${API_URL}/api/ai/summary`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          exchange: selected?.exchange ?? "NSE",
          tradingsymbol: selected?.tradingsymbol ?? "NIFTY 50",
          timeframe,
        }),
      });
      if (res.ok) {
        const body = (await res.json()) as AiSummaryResponse;
        setAiResult(body);
      }
    } finally {
      setAiLoading(false);
    }
  }

  function onWatchKey(event: KeyboardEvent<HTMLUListElement>) {
    if (!visibleWatchlist.length || !selected) return;
    const index = visibleWatchlist.findIndex(
      (row) => row.exchange === selected.exchange && row.tradingsymbol === selected.tradingsymbol,
    );
    if (event.key === "ArrowDown") {
      event.preventDefault();
      setSelected(
        visibleWatchlist[Math.min(visibleWatchlist.length - 1, Math.max(index, 0) + 1)] ??
          visibleWatchlist[0],
      );
    }
    if (event.key === "ArrowUp") {
      event.preventDefault();
      setSelected(visibleWatchlist[Math.max(0, index - 1)] ?? visibleWatchlist[0]);
    }
  }

  const session = payload?.session;
  const selectedEffective = selected
    ? effectiveRow(selected, selected.role === "watch" ? "equity" : "index")
    : null;
  const activeReport = overview?.reports[reportTab];

  const allQuotesPool = useMemo(
    () => [...visibleIndices, ...visibleSectors, ...visibleWatchlist],
    [visibleIndices, visibleSectors, visibleWatchlist],
  );

  return (
    <main className="min-h-screen" style={{ background: "var(--bg-page)" }}>
      {simulated ? <div className="watermark">SIMULATED</div> : null}

      {/* ── Top Header (Groww-style) ── */}
      <header className="app-header">
        <div className="mx-auto flex max-w-[1600px] items-center gap-0 px-4" style={{ height: "52px" }}>
          {/* Logo */}
          <div className="flex shrink-0 items-center gap-2 pr-6">
            <span
              className="brand-badge inline-flex h-8 w-8 items-center justify-center rounded-full text-sm font-bold"
              style={{ background: "linear-gradient(135deg,#00b386,#5367ff)", color: "#fff" }}
            >
              T
            </span>
            <strong className="text-sm font-bold tracking-tight" style={{ color: "var(--text-primary)" }}>
              Trader
            </strong>
          </div>

          {/* Nav tabs — Groww style underline tabs */}
          <nav className="flex h-full items-center">
            {(
              [
                { key: "intraday", label: "Intraday" },
                { key: "swing", label: "Swing" },
                { key: "fno", label: "F&O & Tips" },
                { key: "news", label: "News & AI" },
              ] as const
            ).map((tab) => (
              <button
                key={tab.key}
                type="button"
                onClick={() => setActiveTab(tab.key)}
                className={`nav-tab${activeTab === tab.key ? " active" : ""}`}
              >
                {tab.label}
              </button>
            ))}
          </nav>

          {/* Right side */}
          <div className="ml-auto flex items-center gap-2">
            {/* Session badge */}
            <span
              className="hidden text-xs font-medium sm:inline"
              style={{
                color:
                  session?.state === "OPEN" || session?.state === "SPECIAL_SESSION"
                    ? "var(--accent-up)"
                    : session?.state === "UNKNOWN"
                      ? "var(--accent-down)"
                      : "#b45309",
              }}
            >
              {session?.label ?? "Session unavailable"}
            </span>

            {/* Clock */}
            <span className="num hidden text-xs md:inline" style={{ color: "var(--text-muted)" }}>
              {clock} IST
            </span>

            {/* Provider badge */}
            {status?.provider === "simulated" || selectedEffective?.freshness === "SIMULATED" ? (
              <span className="pill pill-sim">SIMULATED</span>
            ) : status?.session_state ? (
              <span className="pill pill-active">{status.session_state}</span>
            ) : null}

            {/* Kite / Groww login */}
            {status?.login_path && !status.connected ? (
              <a
                className="btn btn-primary px-3 py-1 text-xs"
                href={`${API_URL}${status.login_path}`}
              >
                {status.provider === "groww" ? "Reconnect Groww" : "Log in to Kite"}
              </a>
            ) : null}

            {/* Error */}
            {httpError ? (
              <span className="text-xs" style={{ color: "var(--accent-down)" }}>
                API error
              </span>
            ) : !apiReachable ? (
              <span className="text-xs" style={{ color: "var(--accent-down)" }}>
                API unreachable
              </span>
            ) : null}

            {/* Theme toggle */}
            <button
              type="button"
              onClick={() => setIsDark((d) => !d)}
              className="btn-icon"
              title="Toggle Light / Dark theme"
            >
              {isDark ? "☀" : "🌙"}
            </button>

            {/* Alerts */}
            <button
              type="button"
              onClick={() => setAlertsOpen(true)}
              className={(alerts?.unread_count ?? 0) > 0 ? "btn btn-primary px-3 py-1 text-xs" : "btn px-3 py-1 text-xs"}
            >
              Alerts{(alerts?.unread_count ?? 0) > 0 ? ` (${alerts!.unread_count})` : " (0)"}
            </button>
          </div>
        </div>

        {/* ── Index Ticker Strip (Groww-style) ── */}
        <div className="ticker-bar" style={{ borderTop: "1px solid var(--border-subtle)" }}>
          {[...visibleIndices, ...visibleSectors].map((row) => {
            const isSelected =
              selectedEffective?.exchange === row.exchange &&
              selectedEffective?.tradingsymbol === row.tradingsymbol;
            const numericChange = row.change !== null ? Number(row.change) : null;
            const isUp = numericChange !== null && numericChange > 0;
            const isDn = numericChange !== null && numericChange < 0;
            return (
              <button
                key={`${row.exchange}:${row.tradingsymbol}:${row.label}`}
                type="button"
                onClick={() => setSelected(row)}
                className={`ticker-pill${isSelected ? " active" : ""}`}
              >
                <span className="t-name">{row.label ?? row.tradingsymbol}</span>
                <span className="t-price" style={{ color: "var(--text-primary)" }}>
                  {row.last_price ?? "—"}
                </span>
                <span
                  className={`t-chg${isUp ? " up" : isDn ? " dn" : ""}`}
                >
                  {numericChange !== null ? (numericChange > 0 ? "▲" : numericChange < 0 ? "▼" : "") : ""}{" "}
                  {row.change_pct ?? "0"}%
                </span>
              </button>
            );
          })}
          <div className="ml-auto shrink-0 flex items-center gap-2 pl-2">
            <button
              type="button"
              onClick={() => setActiveTab(activeTab === "all" ? "intraday" : "all")}
              className="btn px-2.5 py-1 text-xs"
              style={{ fontSize: "0.7rem" }}
            >
              {activeTab === "all" ? "Tabbed" : "Show All"}
            </button>
          </div>
        </div>
      </header>

      {/* ── Simulated banner ── */}
      {(status?.provider === "simulated" || simulated) ? (
        <div
          className="text-center text-xs py-1.5 font-medium"
          style={{
            background: "rgba(245,158,11,0.08)",
            borderBottom: "1px solid rgba(245,158,11,0.2)",
            color: "#b45309",
          }}
        >
          SIMULATED / FIXTURE DATA — NOT LIVE MARKET. Do not treat simulated prices as live execution.
        </div>
      ) : null}

      {session?.state === "UNKNOWN" ? (
        <div
          className="mx-4 mt-2 rounded-xl px-4 py-2 text-xs"
          style={{
            background: "rgba(235,91,60,0.07)",
            border: "1px solid rgba(235,91,60,0.3)",
            color: "var(--accent-down)",
          }}
        >
          Holiday calendar status is UNKNOWN ({session.label}). The terminal will not assume the market is open.
        </div>
      ) : null}

      {/* ── Main content area ── */}
      <div className="mx-auto max-w-[1600px] px-4 py-4">

        {/* ══ F&O & Tips tab ══ */}
        {activeTab === "fno" || activeTab === "all" ? (
          <div className="mb-4">
            <TipsSection
              selected={selectedEffective}
              quotesPool={allQuotesPool}
              analysis={analysis}
              timeframe={timeframe}
              isSimulated={
                status?.provider === "simulated" || selectedEffective?.freshness === "SIMULATED"
              }
            />
          </div>
        ) : null}

        {/* ══ Intraday tab — Watchlist + Chart ══ */}
        {activeTab === "intraday" || activeTab === "all" ? (
          <section className="mb-4 grid gap-4 lg:grid-cols-[300px_1fr]">
            {/* Watchlist panel */}
            <div className="card overflow-hidden">
              {/* Header */}
              <div
                className="flex items-center justify-between gap-2 px-4 py-3"
                style={{ borderBottom: "1px solid var(--border-subtle)" }}
              >
                <span className="section-label">Watchlist</span>
                <div className="flex items-center gap-1.5">
                  {watchlists.length > 0 ? (
                    <select
                      aria-label="Active watchlist"
                      value={activeWatchlistId ?? watchlists[0]?.id}
                      onChange={(e) => setActiveWatchlistId(Number(e.target.value))}
                      className="form-select text-xs"
                    >
                      {watchlists.map((item) => (
                        <option key={item.id} value={item.id}>{item.name}</option>
                      ))}
                    </select>
                  ) : null}
                  {watchlists.length > 1 ? (
                    <button
                      type="button"
                      onClick={() => void deleteCurrentWatchlist()}
                      className="btn px-2 py-1 text-xs"
                      style={{ color: "var(--accent-down)", borderColor: "transparent", background: "transparent" }}
                    >
                      Delete
                    </button>
                  ) : null}
                </div>
              </div>

              {/* New watchlist */}
              <form
                onSubmit={createWatchlist}
                className="flex gap-2 px-3 py-2"
                style={{ borderBottom: "1px solid var(--border-subtle)" }}
              >
                <input
                  value={newWatchlistName}
                  onChange={(e) => setNewWatchlistName(e.target.value)}
                  placeholder="New watchlist name"
                  className="form-input w-full px-2.5 py-1.5 text-xs"
                />
                <button type="submit" className="btn px-3 py-1 text-xs">New</button>
              </form>

              {/* Add symbol */}
              <form
                onSubmit={addSymbol}
                className="relative flex gap-2 p-3"
                style={{ borderBottom: "1px solid var(--border-subtle)" }}
              >
                <select
                  value={exchange}
                  onChange={(e) => setExchange(e.target.value)}
                  className="form-select shrink-0 text-xs"
                >
                  <option>NSE</option>
                  <option>BSE</option>
                </select>
                <input
                  value={symbol}
                  onChange={(e) => setSymbol(e.target.value)}
                  placeholder="Search symbol..."
                  className="form-input w-full px-2.5 py-1.5 text-xs uppercase"
                />
                <button type="submit" className="btn-primary shrink-0 px-3 py-1.5 text-xs">Add</button>
                {suggestions.length > 0 ? (
                  <ul className="dropdown absolute left-3 right-3 top-14 z-20 max-h-52 overflow-y-auto">
                    {suggestions.map((item) => (
                      <li key={item.id}>
                        <button
                          type="button"
                          onClick={() => void submitSymbol(item.exchange, item.tradingsymbol)}
                          className="dropdown-item w-full text-left"
                        >
                          <span className="font-semibold" style={{ color: "var(--text-primary)" }}>
                            {item.exchange}:{item.tradingsymbol}
                          </span>
                          <span className="truncate text-xs" style={{ color: "var(--text-muted)" }}>
                            {item.name ?? ""}
                          </span>
                        </button>
                      </li>
                    ))}
                  </ul>
                ) : null}
              </form>
              {formError ? (
                <p className="px-3 pb-2 text-xs" style={{ color: "var(--accent-down)" }}>{formError}</p>
              ) : null}

              {/* Symbol rows */}
              <ul tabIndex={0} onKeyDown={onWatchKey}>
                {visibleWatchlist.map((row) => {
                  const isActive =
                    selectedEffective?.exchange === row.exchange &&
                    selectedEffective?.tradingsymbol === row.tradingsymbol;
                  return (
                    <li
                      key={row.instrument_id}
                      className={`watch-row${isActive ? " active" : ""}`}
                    >
                      <button type="button" className="flex-1 text-left" onClick={() => setSelected(row)}>
                        <div className="flex items-center justify-between gap-1 text-xs">
                          <span className="font-semibold" style={{ color: "var(--text-primary)" }}>
                            {row.exchange}:{row.tradingsymbol}
                          </span>
                          <FreshnessBadge freshness={row.freshness} />
                        </div>
                        <Price row={row} />
                        <div className="text-[10px]" style={{ color: "var(--text-muted)" }}>
                          {row.value_label === "live" ? "live" : "last known"}
                          {row.exchange_timestamp ? ` · ${stamp(row.exchange_timestamp)} IST` : ""}
                        </div>
                      </button>
                      <button
                        type="button"
                        className="shrink-0 text-xs"
                        style={{ color: "var(--text-muted)" }}
                        onMouseEnter={(e) => ((e.target as HTMLElement).style.color = "var(--accent-down)")}
                        onMouseLeave={(e) => ((e.target as HTMLElement).style.color = "var(--text-muted)")}
                        onClick={() => void removeSymbol(row)}
                      >
                        ×
                      </button>
                    </li>
                  );
                })}
                {visibleWatchlist.length === 0 ? (
                  <li className="px-4 py-8 text-center text-sm" style={{ color: "var(--text-muted)" }}>
                    No symbols yet.
                    <br />
                    <span className="text-xs">Search NSE/BSE symbols above to track them.</span>
                  </li>
                ) : null}
              </ul>
            </div>

            {/* Chart panel */}
            <div className="card overflow-hidden">
              {/* Chart header */}
              <div
                className="flex flex-wrap items-center gap-2 px-4 py-3"
                style={{ borderBottom: "1px solid var(--border-subtle)" }}
              >
                <strong className="text-sm font-bold" style={{ color: "var(--text-primary)" }}>
                  {selectedEffective
                    ? `${selectedEffective.exchange}:${selectedEffective.tradingsymbol}`
                    : "Chart"}
                </strong>
                {selectedEffective ? <FreshnessBadge freshness={selectedEffective.freshness} /> : null}
                {selectedEffective?.exchange_timestamp ? (
                  <span className="text-xs" style={{ color: "var(--text-muted)" }}>
                    {selectedEffective.value_label === "live" ? "live" : "last known"} ·{" "}
                    {stamp(selectedEffective.exchange_timestamp)} IST
                  </span>
                ) : null}
                <div className="ml-auto flex flex-wrap gap-1">
                  {TIMEFRAMES.map((item) => (
                    <button
                      key={item.key}
                      type="button"
                      onClick={() => setTimeframe(item.key)}
                      className={`chip${timeframe === item.key ? " active" : ""}`}
                    >
                      {item.label}
                    </button>
                  ))}
                  <button
                    type="button"
                    className="chip"
                    onClick={() => setMode(mode === "candle" ? "line" : "candle")}
                  >
                    {mode === "candle" ? "Line" : "Candle"}
                  </button>
                </div>
              </div>

              {/* Overlay toggles */}
              <div
                className="flex flex-wrap items-center gap-1.5 px-4 py-2 text-xs"
                style={{ borderBottom: "1px solid var(--border-subtle)", color: "var(--text-muted)" }}
              >
                <span className="font-medium">Draw:</span>
                {(["ema20", "ema50", "vwap", "bb", "sr"] as const).map((key) => (
                  <button
                    key={key}
                    type="button"
                    onClick={() => setToggles((prev) => ({ ...prev, [key]: !prev[key] }))}
                    className={`chip${toggles[key] ? " active" : ""}`}
                  >
                    {key.toUpperCase()}
                  </button>
                ))}
                {activeSetup &&
                selectedEffective &&
                activeSetup.exchange === selectedEffective.exchange &&
                activeSetup.tradingsymbol === selectedEffective.tradingsymbol ? (
                  <div className="ml-auto flex items-center gap-2 text-xs" style={{ color: "#b45309" }}>
                    <span>Overlay: {activeSetup.setup_type} ({activeSetup.direction?.toUpperCase() ?? "—"})</span>
                    <button type="button" onClick={() => setActiveSetup(null)} className="btn px-2 py-0.5 text-xs">
                      Clear
                    </button>
                  </div>
                ) : null}
              </div>

              {chartError ? (
                <p className="px-4 py-2 text-sm" style={{ color: "var(--text-muted)" }}>{chartError}</p>
              ) : null}
              {candles.some((bar) => bar.has_gap) ? (
                <p className="px-4 pt-2 text-xs" style={{ color: "#b45309" }}>
                  One or more resampled bars contain missing minutes (gaps not interpolated).
                </p>
              ) : null}
              {candles.every((bar) => bar.volume === null) && candles.length > 0 ? (
                <p className="px-4 pt-2 text-xs" style={{ color: "var(--text-muted)" }}>Volume unavailable on this series.</p>
              ) : null}
              <PriceChart
                candles={candles}
                mode={mode}
                overlays={analysis?.overlays}
                srZones={[
                  ...(analysis?.structure.support_zones ?? []),
                  ...(analysis?.structure.resistance_zones ?? []),
                ]}
                toggles={toggles}
                activeSetup={
                  activeSetup &&
                  selectedEffective &&
                  activeSetup.exchange === selectedEffective.exchange &&
                  activeSetup.tradingsymbol === selectedEffective.tradingsymbol
                    ? activeSetup
                    : null
                }
                exchange={selectedEffective?.exchange}
                tradingsymbol={selectedEffective?.tradingsymbol}
                timeframe={timeframe}
                isSimulated={
                  status?.provider === "simulated" || selectedEffective?.freshness === "SIMULATED"
                }
                isDark={isDark}
              />
            </div>
          </section>
        ) : null}

        {/* ══ Intraday tab — Technical Analysis + Market Breadth ══ */}
        {activeTab === "intraday" || activeTab === "all" ? (
          <section className="mb-4 grid gap-4 lg:grid-cols-2">
            {/* Technical Analysis */}
            <div className="card p-4">
              <div
                className="mb-3 flex items-center justify-between gap-2 pb-3"
                style={{ borderBottom: "1px solid var(--border-subtle)" }}
              >
                <span className="section-label">
                  Technical Analysis — {analysis?.tradingsymbol ?? "—"} · {timeframe}
                </span>
                <div className="flex items-center gap-2 text-xs" style={{ color: "var(--text-muted)" }}>
                  <span>{analysis ? `${analysis.bar_count} bars` : "—"}</span>
                  <FreshnessBadge freshness={analysis?.freshness ?? "UNAVAILABLE"} />
                </div>
              </div>
              {analysis ? (
                <div className="space-y-3 text-xs">
                  <div className="flex flex-wrap gap-2">
                    <span className="card-inner px-2.5 py-1">
                      Trend:{" "}
                      <strong style={{ color: "var(--text-primary)" }}>
                        {analysis.structure.trend}
                      </strong>{" "}
                      ({analysis.structure.structure_label})
                    </span>
                    <span className="card-inner px-2.5 py-1">
                      Vol spike:{" "}
                      {analysis.structure.volume_spike.status === "ok"
                        ? analysis.structure.volume_spike.is_spike
                          ? `YES (${analysis.structure.volume_spike.ratio}x)`
                          : `No (${analysis.structure.volume_spike.ratio}x)`
                        : "insufficient data"}
                    </span>
                    <span className="card-inner px-2.5 py-1">
                      Volatility:{" "}
                      {analysis.structure.volatility.status === "ok"
                        ? analysis.structure.volatility.is_unusual
                          ? `Unusual (${analysis.structure.volatility.ratio}x ATR)`
                          : `Normal (${analysis.structure.volatility.ratio}x ATR)`
                        : "insufficient data"}
                    </span>
                  </div>
                  {analysis.structure.signals.length > 0 ? (
                    <div className="flex flex-wrap gap-1.5">
                      {analysis.structure.signals.map((sig, i) => (
                        <span
                          key={`${sig.kind}-${i}`}
                          className="rounded-full border px-2 py-0.5"
                          style={{
                            borderColor:
                              sig.direction === "bullish"
                                ? "rgba(0,179,134,0.4)"
                                : "rgba(235,91,60,0.4)",
                            background:
                              sig.direction === "bullish"
                                ? "rgba(0,179,134,0.07)"
                                : "rgba(235,91,60,0.07)",
                            color:
                              sig.direction === "bullish"
                                ? "var(--accent-up)"
                                : "var(--accent-down)",
                          }}
                        >
                          {sig.kind} ({sig.direction}
                          {sig.level ? ` @ ${sig.level}` : ""})
                        </span>
                      ))}
                    </div>
                  ) : null}
                  <div className="grid grid-cols-2 gap-2 sm:grid-cols-3">
                    {Object.entries(analysis.indicators).map(([key, ind]) => (
                      <div key={key} className="card-inner p-2.5">
                        <div
                          className="flex items-center justify-between gap-1 text-[11px]"
                          style={{ color: "var(--text-muted)" }}
                        >
                          <span>{ind.name}</span>
                          {ind.volume_freshness ? (
                            <span className="text-[10px]" style={{ color: "#b45309" }}>
                              vol {ind.volume_freshness}
                            </span>
                          ) : null}
                        </div>
                        <div
                          className="num mt-0.5 text-sm font-semibold"
                          style={{ color: "var(--text-primary)" }}
                        >
                          {ind.status !== "ok"
                            ? "insufficient data"
                            : ind.upper && ind.lower
                              ? `${ind.lower}–${ind.upper}`
                              : ind.k && ind.d
                                ? `K ${ind.k} / D ${ind.d}`
                                : ind.levels
                                  ? `${ind.trend} (${ind.levels["0.618"]})`
                                  : `${ind.value ?? "—"}${ind.direction ? ` (${ind.direction})` : ""}`}
                        </div>
                      </div>
                    ))}
                  </div>
                </div>
              ) : (
                <p className="text-xs" style={{ color: "var(--text-muted)" }}>
                  {selected
                    ? "Technical analysis unavailable (waiting for HTTP API response)."
                    : "Select an instrument to compute indicators."}
                </p>
              )}
            </div>

            {/* Market Breadth */}
            <div className="card p-4">
              <div
                className="mb-3 flex items-center justify-between gap-2 pb-3"
                style={{ borderBottom: "1px solid var(--border-subtle)" }}
              >
                <span className="section-label">Market Breadth, Flows & Reports</span>
                <div className="flex gap-1">
                  {(["pre_market", "closing", "next_day_prep"] as const).map((tab) => (
                    <button
                      key={tab}
                      type="button"
                      onClick={() => setReportTab(tab)}
                      className={`chip${reportTab === tab ? " active" : ""}`}
                    >
                      {tab === "pre_market" ? "Pre-market" : tab === "closing" ? "Closing" : "Next-day"}
                    </button>
                  ))}
                </div>
              </div>
              {overview ? (
                <div className="space-y-3 text-xs">
                  <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                    <div className="card-inner p-3">
                      <div className="flex items-center justify-between">
                        <span style={{ color: "var(--text-muted)" }}>
                          Breadth ({overview.breadth.universe_name ?? "Subscribed"})
                        </span>
                        <FreshnessBadge
                          freshness={overview.breadth.status === "OK" ? "LIVE" : "UNAVAILABLE"}
                        />
                      </div>
                      <div className="mt-1.5" style={{ color: "var(--text-primary)" }}>
                        {overview.breadth.status === "OK"
                          ? `Adv ${overview.breadth.advances} / Dec ${overview.breadth.declines} (A/D ${overview.breadth.ad_ratio})`
                          : overview.breadth.reason}
                      </div>
                      {overview.breadth.refresh_age_seconds != null ? (
                        <div className="num mt-1 text-[10px]" style={{ color: "var(--text-muted)" }}>
                          Updated {overview.breadth.refresh_age_seconds}s ago
                        </div>
                      ) : null}
                    </div>
                    <div className="card-inner p-3">
                      <div className="flex items-center justify-between">
                        <span style={{ color: "var(--text-muted)" }}>FII/DII & Global</span>
                        <FreshnessBadge freshness="UNAVAILABLE" />
                      </div>
                      <div className="mt-1.5" style={{ color: "var(--text-muted)" }}>
                        FII/DII: {overview.external.fii_dii.status} · Global:{" "}
                        {overview.external.global_markets.status}
                      </div>
                    </div>
                  </div>
                  {activeReport ? (
                    <div className="card-inner p-3">
                      <div className="flex items-center justify-between">
                        <strong style={{ color: "var(--text-primary)" }}>
                          {activeReport.title}
                          {activeReport.persisted ? " · Saved" : ""}
                        </strong>
                        <span style={{ color: "var(--text-muted)" }}>{activeReport.session_state}</span>
                      </div>
                      <p className="mt-1.5" style={{ color: "var(--text-secondary)" }}>
                        Breadth: {activeReport.breadth_summary} · Top sector:{" "}
                        {activeReport.sector_leaders.top
                          ? `${activeReport.sector_leaders.top.label} (${activeReport.sector_leaders.top.change_pct ?? "—"}%)`
                          : "—"}
                      </p>
                      {activeReport.checklist?.length ? (
                        <ul className="mt-1.5 list-inside list-disc text-[11px]" style={{ color: "var(--text-muted)" }}>
                          {activeReport.checklist.map((item) => (
                            <li key={item}>{item}</li>
                          ))}
                        </ul>
                      ) : null}
                    </div>
                  ) : null}
                </div>
              ) : null}
            </div>
          </section>
        ) : null}

        {/* ══ News & AI tab ══ */}
        {activeTab === "news" || activeTab === "all" ? (
          <section className="mb-4 grid gap-4 lg:grid-cols-2">
            {/* News */}
            <div className="card p-4">
              <div
                className="mb-3 flex flex-wrap items-center justify-between gap-2 pb-3"
                style={{ borderBottom: "1px solid var(--border-subtle)" }}
              >
                <div className="flex items-center gap-2">
                  <span className="section-label">News Intelligence & Official Feeds</span>
                  <span
                    className="pill"
                    style={
                      news?.llm_status === "ACTIVE"
                        ? { background: "rgba(0,179,134,0.1)", borderColor: "rgba(0,179,134,0.35)", color: "#007a60" }
                        : { background: "rgba(245,158,11,0.1)", borderColor: "rgba(245,158,11,0.35)", color: "#b45309" }
                    }
                  >
                    {news?.llm_status ?? "LLM not configured"}
                  </span>
                </div>
                <button
                  type="button"
                  disabled={newsLoading}
                  onClick={() => void refreshNewsFeeds()}
                  className="btn px-3 py-1.5 text-xs"
                >
                  {newsLoading ? "Refreshing..." : "⟳ Refresh"}
                </button>
              </div>
              {news?.feed_errors.length ? (
                <p className="mb-2 text-xs" style={{ color: "#b45309" }}>
                  {news.feed_errors.length} feed(s) failed to respond.
                </p>
              ) : null}
              <ul className="max-h-80 space-y-2 overflow-y-auto pr-1 text-xs">
                {(news?.active_items ?? news?.items ?? []).map((item) => (
                  <li key={item.url} className="card-inner p-3">
                    <div className="mb-1.5 flex flex-wrap items-center gap-1">
                      <span
                        className="pill"
                        style={
                          item.classification === "FACT"
                            ? { background: "rgba(0,179,134,0.1)", borderColor: "rgba(0,179,134,0.35)", color: "#007a60" }
                            : { background: "rgba(245,158,11,0.1)", borderColor: "rgba(245,158,11,0.35)", color: "#b45309" }
                        }
                      >
                        {item.classification}
                      </span>
                      {item.sentiment ? (
                        <span
                          className="pill"
                          style={
                            item.sentiment === "positive"
                              ? { background: "rgba(0,179,134,0.07)", borderColor: "rgba(0,179,134,0.3)", color: "var(--accent-up)" }
                              : item.sentiment === "negative"
                                ? { background: "rgba(235,91,60,0.07)", borderColor: "rgba(235,91,60,0.3)", color: "var(--accent-down)" }
                                : { background: "rgba(100,116,139,0.07)", borderColor: "rgba(100,116,139,0.25)", color: "var(--text-muted)" }
                          }
                        >
                          {item.sentiment}
                        </span>
                      ) : null}
                      <span style={{ color: "var(--text-muted)" }}>
                        {item.source} · {item.age_hours}h ago
                      </span>
                    </div>
                    <a
                      href={item.url}
                      target="_blank"
                      rel="noreferrer"
                      className="font-medium leading-snug underline-offset-2 hover:underline"
                      style={{ color: "var(--text-primary)" }}
                    >
                      {item.title}
                    </a>
                    {item.short_term_impact ? (
                      <div className="mt-1 text-[11px]" style={{ color: "var(--text-secondary)" }}>
                        Short-term: {item.short_term_impact}
                      </div>
                    ) : null}
                  </li>
                ))}
                {(news?.active_items ?? news?.items ?? []).length === 0 ? (
                  <li className="text-center py-6" style={{ color: "var(--text-muted)" }}>
                    No active news items. Click Refresh to pull RSS.
                  </li>
                ) : null}
              </ul>
            </div>

            {/* AI Summary */}
            <div className="card p-4">
              <div
                className="mb-3 flex flex-wrap items-center justify-between gap-2 pb-3"
                style={{ borderBottom: "1px solid var(--border-subtle)" }}
              >
                <div className="flex items-center gap-2">
                  <span className="section-label">AI Grounded Market Summary</span>
                  <span className="pill pill-sim">
                    {aiResult?.output?.edge_status ?? "NO_PROVEN_EDGE"}
                  </span>
                </div>
                <div className="flex gap-2">
                  {aiResult?.facts ? (
                    <button
                      type="button"
                      onClick={() => setShowFacts((prev) => !prev)}
                      className="btn px-2.5 py-1.5 text-xs"
                    >
                      {showFacts ? "Hide facts" : "Facts JSON"}
                    </button>
                  ) : null}
                  <button
                    type="button"
                    disabled={aiLoading}
                    onClick={() => void runAiSummary()}
                    className="btn-primary px-3 py-1.5 text-xs"
                  >
                    {aiLoading ? "Analyzing..." : "✦ Explain facts"}
                  </button>
                </div>
              </div>
              {aiResult ? (
                <div className="space-y-2.5 text-xs">
                  <div className="flex items-center gap-2">
                    <FreshnessBadge freshness={aiResult.status === "OK" ? "LIVE" : "UNAVAILABLE"} />
                    <span style={{ color: "var(--text-muted)" }}>
                      {aiResult.provider
                        ? `${aiResult.provider}:${aiResult.model}`
                        : aiResult.llm_status ?? "LLM not configured"}
                    </span>
                  </div>
                  {aiResult.reason ? (
                    <p style={{ color: "#b45309" }}>{aiResult.reason}</p>
                  ) : null}
                  {aiResult.output ? (
                    <div className="card-inner space-y-2 p-3" style={{ color: "var(--text-primary)" }}>
                      <p>{aiResult.output.summary}</p>
                      <ul className="space-y-1">
                        {aiResult.output.reasons.map((r, i) => (
                          <li key={`${r.fact_id}-${i}`}>
                            <span
                              className="rounded border px-1.5 py-0.5 text-[10px]"
                              style={{
                                borderColor: "var(--border-subtle)",
                                background: "var(--bg-card)",
                                color: "var(--text-muted)",
                              }}
                            >
                              {r.fact_id}
                            </span>{" "}
                            {r.text}
                          </li>
                        ))}
                      </ul>
                      {aiResult.output.missing_or_stale_notice ? (
                        <p style={{ color: "#b45309" }}>{aiResult.output.missing_or_stale_notice}</p>
                      ) : null}
                    </div>
                  ) : null}
                  {showFacts ? (
                    <pre
                      className="card-inner max-h-48 overflow-auto p-3 text-[11px]"
                      style={{ color: "var(--text-secondary)" }}
                    >
                      {JSON.stringify(aiResult.facts, null, 2)}
                    </pre>
                  ) : null}
                </div>
              ) : (
                <p className="text-xs" style={{ color: "var(--text-muted)" }}>
                  Click <strong>Explain facts</strong> to build a precomputed Facts JSON and run a
                  numeric-guarded LLM explanation (requires LLM configured in backend .env).
                </p>
              )}
            </div>
          </section>
        ) : null}

        {/* ══ Swing tab ══ */}
        {activeTab === "swing" || activeTab === "all" ? (
          <>
            {activeTab === "swing" ? (
              <div className="card mb-4 flex flex-wrap items-center justify-between gap-3 px-4 py-3">
                <div className="flex flex-wrap items-center gap-3">
                  <span
                    className="pill pill-active"
                    style={{ padding: "0.2rem 0.75rem", fontSize: "0.7rem" }}
                  >
                    SHORT / LONG TERM
                  </span>
                  <strong className="text-sm font-bold" style={{ color: "var(--text-primary)" }}>
                    {selectedEffective
                      ? `${selectedEffective.exchange}:${selectedEffective.tradingsymbol}`
                      : "NIFTY 50"}
                  </strong>
                  {selectedEffective ? (
                    <span className="num text-sm font-semibold" style={{ color: "var(--text-primary)" }}>
                      {selectedEffective.last_price ?? "—"}{" "}
                      <span
                        style={{
                          color:
                            Number(selectedEffective.change ?? 0) >= 0
                              ? "var(--accent-up)"
                              : "var(--accent-down)",
                        }}
                      >
                        ({selectedEffective.change_pct ?? "0"}%)
                      </span>
                    </span>
                  ) : null}
                </div>
                <div className="flex flex-wrap items-center gap-1.5">
                  <span className="text-xs" style={{ color: "var(--text-muted)" }}>
                    Horizon chart:
                  </span>
                  {(
                    [
                      { key: "1d", label: "Daily" },
                      { key: "1w", label: "Weekly" },
                      { key: "1mo", label: "Monthly" },
                    ] as const
                  ).map((item) => (
                    <button
                      key={item.key}
                      type="button"
                      onClick={() => {
                        setTimeframe(item.key);
                        setActiveTab("intraday");
                      }}
                      className="chip"
                    >
                      {item.label}
                    </button>
                  ))}
                </div>
              </div>
            ) : null}
            <Phase45Panels
              selected={selectedEffective}
              timeframe={timeframe}
              onSelectSetup={setActiveSetup}
            />
          </>
        ) : null}

        {activeTab === "fno" || activeTab === "all" ? (
          <OptionsPanel selected={selectedEffective} />
        ) : null}

        {activeTab === "news" || activeTab === "all" ? <MarketOutlookPanel /> : null}
      </div>

      <AlertsDrawer
        open={alertsOpen}
        onClose={() => setAlertsOpen(false)}
        data={alerts}
        defaultExchange={selectedEffective?.exchange ?? "NSE"}
        defaultSymbol={selectedEffective?.tradingsymbol ?? "NIFTY 50"}
        onRefresh={refreshListsAndQuotes}
      />
    </main>
  );
}

function Price({ row }: { row: Quote }) {
  const numericChange = row.change !== null ? Number(row.change) : null;
  const color =
    numericChange === null || numericChange === 0
      ? "text-white/50"
      : numericChange > 0
        ? "text-up"
        : "text-down";
  const arrow =
    numericChange === null || numericChange === 0 ? "" : numericChange > 0 ? "▲ " : "▼ ";
  return (
    <div className="mt-1.5 flex items-baseline gap-2.5">
      <div className="num text-lg font-semibold text-white/95">{row.last_price ?? "—"}</div>
      <div className={`num text-xs font-medium ${color}`}>
        {arrow}
        {row.change ?? "—"} {row.change_pct ? `(${row.change_pct}%)` : ""}
      </div>
    </div>
  );
}

function FreshnessBadge({ freshness }: { freshness: Quote["freshness"] }) {
  const tone =
    freshness === "LIVE"
      ? "text-up border-up/40 bg-up/10"
      : freshness === "SIMULATED"
        ? "text-amber-300 border-amber-300/40 bg-amber-400/10"
        : freshness === "STALE" || freshness === "DELAYED"
          ? "text-amber-300 border-amber-300/40 bg-amber-400/10"
          : "text-white/50 border-white/15 bg-white/5";
  return (
    <span className={`rounded-full border px-2 py-0.5 text-[10px] font-medium tracking-wide ${tone}`}>
      {freshness}
    </span>
  );
}

function stamp(value: string) {
  return new Intl.DateTimeFormat("en-IN", {
    timeZone: "Asia/Kolkata",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  }).format(new Date(value));
}
