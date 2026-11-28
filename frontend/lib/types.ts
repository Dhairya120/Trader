export type Freshness = "LIVE" | "DELAYED" | "STALE" | "UNAVAILABLE" | "SIMULATED";

export type Quote = {
  exchange: string;
  tradingsymbol: string;
  label?: string;
  role?: string;
  instrument_id?: number;
  watchlist_id?: number;
  last_price: string | null;
  change: string | null;
  change_pct: string | null;
  open: string | null;
  high: string | null;
  low: string | null;
  prev_close: string | null;
  volume: string | null;
  source: string | null;
  exchange_timestamp: string | null;
  received_at: string | null;
  freshness: Freshness;
  value_label: string;
  session_state: string;
  reason: string | null;
};

export type QuotePayload = {
  session: {
    state: string;
    label: string;
    allows_live: boolean;
    detail?: string | null;
    calendar?: string;
  };
  indices: Quote[];
  sectors: Quote[];
  watchlist: Quote[];
};

export type ProviderStatus = {
  provider: string;
  connected: boolean;
  message: string;
  expires_at: string | null;
  last_error?: string | null;
  login_path: string | null;
};

export type Health = {
  status: string;
  database: string;
  redis: string;
  provider: string;
};

export type Candle = {
  time: number;
  open: string | null;
  high: string | null;
  low: string | null;
  close: string | null;
  volume: string | null;
  source: string;
  is_gap: boolean;
  has_gap?: boolean;
};

export type InstrumentMatch = {
  id: number;
  exchange: string;
  tradingsymbol: string;
  name: string | null;
};

export type WatchlistSummary = {
  id: number;
  name: string;
  items: {
    instrument_id: number;
    exchange: string;
    tradingsymbol: string;
    position: number;
  }[];
};

export type OverlayPoint = { time: number; value: number };

export type SRZone = {
  kind: "support" | "resistance";
  level: string;
  zone_low: string;
  zone_high: string;
  touches: number;
};

export type IndicatorEntry = {
  name: string;
  status: string;
  value?: string | null;
  signal?: string | null;
  histogram?: string | null;
  upper?: string | null;
  middle?: string | null;
  lower?: string | null;
  bandwidth?: string | null;
  pct_b?: string | null;
  direction?: string | null;
  plus_di?: string | null;
  minus_di?: string | null;
  k?: string | null;
  d?: string | null;
  trend?: string | null;
  levels?: Record<string, string>;
  reason?: string;
  required_bars?: number;
  available_bars?: number;
  as_of?: string | null;
};

export type StructureReport = {
  trend: string;
  structure_label: string;
  support_zones: SRZone[];
  resistance_zones: SRZone[];
  signals: {
    kind: string;
    direction: string;
    level?: string;
    pattern?: string;
    at: string;
  }[];
  volume_spike: {
    status: string;
    is_spike: boolean;
    ratio?: string;
    reason?: string;
  };
  volatility: {
    status: string;
    is_unusual: boolean;
    ratio?: string;
    atr_14?: string;
  };
};

export type AnalysisPayload = {
  exchange: string;
  tradingsymbol: string;
  timeframe: string;
  bar_count: number;
  as_of: string | null;
  source: string | null;
  freshness: Freshness;
  indicators: Record<string, IndicatorEntry>;
  structure: StructureReport;
  overlays: Record<string, OverlayPoint[]>;
};

export type BreadthSummary = {
  status: string;
  reason: string | null;
  universe_size: number;
  advances: number | null;
  declines: number | null;
  unchanged: number | null;
  ad_ratio: string | null;
  top_gainers: {
    exchange: string;
    tradingsymbol: string;
    last_price: string | null;
    change_pct: string | null;
    freshness: Freshness;
  }[];
  top_losers: {
    exchange: string;
    tradingsymbol: string;
    last_price: string | null;
    change_pct: string | null;
    freshness: Freshness;
  }[];
};

export type ReportSkeleton = {
  kind: string;
  title: string;
  generated_at: string;
  session_state: string;
  session_label: string;
  breadth_status: string;
  breadth_summary: string;
  fii_dii: string;
  global_cues: string;
  sector_leaders: {
    top: { label: string; change_pct: string | null } | null;
    bottom: { label: string; change_pct: string | null } | null;
  };
};

export type MarketOverview = {
  sector_performance: {
    label: string;
    tradingsymbol: string;
    change_pct: string | null;
    freshness: Freshness;
  }[];
  breadth: BreadthSummary;
  external: {
    fii_dii: { status: string; reason: string };
    global_markets: { status: string; reason: string };
  };
  reports: {
    pre_market: ReportSkeleton;
    closing: ReportSkeleton;
  };
};

export type NewsItem = {
  source: string;
  source_tier: string;
  classification: "FACT" | "RUMOUR";
  url: string;
  title: string;
  body: string | null;
  published_at: string;
  fetched_at: string;
  age_minutes: number;
  age_hours: number;
  is_stale: boolean;
  is_breaking: boolean;
};

export type NewsPayload = {
  items: NewsItem[];
  feed_errors: { feed: string; url: string; error: string }[];
  stale_after_hours: number;
};

export type AiSummaryResponse = {
  status: "OK" | "UNAVAILABLE" | "REJECTED";
  reason: string | null;
  provider: string | null;
  model: string | null;
  output: {
    summary: string;
    reasons: { fact_id: string; text: string }[];
    risks: string[];
    what_would_change_the_view: string[];
    missing_or_stale_notice: string | null;
  } | null;
  facts: {
    as_of: string;
    session_state: string;
    facts: { id: string; kind: string; label: string; value: string; freshness?: string }[];
    missing_inputs: string[];
    stale_inputs: string[];
  };
};

export type RiskConfig = {
  capital: string;
  risk_per_trade_pct: string;
  risk_per_trade_inr: string | null;
  max_daily_loss_inr: string;
  max_trades_per_day: number;
  max_open_positions: number;
  min_reward_risk: string;
  style: string;
  preferred_mode: string;
  loss_measure: string;
  costs_verified_on: string | null;
  costs_source_url: string;
  costs_valid: boolean;
};

export type RiskState = {
  session_date: string;
  realized_loss_inr: string;
  max_daily_loss_inr: string;
  closed_trades_count: number;
  max_trades_per_day: number;
  state: string;
  can_trade: boolean;
  reason: string | null;
};

export type TradeSetup = {
  id: number;
  exchange: string;
  tradingsymbol: string;
  style: string;
  setup_type: string;
  status: "actionable" | "NO_TRADE" | "locked_daily_loss";
  no_trade_reason: string | null;
  direction: "long" | "short" | null;
  entry_low: string | null;
  entry_high: string | null;
  stop_loss: string | null;
  target_1: string | null;
  target_2: string | null;
  target_3: string | null;
  reward_risk: string | null;
  quantity: number | null;
  max_loss_inr: string | null;
  holding_period: string | null;
  confidence_note: string;
  supporting_indicators: string[];
  invalidation: string | null;
  gap_risk: boolean;
  data_freshness: Freshness;
  analysis_at: string;
};

export type PaperTrade = {
  id: number;
  exchange: string;
  tradingsymbol: string;
  style: string;
  setup_type: string;
  status: "open" | "closed" | "cancelled";
  direction: "long" | "short";
  quantity: number;
  entry_price: string;
  exit_price: string | null;
  stop_loss: string;
  target: string | null;
  opened_at: string;
  closed_at: string | null;
  pnl_inr: string | null;
  unrealized_pnl_inr: string | null;
  charges_inr: string | null;
  price_source: string;
};

export type PaperStats = {
  open_count: number;
  closed_count: number;
  min_trusted_trades: number;
  overall_trusted: boolean;
  win_rate: string | null;
  net_pnl_inr: string;
  by_setup: {
    setup_type: string;
    closed_count: number;
    win_rate: string;
    net_pnl_inr: string;
    trusted: boolean;
    gate_label: string;
  }[];
};

export type JournalEntry = {
  id: number;
  session_date: string;
  tradingsymbol: string | null;
  strategy: string | null;
  notes: string | null;
  market_conditions: string | null;
  emotional_notes: string | null;
};

export type JournalAnalytics = {
  total_journal_entries: number;
  total_closed_trades: number;
  overtrading_days: string[];
  poor_rr_trades: number;
  stop_violations: number;
  best_strategies: { strategy: string; trades: number; win_rate: string; net_pnl_inr: string }[];
};

export type BacktestRun = {
  id: number;
  strategy: string;
  style: string;
  exchange: string;
  tradingsymbol: string;
  in_sample: boolean;
  sample_size: number;
  min_sample_size: number;
  verdict: string;
  profitable_claim_allowed: boolean;
  win_rate: string | null;
  profit_factor: string | null;
  max_drawdown: string;
  sharpe: string | null;
  net_profit: string;
  adjustment_basis: string;
  adjustment_warning: string | null;
};

export type ScenarioResponse = {
  exchange: string;
  tradingsymbol: string;
  horizon_bars: number;
  status: string;
  sample_size: number;
  min_sample_size: number;
  current_regime: string;
  scenarios: {
    scenario: string;
    status: string;
    probability_pct: string | null;
    ci_95_low: string | null;
    ci_95_high: string | null;
    sample_size: number;
    expected_move_pct_range: string | null;
    expected_price_range: string | null;
    invalidation_level: string | null;
  }[];
};

export const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "http://127.0.0.1:5000";

export async function fetchJson<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch(url, init);
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return (await res.json()) as T;
}
