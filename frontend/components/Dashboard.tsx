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
import AlertsDrawer from "./AlertsDrawer";
import {
  type AiSummaryResponse,
  type AlertsPayload,
  type AnalysisPayload,
  API_URL,
  type Candle,
  fetchJson,
  type Freshness,
  type Health,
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
  const [health, setHealth] = useState<Health | null>(null);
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
    const [quotesRes, providerRes, lifeRes, listsRes, overviewRes, newsRes, alertsRes] =
      await Promise.allSettled([
        fetchJson<QuotePayload>(`${API_URL}/api/quotes`),
        fetchJson<ProviderStatus>(`${API_URL}/api/provider/status`),
        fetchJson<Health>(`${API_URL}/health`),
        fetchJson<WatchlistSummary[]>(`${API_URL}/api/watchlists`),
        fetchJson<MarketOverview>(`${API_URL}/api/market/overview`),
        fetchJson<NewsPayload>(`${API_URL}/api/news`),
        fetchJson<AlertsPayload>(`${API_URL}/api/alerts`),
      ]);

    const anyOk = [quotesRes, providerRes, lifeRes, listsRes, overviewRes, newsRes, alertsRes].some(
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
    if (lifeRes.status === "fulfilled") setHealth(lifeRes.value);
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

  return (
    <main className="min-h-screen bg-ink">
      {simulated ? <div className="watermark">SIMULATED</div> : null}
      <header className="sticky top-0 z-30 flex flex-wrap items-center gap-x-4 gap-y-2 border-b border-line bg-ink px-4 py-2 text-sm">
        <strong className="tracking-wide">TERMINAL</strong>
        <span
          className={
            session?.state === "OPEN" || session?.state === "SPECIAL_SESSION"
              ? "text-up"
              : session?.state === "UNKNOWN"
                ? "text-down"
                : "text-amber-300"
          }
        >
          {session?.label ?? "Session unavailable"}
        </span>
        <span className="num text-muted">{clock} IST</span>
        {status?.session_state ? (
          <span
            className={`border px-1.5 py-0.5 text-[10px] ${
              status.session_state === "ACTIVE"
                ? "border-up text-up"
                : status.session_state === "NOT_CONFIGURED"
                  ? "border-amber-300 text-amber-300"
                  : status.session_state === "ERROR"
                    ? "border-down text-down"
                    : "border-line text-muted"
            }`}
          >
            {status.session_state}
          </span>
        ) : null}
        <span className="text-muted">{status?.message ?? "Checking data session"}</span>
        {status?.budget && status.budget.daily_limit > 0 ? (
          <span className="num border border-line px-1.5 py-0.5 text-[10px] text-muted">
            Budget {status.budget.daily_used}/{status.budget.daily_limit} ({status.budget.pct_used}
            %)
          </span>
        ) : null}
        {status?.subscription_caps && status.subscription_caps.dropped_count > 0 ? (
          <span className="border border-amber-300 px-1.5 py-0.5 text-[10px] text-amber-300">
            Capped: {status.subscription_caps.dropped_count} dropped
          </span>
        ) : null}
        {status?.last_error ? (
          <span className="text-xs text-down">({status.last_error})</span>
        ) : null}
        {status?.login_path && !status.connected ? (
          <a className="underline" href={`${API_URL}${status.login_path}`}>
            Log in to Kite
          </a>
        ) : null}
        <span className={socketState === "connected" ? "text-muted" : "text-amber-300"}>
          feed {socketState}
        </span>
        {httpError ? (
          <span className="text-down">{httpError}</span>
        ) : !apiReachable ? (
          <span className="text-down">API unreachable</span>
        ) : null}
        {health && health.database !== "up" ? (
          <span className="text-amber-300">database {health.database}</span>
        ) : null}
        <button
          type="button"
          onClick={() => setAlertsOpen(true)}
          className={`border px-2 py-0.5 text-xs ${
            (alerts?.unread_count ?? 0) > 0
              ? "border-amber-300 text-amber-300"
              : "border-line text-muted hover:text-white"
          }`}
        >
          Alerts ({alerts?.unread_count ?? 0})
        </button>
        <span className="ml-auto text-muted">
          Analysis tool, not investment advice. No guarantee of profit.
        </span>
      </header>

      {status?.provider === "simulated" || selectedEffective?.freshness === "SIMULATED" ? (
        <div className="border-b border-amber-400 bg-amber-950/30 px-4 py-2 text-xs font-medium text-amber-300">
          SIMULATED / FIXTURE DATA — NOT LIVE MARKET. Do not treat simulated prices or paper runs as
          live execution.
        </div>
      ) : null}

      {status?.session_state === "NOT_CONFIGURED" ? (
        <div className="border-b border-amber-300 bg-panel px-4 py-2 text-xs text-amber-300">
          Provider NOT_CONFIGURED: no market data API keys are set in .env. Live prices and
          streaming are disabled.
        </div>
      ) : null}

      {session?.state === "UNKNOWN" ? (
        <div className="border-b border-down bg-panel px-4 py-2 text-xs text-down">
          Holiday calendar status is UNKNOWN ({session.label}). The terminal will not assume the
          market is open.
        </div>
      ) : null}

      <section className="grid gap-3 p-4 md:grid-cols-3">
        {visibleIndices.map((row) => (
          <QuoteCard
            key={`${row.exchange}:${row.tradingsymbol}`}
            row={row}
            onSelect={setSelected}
          />
        ))}
      </section>

      <section className="flex gap-2 overflow-x-auto px-4 pb-3">
        {visibleSectors.map((row) => (
          <button
            key={`${row.exchange}:${row.label}`}
            type="button"
            onClick={() => setSelected(row)}
            className="min-w-44 border border-line bg-panel px-3 py-2 text-left"
          >
            <div className="flex items-center justify-between gap-2">
              <span className="text-xs text-muted">{row.label}</span>
              <FreshnessBadge freshness={row.freshness} />
            </div>
            <Price row={row} />
            <div className="mt-1 text-[10px] text-muted">
              {row.value_label === "live" ? "live" : "last known"}
              {row.exchange_timestamp ? ` · ${stamp(row.exchange_timestamp)} IST` : ""}
            </div>
          </button>
        ))}
      </section>

      <section className="grid gap-3 px-4 pb-4 lg:grid-cols-[340px_1fr]">
        <div className="border border-line bg-panel" tabIndex={0} onKeyDown={onWatchKey}>
          <div className="flex items-center justify-between gap-2 border-b border-line px-3 py-2">
            <span className="text-xs uppercase tracking-wide text-muted">Watchlist</span>
            <div className="flex items-center gap-2">
              {watchlists.length > 0 ? (
                <select
                  aria-label="Active watchlist"
                  value={activeWatchlistId ?? watchlists[0]?.id}
                  onChange={(event) => setActiveWatchlistId(Number(event.target.value))}
                  className="bg-ink px-2 py-0.5 text-xs"
                >
                  {watchlists.map((item) => (
                    <option key={item.id} value={item.id}>
                      {item.name}
                    </option>
                  ))}
                </select>
              ) : null}
              {watchlists.length > 1 ? (
                <button
                  type="button"
                  onClick={() => void deleteCurrentWatchlist()}
                  className="text-xs text-muted hover:text-down"
                >
                  Delete list
                </button>
              ) : null}
            </div>
          </div>

          <form onSubmit={createWatchlist} className="flex gap-2 border-b border-line px-2 py-1.5">
            <input
              value={newWatchlistName}
              onChange={(event) => setNewWatchlistName(event.target.value)}
              placeholder="New watchlist name"
              className="w-full bg-ink px-2 py-1 text-xs"
            />
            <button type="submit" className="border border-line px-2 text-xs text-muted">
              New
            </button>
          </form>

          <form onSubmit={addSymbol} className="relative flex gap-2 border-b border-line p-2">
            <select
              value={exchange}
              onChange={(event) => setExchange(event.target.value)}
              className="bg-ink px-2 py-1 text-sm"
            >
              <option>NSE</option>
              <option>BSE</option>
            </select>
            <input
              value={symbol}
              onChange={(event) => setSymbol(event.target.value)}
              placeholder="Symbol (search or enter)"
              className="w-full bg-ink px-2 py-1 text-sm uppercase"
            />
            <button type="submit" className="border border-line px-2 text-sm">
              Add
            </button>
            {suggestions.length > 0 ? (
              <ul className="absolute left-2 right-2 top-11 z-20 max-h-48 overflow-y-auto border border-line bg-ink text-xs shadow-lg">
                {suggestions.map((item) => (
                  <li key={item.id}>
                    <button
                      type="button"
                      onClick={() => void submitSymbol(item.exchange, item.tradingsymbol)}
                      className="flex w-full items-center justify-between px-2 py-1.5 text-left hover:bg-panel"
                    >
                      <span>
                        {item.exchange}:{item.tradingsymbol}
                      </span>
                      <span className="truncate pl-2 text-muted">{item.name ?? ""}</span>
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
                className="flex items-center gap-2 border-b border-line px-3 py-2"
              >
                <button type="button" className="flex-1 text-left" onClick={() => setSelected(row)}>
                  <div className="flex items-center justify-between gap-2 text-sm">
                    <span>
                      {row.exchange}:{row.tradingsymbol}
                    </span>
                    <FreshnessBadge freshness={row.freshness} />
                  </div>
                  <Price row={row} />
                  <div className="text-[10px] text-muted">
                    {row.value_label === "live" ? "live" : "last known"}
                    {row.exchange_timestamp ? ` · ${stamp(row.exchange_timestamp)} IST` : ""}
                  </div>
                </button>
                <button
                  type="button"
                  className="text-xs text-muted hover:text-down"
                  onClick={() => void removeSymbol(row)}
                >
                  Remove
                </button>
              </li>
            ))}
            {visibleWatchlist.length === 0 ? (
              <li className="px-3 py-4 text-sm text-muted">No symbols yet.</li>
            ) : null}
          </ul>
        </div>

        <div className="border border-line bg-panel">
          <div className="flex flex-wrap items-center gap-2 border-b border-line px-3 py-2">
            <strong>
              {selectedEffective
                ? `${selectedEffective.exchange}:${selectedEffective.tradingsymbol}`
                : "Chart"}
            </strong>
            {selectedEffective ? <FreshnessBadge freshness={selectedEffective.freshness} /> : null}
            {selectedEffective?.exchange_timestamp ? (
              <span className="text-xs text-muted">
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
                  className={`px-2 py-1 text-xs ${
                    timeframe === item.key ? "bg-ink text-white" : "text-muted"
                  }`}
                >
                  {item.label}
                </button>
              ))}
              <button
                type="button"
                className="px-2 py-1 text-xs text-muted"
                onClick={() => setMode(mode === "candle" ? "line" : "candle")}
              >
                {mode === "candle" ? "Line" : "Candle"}
              </button>
            </div>
          </div>
          <div className="flex flex-wrap items-center gap-2 border-b border-line px-3 py-1 text-xs text-muted">
            <span>Overlays:</span>
            {(["ema20", "ema50", "vwap", "bb", "sr"] as const).map((key) => (
              <button
                key={key}
                type="button"
                onClick={() => setToggles((prev) => ({ ...prev, [key]: !prev[key] }))}
                className={`border px-1.5 py-0.5 uppercase ${
                  toggles[key] ? "border-white text-white" : "border-line text-muted"
                }`}
              >
                {key}
              </button>
            ))}
            {activeSetup &&
            selectedEffective &&
            activeSetup.exchange === selectedEffective.exchange &&
            activeSetup.tradingsymbol === selectedEffective.tradingsymbol ? (
              <span className="ml-auto flex items-center gap-1.5 text-amber-300">
                <span>
                  Overlay: {activeSetup.setup_type} ({activeSetup.direction?.toUpperCase() ?? "—"})
                </span>
                <button
                  type="button"
                  onClick={() => setActiveSetup(null)}
                  className="border border-line px-1.5 py-0.5 text-muted hover:text-white"
                >
                  Clear
                </button>
              </span>
            ) : null}
          </div>
          {chartError ? <p className="px-3 py-2 text-sm text-muted">{chartError}</p> : null}
          {candles.some((bar) => bar.has_gap) ? (
            <p className="px-3 pt-2 text-xs text-amber-300">
              One or more resampled bars contain missing minutes (gaps not interpolated).
            </p>
          ) : null}
          {candles.every((bar) => bar.volume === null) && candles.length > 0 ? (
            <p className="px-3 pt-2 text-xs text-muted">Volume unavailable on this series.</p>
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
          />
        </div>
      </section>

      <section className="grid gap-3 px-4 pb-6 lg:grid-cols-2">
        <div className="border border-line bg-panel p-3">
          <div className="flex items-center justify-between gap-2 border-b border-line pb-2">
            <strong className="text-xs uppercase tracking-wide text-muted">
              Technical Analysis ({analysis?.tradingsymbol ?? "—"} · {timeframe})
            </strong>
            <div className="flex items-center gap-2 text-xs text-muted">
              <span>{analysis ? `${analysis.bar_count} bars` : "—"}</span>
              <FreshnessBadge freshness={analysis?.freshness ?? "UNAVAILABLE"} />
            </div>
          </div>
          {analysis ? (
            <div className="mt-3 space-y-3 text-xs">
              <div className="flex flex-wrap gap-2">
                <span className="border border-line px-2 py-0.5">
                  Trend: <strong>{analysis.structure.trend}</strong> (
                  {analysis.structure.structure_label})
                </span>
                <span className="border border-line px-2 py-0.5">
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
                <span className="border border-line px-2 py-0.5">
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
                      className={`border px-2 py-0.5 ${
                        sig.direction === "bullish"
                          ? "border-up text-up"
                          : "border-down text-down"
                      }`}
                    >
                      {sig.kind} ({sig.direction}
                      {sig.level ? ` @ ${sig.level}` : ""})
                    </span>
                  ))}
                </div>
              ) : null}
              <div className="grid grid-cols-2 gap-2 sm:grid-cols-3">
                {Object.entries(analysis.indicators).map(([key, ind]) => (
                  <div key={key} className="border border-line bg-ink p-2">
                    <div className="flex items-center justify-between gap-1 text-[11px] text-muted">
                      <span>{ind.name}</span>
                      {ind.volume_freshness ? (
                        <span className="text-[10px] text-amber-300">vol {ind.volume_freshness}</span>
                      ) : null}
                    </div>
                    <div className="num text-sm">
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
            <p className="mt-3 text-xs text-muted">
              {selected
                ? "Technical analysis unavailable (waiting for HTTP API response)."
                : "Select an instrument to compute indicators."}
            </p>
          )}
        </div>

        <div className="border border-line bg-panel p-3">
          <div className="flex items-center justify-between gap-2 border-b border-line pb-2">
            <strong className="text-xs uppercase tracking-wide text-muted">
              Market Breadth, Flows & Reports
            </strong>
            <div className="flex gap-1 text-xs">
              {(["pre_market", "closing", "next_day_prep"] as const).map((tab) => (
                <button
                  key={tab}
                  type="button"
                  onClick={() => setReportTab(tab)}
                  className={`px-2 py-0.5 ${reportTab === tab ? "bg-ink text-white" : "text-muted"}`}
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
              <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                <div className="border border-line bg-ink p-2">
                  <div className="flex items-center justify-between">
                    <span className="text-muted">
                      Breadth ({overview.breadth.universe_name ?? "Subscribed"})
                    </span>
                    <FreshnessBadge
                      freshness={overview.breadth.status === "OK" ? "LIVE" : "UNAVAILABLE"}
                    />
                  </div>
                  <div className="mt-1">
                    {overview.breadth.status === "OK"
                      ? `Adv ${overview.breadth.advances} / Dec ${overview.breadth.declines} (A/D ${overview.breadth.ad_ratio})`
                      : overview.breadth.reason}
                  </div>
                  {overview.breadth.refresh_age_seconds != null ? (
                    <div className="num mt-1 text-[10px] text-muted">
                      Updated {overview.breadth.refresh_age_seconds}s ago
                    </div>
                  ) : null}
                </div>
                <div className="border border-line bg-ink p-2">
                  <div className="flex items-center justify-between">
                    <span className="text-muted">FII/DII & Global</span>
                    <FreshnessBadge freshness="UNAVAILABLE" />
                  </div>
                  <div className="mt-1 text-muted">
                    FII/DII: {overview.external.fii_dii.status} · Global:{" "}
                    {overview.external.global_markets.status}
                  </div>
                </div>
              </div>
              {activeReport ? (
                <div className="border border-line bg-ink p-2">
                  <div className="flex items-center justify-between">
                    <strong>
                      {activeReport.title}
                      {activeReport.persisted ? " · Saved" : ""}
                    </strong>
                    <span className="text-muted">{activeReport.session_state}</span>
                  </div>
                  <p className="mt-1 text-muted">
                    Breadth: {activeReport.breadth_summary} · Top sector:{" "}
                    {activeReport.sector_leaders.top
                      ? `${activeReport.sector_leaders.top.label} (${activeReport.sector_leaders.top.change_pct ?? "—"}%)`
                      : "—"}
                  </p>
                  {activeReport.checklist?.length ? (
                    <ul className="mt-1 list-inside list-disc text-[11px] text-muted">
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

        <div className="border border-line bg-panel p-3">
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line pb-2">
            <div className="flex items-center gap-2">
              <strong className="text-xs uppercase tracking-wide text-muted">
                News Intelligence & Official Feeds
              </strong>
              <span
                className={`border px-1.5 py-0.5 text-[10px] ${
                  news?.llm_status === "ACTIVE"
                    ? "border-up text-up"
                    : "border-amber-300 text-amber-300"
                }`}
              >
                {news?.llm_status ?? "LLM not configured"}
              </span>
            </div>
            <button
              type="button"
              disabled={newsLoading}
              onClick={() => void refreshNewsFeeds()}
              className="border border-line px-2 py-0.5 text-xs hover:border-white"
            >
              {newsLoading ? "Refreshing..." : "Refresh feeds"}
            </button>
          </div>
          {news?.feed_errors.length ? (
            <p className="mt-2 text-xs text-amber-300">
              {news.feed_errors.length} feed(s) failed to respond (no items fabricated).
            </p>
          ) : null}
          <ul className="mt-2 max-h-72 space-y-2 overflow-y-auto text-xs">
            {(news?.active_items ?? news?.items ?? []).map((item) => (
              <li key={item.url} className="border border-line bg-ink p-2">
                <div className="flex flex-wrap items-center gap-1.5">
                  <span
                    className={`border px-1 py-0.5 text-[10px] ${
                      item.classification === "FACT"
                        ? "border-up text-up"
                        : "border-amber-300 text-amber-300"
                    }`}
                  >
                    {item.classification}
                  </span>
                  <span
                    className={`border px-1 py-0.5 text-[10px] ${
                      item.explanation_source === "AI"
                        ? "border-sky-400 text-sky-300"
                        : "border-line text-muted"
                    }`}
                  >
                    {item.explanation_source ?? "RULE_BASED"}
                  </span>
                  {item.sentiment ? (
                    <span
                      className={`border px-1 py-0.5 text-[10px] ${
                        item.sentiment === "positive"
                          ? "border-up text-up"
                          : item.sentiment === "negative"
                            ? "border-down text-down"
                            : "border-line text-muted"
                      }`}
                    >
                      {item.sentiment} ({item.potential_impact ?? "low"})
                    </span>
                  ) : null}
                  {item.category ? (
                    <span className="text-[10px] text-muted">{item.category}</span>
                  ) : null}
                  <span className="text-muted">· {item.source}</span>
                  <span className="text-muted">· {item.age_hours}h ago</span>
                </div>
                <a
                  href={item.url}
                  target="_blank"
                  rel="noreferrer"
                  className="mt-1 block font-medium underline-offset-2 hover:underline"
                >
                  {item.title}
                </a>
                {item.affected_assets?.length ? (
                  <div className="mt-1 text-[11px] text-muted">
                    Assets: {item.affected_assets.join(", ")} ·{" "}
                    {new Date(item.published_at).toLocaleString("en-IN", {
                      timeZone: "Asia/Kolkata",
                    })}{" "}
                    IST
                  </div>
                ) : null}
                {item.short_term_impact || item.long_term_impact ? (
                  <div className="mt-1 space-y-0.5 text-[11px] text-muted">
                    {item.short_term_impact ? <div>Short-term: {item.short_term_impact}</div> : null}
                    {item.long_term_impact ? <div>Long-term: {item.long_term_impact}</div> : null}
                    {item.explanation ? <div>Note: {item.explanation}</div> : null}
                  </div>
                ) : null}
              </li>
            ))}
            {(news?.active_items ?? news?.items ?? []).length === 0 ? (
              <li className="text-muted">
                No active eligible tier-1/2 FACT items yet. Click Refresh feeds to pull RSS.
              </li>
            ) : null}
          </ul>
          {news?.excluded_items?.length ? (
            <div className="mt-3 border-t border-line pt-2">
              <div className="text-[11px] uppercase tracking-wide text-amber-300">
                Excluded from News Tilt ({news.excluded_items.length} RUMOUR / Stale)
              </div>
              <ul className="mt-1 max-h-32 space-y-1 overflow-y-auto text-[11px] text-muted">
                {news.excluded_items.map((item) => (
                  <li key={`excl-${item.url}`} className="border border-line bg-ink px-2 py-1">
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

        <div className="border border-line bg-panel p-3">
          <div className="flex items-center justify-between gap-2 border-b border-line pb-2">
            <div className="flex items-center gap-2">
              <strong className="text-xs uppercase tracking-wide text-muted">
                AI Grounded Market Summary
              </strong>
              <span className="border border-amber-300 px-1.5 py-0.5 text-[10px] text-amber-300">
                {aiResult?.output?.edge_status ?? "NO_PROVEN_EDGE"} · CONTEXT ONLY
              </span>
            </div>
            <div className="flex gap-2">
              {aiResult?.facts ? (
                <button
                  type="button"
                  onClick={() => setShowFacts((prev) => !prev)}
                  className="border border-line px-2 py-0.5 text-xs text-muted"
                >
                  {showFacts ? "Hide facts" : "Facts JSON"}
                </button>
              ) : null}
              <button
                type="button"
                disabled={aiLoading}
                onClick={() => void runAiSummary()}
                className="border border-line px-2 py-0.5 text-xs hover:border-white"
              >
                {aiLoading ? "Analyzing..." : "Explain facts"}
              </button>
            </div>
          </div>
          {aiResult ? (
            <div className="mt-3 space-y-2 text-xs">
              <div className="flex items-center gap-2">
                <FreshnessBadge
                  freshness={aiResult.status === "OK" ? "LIVE" : "UNAVAILABLE"}
                />
                <span className="text-muted">
                  {aiResult.provider
                    ? `${aiResult.provider}:${aiResult.model}`
                    : aiResult.llm_status ?? "LLM not configured"}
                </span>
              </div>
              {aiResult.reason ? <p className="text-amber-300">{aiResult.reason}</p> : null}
              {aiResult.output ? (
                <div className="space-y-2 border border-line bg-ink p-2">
                  <p>{aiResult.output.summary}</p>
                  <ul className="space-y-1">
                    {aiResult.output.reasons.map((r, i) => (
                      <li key={`${r.fact_id}-${i}`}>
                        <span className="border border-line px-1 text-[10px] text-muted">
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
                <pre className="max-h-48 overflow-auto border border-line bg-ink p-2 text-[11px] text-muted">
                  {JSON.stringify(aiResult.facts, null, 2)}
                </pre>
              ) : null}
            </div>
          ) : (
            <p className="mt-3 text-xs text-muted">
              Click Explain facts to build a precomputed Facts JSON and run numeric-guarded LLM
              explanation (requires an LLM configured in backend .env).
            </p>
          )}
        </div>
      </section>

      <Phase45Panels
        selected={selectedEffective}
        timeframe={timeframe}
        onSelectSetup={setActiveSetup}
      />

      <MarketOutlookPanel />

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

function QuoteCard({ row, onSelect }: { row: Quote; onSelect: (row: Quote) => void }) {
  return (
    <button
      type="button"
      onClick={() => onSelect(row)}
      className="border border-line bg-panel p-3 text-left"
    >
      <div className="flex items-center justify-between gap-2">
        <span>{row.label ?? row.tradingsymbol}</span>
        <FreshnessBadge freshness={row.freshness} />
      </div>
      <Price row={row} />
      <dl className="mt-3 grid grid-cols-4 gap-2 text-xs text-muted">
        <Stat label="Open" value={row.open} />
        <Stat label="High" value={row.high} />
        <Stat label="Low" value={row.low} />
        <Stat label="Prev" value={row.prev_close} />
      </dl>
      <p className="mt-2 text-xs text-muted">
        Vol {row.volume ?? "—"} · {row.value_label === "live" ? "live" : "last known"}
        {row.exchange_timestamp ? ` · ${stamp(row.exchange_timestamp)} IST` : ""}
        {row.source ? ` · ${row.source}` : ""}
      </p>
      {row.reason ? <p className="mt-1 text-xs text-amber-300">{row.reason}</p> : null}
    </button>
  );
}

function Price({ row }: { row: Quote }) {
  const numericChange = row.change !== null ? Number(row.change) : null;
  const color =
    numericChange === null || numericChange === 0
      ? "text-muted"
      : numericChange > 0
        ? "text-up"
        : "text-down";
  return (
    <div className="mt-1">
      <div className="num text-xl">{row.last_price ?? "—"}</div>
      <div className={`num text-sm ${color}`}>
        {row.change ?? "—"} {row.change_pct ? `(${row.change_pct}%)` : ""}
      </div>
    </div>
  );
}

function Stat({ label, value }: { label: string; value: string | null }) {
  return (
    <div>
      <dt>{label}</dt>
      <dd className="num text-white">{value ?? "—"}</dd>
    </div>
  );
}

function FreshnessBadge({ freshness }: { freshness: Quote["freshness"] }) {
  const tone =
    freshness === "LIVE"
      ? "text-up border-up"
      : freshness === "SIMULATED"
        ? "text-amber-300 border-amber-300"
        : freshness === "STALE" || freshness === "DELAYED"
          ? "text-amber-300 border-amber-300"
          : "text-muted border-line";
  return (
    <span className={`border px-1.5 py-0.5 text-[10px] tracking-wide ${tone}`}>{freshness}</span>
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
