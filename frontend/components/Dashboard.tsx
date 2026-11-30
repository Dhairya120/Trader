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

  function onWatchKey(event: KeyboardEvent<HTMLDivElement>) {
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
    <main className="min-h-screen">
      {simulated ? <div className="watermark">SIMULATED</div> : null}
      <header className="glass-header sticky top-0 z-30">
        <div className="mx-auto flex max-w-[1440px] flex-wrap items-center gap-x-4 gap-y-2 px-4 py-2.5 text-xs">
          <div className="flex items-center gap-2">
            <span className="brand-badge inline-flex h-7 w-7 items-center justify-center rounded-full bg-gradient-to-tr from-[#00b386] to-[#5367ff] text-xs font-bold shadow-sm">
              T
            </span>
            <strong className="text-sm font-semibold tracking-tight">Terminal</strong>
          </div>

          <nav className="flex flex-wrap items-center gap-1">
            {(
              [
                { key: "intraday", label: "Intraday" },
                { key: "swing", label: "Short / Long Term" },
                { key: "fno", label: "F&O & Tips" },
                { key: "news", label: "News & AI" },
              ] as const
            ).map((tab) => (
              <button
                key={tab.key}
                type="button"
                onClick={() => setActiveTab(tab.key)}
                className={`rounded-lg px-3 py-1.5 text-xs font-medium transition-all ${
                  activeTab === tab.key
                    ? "glass-pill-active"
                    : "t-secondary hover:bg-black/5 dark:hover:bg-white/5"
                }`}
              >
                {tab.label}
              </button>
            ))}
          </nav>

          <div className="ml-auto flex flex-wrap items-center gap-2">
            <span
              className={`hidden sm:inline font-medium ${
                session?.state === "OPEN" || session?.state === "SPECIAL_SESSION"
                  ? "text-up"
                  : session?.state === "UNKNOWN"
                    ? "text-down"
                    : "text-amber-300"
              }`}
            >
              {session?.label ?? "Session unavailable"}
            </span>
            <span className="num hidden t-muted md:inline">{clock} IST</span>
            {status?.provider === "simulated" || selectedEffective?.freshness === "SIMULATED" ? (
              <span className="rounded-full border border-amber-400/40 bg-amber-400/10 px-2 py-0.5 text-[10px] font-semibold text-amber-300">
                SIMULATED
              </span>
            ) : status?.session_state ? (
              <span className="rounded-full border border-up/40 bg-up/10 px-2 py-0.5 text-[10px] font-semibold text-up">
                {status.session_state}
              </span>
            ) : null}
            {status?.login_path && !status.connected ? (
              <a
                className="glass-pill-active rounded-full px-2.5 py-0.5 text-[11px]"
                href={`${API_URL}${status.login_path}`}
              >
                Log in to Kite
              </a>
            ) : null}
            {httpError ? (
              <span className="text-down">{httpError}</span>
            ) : !apiReachable ? (
              <span className="text-down">API unreachable</span>
            ) : null}
            <button
              type="button"
              onClick={() => setIsDark((d) => !d)}
              className="glass-btn px-2.5 py-1 text-[11px] font-medium"
              title="Toggle Light / Dark theme"
            >
              {isDark ? "☀ Light" : "🌙 Dark"}
            </button>
            <button
              type="button"
              onClick={() => setAlertsOpen(true)}
              className={`rounded-lg px-2.5 py-1 text-xs font-medium transition-all ${
                (alerts?.unread_count ?? 0) > 0
                  ? "border border-amber-300/40 bg-amber-400/10 text-amber-300"
                  : "glass-btn"
              }`}
            >
              Alerts ({alerts?.unread_count ?? 0})
            </button>
          </div>
        </div>
      </header>

      <div className="mx-auto max-w-[1440px]">

      {/* Compact single-line Groww-style Index & Sector Ticker Strip */}
      <section className="glass-panel mx-4 mt-3 flex items-center gap-2 overflow-x-auto px-3 py-2 text-xs">
        {[...visibleIndices, ...visibleSectors].map((row) => {
          const isSelected =
            selectedEffective?.exchange === row.exchange &&
            selectedEffective?.tradingsymbol === row.tradingsymbol;
          const numericChange = row.change !== null ? Number(row.change) : null;
          const changeColor =
            numericChange === null || numericChange === 0
              ? "t-muted"
              : numericChange > 0
                ? "text-up"
                : "text-down";
          return (
            <button
              key={`${row.exchange}:${row.tradingsymbol}:${row.label}`}
              type="button"
              onClick={() => setSelected(row)}
              className={`ticker-item ${isSelected ? "active font-semibold" : ""}`}
            >
              <span className="font-semibold t-primary">{row.label ?? row.tradingsymbol}</span>
              <span className="num font-semibold t-primary">{row.last_price ?? "—"}</span>
              <span className={`num text-[11px] font-medium ${changeColor}`}>
                {row.change ?? "—"} ({row.change_pct ?? "0"}%)
              </span>
            </button>
          );
        })}
        <button
          type="button"
          onClick={() => setActiveTab(activeTab === "all" ? "intraday" : "all")}
          className="glass-btn ml-auto shrink-0 px-2.5 py-1 text-[11px] font-medium"
        >
          {activeTab === "all" ? "Simple Tabs" : "Show All"}
        </button>
      </section>

      {session?.state === "UNKNOWN" ? (
        <div className="mx-4 mt-2 rounded-xl border border-down/35 bg-down/10 px-4 py-2 text-xs text-down">
          Holiday calendar status is UNKNOWN ({session.label}). The terminal will not assume the
          market is open.
        </div>
      ) : null}

      <div className="mt-3" />

      {activeTab === "fno" || activeTab === "all" ? (
        <div className="px-4 pb-4">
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

      {activeTab === "intraday" || activeTab === "all" ? (
      <section className="grid gap-4 px-4 pb-4 lg:grid-cols-[320px_1fr]">
        <div className="glass-panel overflow-hidden" tabIndex={0} onKeyDown={onWatchKey}>
          <div className="flex items-center justify-between gap-2 border-b border-white/[0.08] px-4 py-3">
            <span className="text-xs font-semibold uppercase tracking-widest text-white/60">
              Watchlist
            </span>
            <div className="flex items-center gap-2">
              {watchlists.length > 0 ? (
                <select
                  aria-label="Active watchlist"
                  value={activeWatchlistId ?? watchlists[0]?.id}
                  onChange={(event) => setActiveWatchlistId(Number(event.target.value))}
                  className="glass-input px-2.5 py-1 text-xs"
                >
                  {watchlists.map((item) => (
                    <option key={item.id} value={item.id} className="glass-option">
                      {item.name}
                    </option>
                  ))}
                </select>
              ) : null}
              {watchlists.length > 1 ? (
                <button
                  type="button"
                  onClick={() => void deleteCurrentWatchlist()}
                  className="text-xs text-white/45 transition-colors hover:text-down"
                >
                  Delete
                </button>
              ) : null}
            </div>
          </div>

          <form
            onSubmit={createWatchlist}
            className="flex gap-2 border-b border-white/[0.08] px-3 py-2"
          >
            <input
              value={newWatchlistName}
              onChange={(event) => setNewWatchlistName(event.target.value)}
              placeholder="New watchlist name"
              className="glass-input w-full px-2.5 py-1.5 text-xs placeholder:text-white/35"
            />
            <button type="submit" className="glass-btn px-3 py-1 text-xs font-medium">
              New
            </button>
          </form>

          <form onSubmit={addSymbol} className="relative flex gap-2 border-b border-white/[0.08] p-3">
            <select
              value={exchange}
              onChange={(event) => setExchange(event.target.value)}
              className="glass-input px-2 py-1.5 text-xs"
            >
              <option className="glass-option">NSE</option>
              <option className="glass-option">BSE</option>
            </select>
            <input
              value={symbol}
              onChange={(event) => setSymbol(event.target.value)}
              placeholder="Search symbol..."
              className="glass-input w-full px-2.5 py-1.5 text-xs uppercase placeholder:text-white/35"
            />
            <button type="submit" className="btn-primary px-3 py-1 text-xs">
              Add
            </button>
            {suggestions.length > 0 ? (
              <ul className="glass-dropdown absolute left-3 right-3 top-12 z-20 max-h-48 overflow-y-auto rounded-xl text-xs">
                {suggestions.map((item) => (
                  <li key={item.id}>
                    <button
                      type="button"
                      onClick={() => void submitSymbol(item.exchange, item.tradingsymbol)}
                      className="flex w-full items-center justify-between px-3 py-2 text-left transition-colors hover:bg-white/10"
                    >
                      <span className="font-medium text-white/90">
                        {item.exchange}:{item.tradingsymbol}
                      </span>
                      <span className="truncate pl-2 text-white/45">{item.name ?? ""}</span>
                    </button>
                  </li>
                ))}
              </ul>
            ) : null}
          </form>
          {formError ? <p className="px-3 py-2 text-xs text-down">{formError}</p> : null}
          <ul>
            {visibleWatchlist.map((row) => (
              <li
                key={row.instrument_id}
                className="flex items-center gap-2 border-b border-white/[0.06] px-4 py-2.5 transition-colors hover:bg-white/[0.04]"
              >
                <button type="button" className="flex-1 text-left" onClick={() => setSelected(row)}>
                  <div className="flex items-center justify-between gap-2 text-sm">
                    <span className="font-medium text-white/90">
                      {row.exchange}:{row.tradingsymbol}
                    </span>
                    <FreshnessBadge freshness={row.freshness} />
                  </div>
                  <Price row={row} />
                  <div className="text-[10px] text-white/40">
                    {row.value_label === "live" ? "live" : "last known"}
                    {row.exchange_timestamp ? ` · ${stamp(row.exchange_timestamp)} IST` : ""}
                  </div>
                </button>
                <button
                  type="button"
                  className="text-xs text-white/40 transition-colors hover:text-down"
                  onClick={() => void removeSymbol(row)}
                >
                  Remove
                </button>
              </li>
            ))}
            {visibleWatchlist.length === 0 ? (
              <li className="px-4 py-6 text-center text-xs text-white/40">
                No symbols yet. Search NSE/BSE symbols above to track them.
              </li>
            ) : null}
          </ul>
        </div>

        <div className="glass-panel overflow-hidden">
          <div className="flex flex-wrap items-center gap-2.5 border-b border-white/[0.08] px-4 py-3">
            <strong className="text-sm font-semibold text-white">
              {selectedEffective
                ? `${selectedEffective.exchange}:${selectedEffective.tradingsymbol}`
                : "Chart"}
            </strong>
            {selectedEffective ? <FreshnessBadge freshness={selectedEffective.freshness} /> : null}
            {selectedEffective?.exchange_timestamp ? (
              <span className="text-xs text-white/45">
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
                  className={`rounded-lg px-2.5 py-1 text-xs font-medium transition-all ${
                    timeframe === item.key ? "glass-pill-active" : "glass-btn text-white/55"
                  }`}
                >
                  {item.label}
                </button>
              ))}
              <button
                type="button"
                className="glass-btn px-2.5 py-1 text-xs text-white/75"
                onClick={() => setMode(mode === "candle" ? "line" : "candle")}
              >
                {mode === "candle" ? "Line" : "Candle"}
              </button>
            </div>
          </div>
          <div className="flex flex-wrap items-center gap-2 border-b border-white/[0.08] px-4 py-2 text-xs text-white/55">
            <span>Overlays:</span>
            {(["ema20", "ema50", "vwap", "bb", "sr"] as const).map((key) => (
              <button
                key={key}
                type="button"
                onClick={() => setToggles((prev) => ({ ...prev, [key]: !prev[key] }))}
                className={`rounded-full px-2.5 py-0.5 text-[11px] font-medium uppercase transition-all ${
                  toggles[key] ? "glass-pill-active" : "glass-btn text-white/50"
                }`}
              >
                {key}
              </button>
            ))}
            {activeSetup &&
            selectedEffective &&
            activeSetup.exchange === selectedEffective.exchange &&
            activeSetup.tradingsymbol === selectedEffective.tradingsymbol ? (
              <span className="ml-auto flex items-center gap-2 text-amber-300">
                <span>
                  Overlay: {activeSetup.setup_type} ({activeSetup.direction?.toUpperCase() ?? "—"})
                </span>
                <button
                  type="button"
                  onClick={() => setActiveSetup(null)}
                  className="glass-btn px-2 py-0.5 text-[11px]"
                >
                  Clear
                </button>
              </span>
            ) : null}
          </div>
          {chartError ? <p className="px-4 py-2 text-sm text-white/50">{chartError}</p> : null}
          {candles.some((bar) => bar.has_gap) ? (
            <p className="px-4 pt-2 text-xs text-amber-300">
              One or more resampled bars contain missing minutes (gaps not interpolated).
            </p>
          ) : null}
          {candles.every((bar) => bar.volume === null) && candles.length > 0 ? (
            <p className="px-4 pt-2 text-xs text-white/40">Volume unavailable on this series.</p>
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

      {activeTab === "intraday" || activeTab === "all" ? (
      <section className="grid gap-4 px-4 pb-6 lg:grid-cols-2">
        <div className="glass-panel p-4">
          <div className="flex items-center justify-between gap-2 border-b border-white/[0.08] pb-3">
            <strong className="text-xs font-semibold uppercase tracking-widest text-white/60">
              Technical Analysis ({analysis?.tradingsymbol ?? "—"} · {timeframe})
            </strong>
            <div className="flex items-center gap-2 text-xs text-white/50">
              <span>{analysis ? `${analysis.bar_count} bars` : "—"}</span>
              <FreshnessBadge freshness={analysis?.freshness ?? "UNAVAILABLE"} />
            </div>
          </div>
          {analysis ? (
            <div className="mt-3 space-y-3 text-xs">
              <div className="flex flex-wrap gap-2">
                <span className="glass-card rounded-full px-2.5 py-1">
                  Trend: <strong className="text-white">{analysis.structure.trend}</strong> (
                  {analysis.structure.structure_label})
                </span>
                <span className="glass-card rounded-full px-2.5 py-1">
                  Vol spike:{" "}
                  {analysis.structure.volume_spike.status === "ok"
                    ? analysis.structure.volume_spike.is_spike
                      ? `YES (${analysis.structure.volume_spike.ratio}x)`
                      : `No (${analysis.structure.volume_spike.ratio}x)`
                    : "insufficient data"}
                  {analysis.structure.volume_spike.volume_freshness
                    ? ` · vol ${analysis.structure.volume_spike.volume_freshness}`
                    : ""}
                </span>
                <span className="glass-card rounded-full px-2.5 py-1">
                  Volatility:{" "}
                  {analysis.structure.volatility.status === "ok"
                    ? analysis.structure.volatility.is_unusual
                      ? `Unusual (${analysis.structure.volatility.ratio}x ATR)`
                      : `Normal (${analysis.structure.volatility.ratio}x ATR)`
                    : "insufficient data"}
                </span>
              </div>
              {analysis.structure.signals.length > 0 ? (
                <div className="flex flex-wrap gap-2">
                  {analysis.structure.signals.map((sig, i) => (
                    <span
                      key={`${sig.kind}-${i}`}
                      className={`rounded-full border px-2.5 py-0.5 ${
                        sig.direction === "bullish"
                          ? "border-up/40 bg-up/10 text-up"
                          : "border-down/40 bg-down/10 text-down"
                      }`}
                    >
                      {sig.kind} ({sig.direction}
                      {sig.level ? ` @ ${sig.level}` : ""})
                    </span>
                  ))}
                </div>
              ) : null}
              <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-3">
                {Object.entries(analysis.indicators).map(([key, ind]) => (
                  <div key={key} className="glass-card p-2.5">
                    <div className="flex items-center justify-between gap-1 text-[11px] text-white/50">
                      <span>{ind.name}</span>
                      {ind.volume_freshness ? (
                        <span className="text-[10px] text-amber-300">vol {ind.volume_freshness}</span>
                      ) : null}
                    </div>
                    <div className="num mt-0.5 text-sm font-medium text-white/95">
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
            <p className="mt-3 text-xs text-white/50">
              {selected
                ? "Technical analysis unavailable (waiting for HTTP API response)."
                : "Select an instrument to compute indicators."}
            </p>
          )}
        </div>

        <div className="glass-panel p-4">
          <div className="flex items-center justify-between gap-2 border-b border-white/[0.08] pb-3">
            <strong className="text-xs font-semibold uppercase tracking-widest text-white/60">
              Market Breadth, Flows & Reports
            </strong>
            <div className="flex gap-1 text-xs">
              {(["pre_market", "closing", "next_day_prep"] as const).map((tab) => (
                <button
                  key={tab}
                  type="button"
                  onClick={() => setReportTab(tab)}
                  className={`rounded-lg px-2.5 py-1 transition-all ${
                    reportTab === tab ? "glass-pill-active" : "glass-btn text-white/55"
                  }`}
                >
                  {tab === "pre_market"
                    ? "Pre-market"
                    : tab === "closing"
                      ? "Closing"
                      : "Next-day"}
                </button>
              ))}
            </div>
          </div>
          {overview ? (
            <div className="mt-3 space-y-3 text-xs">
              <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
                <div className="glass-card p-3">
                  <div className="flex items-center justify-between">
                    <span className="text-white/55">
                      Breadth ({overview.breadth.universe_name ?? "Subscribed"})
                    </span>
                    <FreshnessBadge
                      freshness={overview.breadth.status === "OK" ? "LIVE" : "UNAVAILABLE"}
                    />
                  </div>
                  <div className="mt-1.5 text-white/85">
                    {overview.breadth.status === "OK"
                      ? `Adv ${overview.breadth.advances} / Dec ${overview.breadth.declines} (A/D ${overview.breadth.ad_ratio})`
                      : overview.breadth.reason}
                  </div>
                  {overview.breadth.refresh_age_seconds != null ? (
                    <div className="num mt-1 text-[10px] text-white/45">
                      Updated {overview.breadth.refresh_age_seconds}s ago
                    </div>
                  ) : null}
                </div>
                <div className="glass-card p-3">
                  <div className="flex items-center justify-between">
                    <span className="text-white/55">FII/DII & Global</span>
                    <FreshnessBadge freshness="UNAVAILABLE" />
                  </div>
                  <div className="mt-1.5 text-white/55">
                    FII/DII: {overview.external.fii_dii.status} · Global:{" "}
                    {overview.external.global_markets.status}
                  </div>
                </div>
              </div>
              {activeReport ? (
                <div className="glass-card p-3">
                  <div className="flex items-center justify-between">
                    <strong className="text-white/95">
                      {activeReport.title}
                      {activeReport.persisted ? " · Saved" : ""}
                    </strong>
                    <span className="text-white/50">{activeReport.session_state}</span>
                  </div>
                  <p className="mt-1.5 text-white/60">
                    Breadth: {activeReport.breadth_summary} · Top sector:{" "}
                    {activeReport.sector_leaders.top
                      ? `${activeReport.sector_leaders.top.label} (${activeReport.sector_leaders.top.change_pct ?? "—"}%)`
                      : "—"}
                  </p>
                  {activeReport.checklist?.length ? (
                    <ul className="mt-1.5 list-inside list-disc text-[11px] text-white/55">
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

      {activeTab === "news" || activeTab === "all" ? (
      <section className="grid gap-4 px-4 pb-6 lg:grid-cols-2">
        <div className="glass-panel p-4">
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-white/[0.08] pb-3">
            <div className="flex items-center gap-2">
              <strong className="text-xs font-semibold uppercase tracking-widest text-white/60">
                News Intelligence & Official Feeds
              </strong>
              <span
                className={`rounded-full border px-2 py-0.5 text-[10px] ${
                  news?.llm_status === "ACTIVE"
                    ? "border-up/40 bg-up/10 text-up"
                    : "border-amber-300/40 bg-amber-400/10 text-amber-300"
                }`}
              >
                {news?.llm_status ?? "LLM not configured"}
              </span>
            </div>
            <button
              type="button"
              disabled={newsLoading}
              onClick={() => void refreshNewsFeeds()}
              className="glass-btn px-3 py-1 text-xs font-medium"
            >
              {newsLoading ? "Refreshing..." : "Refresh feeds"}
            </button>
          </div>
          {news?.feed_errors.length ? (
            <p className="mt-2 text-xs text-amber-300">
              {news.feed_errors.length} feed(s) failed to respond (no items fabricated).
            </p>
          ) : null}
          <ul className="mt-3 max-h-72 space-y-2 overflow-y-auto pr-1 text-xs">
            {(news?.active_items ?? news?.items ?? []).map((item) => (
              <li key={item.url} className="glass-card p-3">
                <div className="flex flex-wrap items-center gap-1.5">
                  <span
                    className={`rounded-full border px-1.5 py-0.5 text-[10px] ${
                      item.classification === "FACT"
                        ? "border-up/40 bg-up/10 text-up"
                        : "border-amber-300/40 bg-amber-400/10 text-amber-300"
                    }`}
                  >
                    {item.classification}
                  </span>
                  <span
                    className={`rounded-full border px-1.5 py-0.5 text-[10px] ${
                      item.explanation_source === "AI"
                        ? "border-sky-400/40 bg-sky-400/10 text-sky-300"
                        : "border-white/10 bg-white/5 text-white/55"
                    }`}
                  >
                    {item.explanation_source ?? "RULE_BASED"}
                  </span>
                  {item.sentiment ? (
                    <span
                      className={`rounded-full border px-1.5 py-0.5 text-[10px] ${
                        item.sentiment === "positive"
                          ? "border-up/40 bg-up/10 text-up"
                          : item.sentiment === "negative"
                            ? "border-down/40 bg-down/10 text-down"
                            : "border-white/10 bg-white/5 text-white/55"
                      }`}
                    >
                      {item.sentiment} ({item.potential_impact ?? "low"})
                    </span>
                  ) : null}
                  {item.category ? (
                    <span className="text-[10px] text-white/45">{item.category}</span>
                  ) : null}
                  <span className="text-white/45">· {item.source}</span>
                  <span className="text-white/45">· {item.age_hours}h ago</span>
                </div>
                <a
                  href={item.url}
                  target="_blank"
                  rel="noreferrer"
                  className="mt-1.5 block font-medium text-white/90 underline-offset-2 hover:text-white hover:underline"
                >
                  {item.title}
                </a>
                {item.affected_assets?.length ? (
                  <div className="mt-1 text-[11px] text-white/50">
                    Assets: {item.affected_assets.join(", ")} ·{" "}
                    {new Date(item.published_at).toLocaleString("en-IN", {
                      timeZone: "Asia/Kolkata",
                    })}{" "}
                    IST
                  </div>
                ) : null}
                {item.short_term_impact || item.long_term_impact ? (
                  <div className="mt-1 space-y-0.5 text-[11px] text-white/55">
                    {item.short_term_impact ? <div>Short-term: {item.short_term_impact}</div> : null}
                    {item.long_term_impact ? <div>Long-term: {item.long_term_impact}</div> : null}
                    {item.explanation ? <div>Note: {item.explanation}</div> : null}
                  </div>
                ) : null}
              </li>
            ))}
            {(news?.active_items ?? news?.items ?? []).length === 0 ? (
              <li className="text-white/45">
                No active eligible tier-1/2 FACT items yet. Click <strong>Refresh feeds</strong> to pull RSS.
              </li>
            ) : null}
          </ul>
          {news?.excluded_items?.length ? (
            <div className="mt-3 border-t border-white/[0.08] pt-3">
              <div className="text-[11px] uppercase tracking-wider text-amber-300">
                Excluded from News Tilt ({news.excluded_items.length} RUMOUR / Stale)
              </div>
              <ul className="mt-1.5 max-h-32 space-y-1.5 overflow-y-auto text-[11px] text-white/55">
                {news.excluded_items.map((item) => (
                  <li key={`excl-${item.url}`} className="glass-card px-2.5 py-1.5">
                    <span className="text-amber-300">[{item.excluded_reason ?? "EXCLUDED"}]</span>{" "}
                    {item.source} ({item.age_hours}h ago) —{" "}
                    <a href={item.url} target="_blank" rel="noreferrer" className="underline">
                      {item.title}
                    </a>
                  </li>
                ))}
              </ul>
            </div>
          ) : null}
        </div>

        <div className="glass-panel p-4">
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-white/[0.08] pb-3">
            <div className="flex items-center gap-2">
              <strong className="text-xs font-semibold uppercase tracking-widest text-white/60">
                AI Grounded Market Summary
              </strong>
              <span className="rounded-full border border-amber-300/35 bg-amber-400/10 px-2 py-0.5 text-[10px] text-amber-300">
                {aiResult?.output?.edge_status ?? "NO_PROVEN_EDGE"} · CONTEXT ONLY
              </span>
            </div>
            <div className="flex gap-2">
              {aiResult?.facts ? (
                <button
                  type="button"
                  onClick={() => setShowFacts((prev) => !prev)}
                  className="glass-btn px-2.5 py-1 text-xs"
                >
                  {showFacts ? "Hide facts" : "Facts JSON"}
                </button>
              ) : null}
              <button
                type="button"
                disabled={aiLoading}
                onClick={() => void runAiSummary()}
                className="btn-primary px-3 py-1 text-xs"
              >
                {aiLoading ? "Analyzing..." : "Explain facts"}
              </button>
            </div>
          </div>
          {aiResult ? (
            <div className="mt-3 space-y-2.5 text-xs">
              <div className="flex items-center gap-2">
                <FreshnessBadge
                  freshness={aiResult.status === "OK" ? "LIVE" : "UNAVAILABLE"}
                />
                <span className="text-white/55">
                  {aiResult.provider
                    ? `${aiResult.provider}:${aiResult.model}`
                    : aiResult.llm_status ?? "LLM not configured"}
                </span>
              </div>
              {aiResult.reason ? <p className="text-amber-300">{aiResult.reason}</p> : null}
              {aiResult.output ? (
                <div className="glass-card space-y-2 p-3 text-white/90">
                  <p>{aiResult.output.summary}</p>
                  <ul className="space-y-1">
                    {aiResult.output.reasons.map((r, i) => (
                      <li key={`${r.fact_id}-${i}`}>
                        <span className="rounded border border-white/10 bg-white/5 px-1.5 py-0.5 text-[10px] text-white/60">
                          {r.fact_id}
                        </span>{" "}
                        {r.text}
                      </li>
                    ))}
                  </ul>
                  {aiResult.output.missing_or_stale_notice ? (
                    <p className="text-amber-300">{aiResult.output.missing_or_stale_notice}</p>
                  ) : null}
                </div>
              ) : null}
              {showFacts ? (
                <pre className="glass-card max-h-48 overflow-auto p-3 text-[11px] text-white/60">
                  {JSON.stringify(aiResult.facts, null, 2)}
                </pre>
              ) : null}
            </div>
          ) : (
            <p className="mt-3 text-xs text-white/45">
              Click <strong>Explain facts</strong> to build a precomputed Facts JSON and run numeric-guarded LLM
              explanation (requires an LLM configured in backend .env).
            </p>
          )}
        </div>
      </section>
      ) : null}

      {activeTab === "swing" || activeTab === "all" ? (
        <>
          {activeTab === "swing" ? (
            <div className="glass-panel mx-4 mb-4 flex flex-wrap items-center justify-between gap-3 px-4 py-3 text-xs">
              <div className="flex flex-wrap items-center gap-3">
                <span className="rounded-full bg-[#00b386]/15 px-2.5 py-0.5 text-[11px] font-semibold text-up">
                  SHORT / LONG TERM
                </span>
                <strong className="text-sm font-semibold">
                  {selectedEffective
                    ? `${selectedEffective.exchange}:${selectedEffective.tradingsymbol}`
                    : "NIFTY 50"}
                </strong>
                {selectedEffective ? (
                  <span className="num font-semibold">
                    {selectedEffective.last_price ?? "—"}{" "}
                    <span
                      className={
                        Number(selectedEffective.change ?? 0) >= 0 ? "text-up" : "text-down"
                      }
                    >
                      ({selectedEffective.change_pct ?? "0"}%)
                    </span>
                  </span>
                ) : null}
              </div>
              <div className="flex flex-wrap items-center gap-1.5">
                <span className="t-muted mr-1">Horizon chart:</span>
                {(
                  [
                    { key: "1d", label: "Daily (D)" },
                    { key: "1w", label: "Weekly (W)" },
                    { key: "1mo", label: "Monthly (M)" },
                  ] as const
                ).map((item) => (
                  <button
                    key={item.key}
                    type="button"
                    onClick={() => {
                      setTimeframe(item.key);
                      setActiveTab("intraday");
                    }}
                    className="glass-btn px-2.5 py-1 text-[11px] font-medium"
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
