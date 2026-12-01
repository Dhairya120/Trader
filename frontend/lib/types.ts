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

export type ProviderSessionState =
  | "NOT_CONFIGURED"
  | "LOGGED_OUT"
  | "ACTIVE"
  | "EXPIRED"
  | "ERROR";

export type ProviderBudgetSnapshot = {
  provider: string;
  date_ist: string;
  daily_used: number;
  daily_limit: number;
  daily_remaining: number;
  pct_used: number;
  backoff_seconds: number;
  throttled_priorities: string[];
};

export type ProviderStatus = {
  provider: string;
  connected: boolean;
  session_state?: ProviderSessionState;
  message: string;
  expires_at: string | null;
  last_error?: string | null;
  login_path: string | null;
  budget?: ProviderBudgetSnapshot;
  subscription_caps?: {
    limit: number;
    admitted_count: number;
    dropped_count: number;
    dropped: { exchange: string; tradingsymbol: string; priority: string; drop_reason: string }[];
  } | null;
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
  volume_freshness?: string;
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
    volume_freshness?: string;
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
  universe_name?: string | null;
  refreshed_at?: string | null;
  refresh_age_seconds?: number | null;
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
  persisted?: boolean;
  pending_outcomes_count?: number;
  checklist?: string[];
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
    next_day_prep?: ReportSkeleton;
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
  content_hash?: string;
  age_minutes: number;
  age_hours: number;
  is_stale: boolean;
  is_breaking: boolean;
  event_cluster_id?: string | null;
  explanation_source?: "AI" | "RULE_BASED";
  provider?: string | null;
  model?: string | null;
  category?: string;
  affected_assets?: string[];
  impact_direction?: number;
  sentiment?: "positive" | "negative" | "neutral";
  potential_impact?: "high" | "medium" | "low";
  short_term_impact?: string;
  long_term_impact?: string;
  explanation?: string;
  surprise?: "expected" | "unexpected" | "unknown";
  horizon?: "intraday" | "days" | "weeks";
  supporting_fact_ids?: string[];
  excluded_reason?: string | null;
};

export type NewsPayload = {
  items: NewsItem[];
  active_items?: NewsItem[];
  excluded_items?: NewsItem[];
  llm_status?: string;
  feed_errors: { feed: string; url: string; error: string }[];
  stale_after_hours: number;
};

export type AiSummaryResponse = {
  status: "OK" | "UNAVAILABLE" | "REJECTED";
  reason: string | null;
  provider: string | null;
  model: string | null;
  llm_status?: string;
  cached?: boolean;
  output: {
    summary: string;
    reasons: { fact_id: string; text: string }[];
    risks: string[];
    what_would_change_the_view: string[];
    missing_or_stale_notice: string | null;
    edge_status?: string;
    direction_mode?: string;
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
  backtest_sample_size?: number | null;
  validation_status?: string;
};

export type SetupValidationRule = {
  style: "swing" | "intraday";
  setup_type: string;
  status: string;
  enabled: boolean;
  reason: string;
  oos_sample_size: number;
  min_sample_size: number;
  oos_win_rate_pct?: number | null;
  oos_win_rate_ci_95?: [number, number] | null;
  oos_profit_factor?: number | null;
  oos_profit_factor_ci_95?: [number, number] | null;
  oos_max_drawdown_inr?: number;
  oos_net_pnl_after_costs_inr?: number;
  oos_expectancy_inr?: number | null;
  oos_expectancy_ci_95?: [number, number] | null;
};

export type SetupValidationReport = {
  status: string;
  generated_at?: string;
  data_source_notice?: string;
  walk_forward_split_ratio?: number;
  slippage_bps?: string;
  swing_rules: SetupValidationRule[];
  intraday_rules: SetupValidationRule[];
  summary?: {
    swing_total: number;
    swing_enabled: number;
    swing_disabled_unproven: number;
    intraday_not_verified: number;
  };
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
  discipline_score_pct?: string | null;
  emotion_breakdown?: { emotion: string; entries: number }[];
  daily_pnl?: { day: string; trades: number; wins: number; net_pnl_inr: string }[];
  weekly_pnl?: { week: string; trades: number; wins: number; net_pnl_inr: string }[];
  monthly_pnl?: { month: string; trades?: number; wins?: number; net_pnl_inr: string }[];
};

export type ChartDrawingPoint = {
  time: number;
  price: number;
};

export type ChartDrawing = {
  id: string;
  exchange: string;
  tradingsymbol: string;
  timeframe: string;
  kind: "trendline" | "horizontal" | "fibonacci" | "rectangle";
  points: ChartDrawingPoint[];
  label: string;
  color: string;
  created_at?: string;
};

export type PriceAlertRule = {
  id: number;
  exchange: string;
  tradingsymbol: string;
  condition: "above" | "below";
  target_price: string;
  active: boolean;
  triggered_at: string | null;
  created_at: string;
};

export type InAppAlert = {
  id: number;
  category: "price_level" | "setup_triggered" | "news" | "risk_lockout";
  severity: "info" | "warning" | "critical";
  exchange: string | null;
  tradingsymbol: string | null;
  title: string;
  message: string;
  acknowledged: boolean;
  created_at: string;
};

export type AlertsPayload = {
  channel: string;
  alerts: InAppAlert[];
  rules: PriceAlertRule[];
  unread_count: number;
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

export type CorporateActionItem = {
  exchange: string;
  tradingsymbol: string;
  action_type: string;
  ex_date: string;
  ratio_numerator: string | null;
  ratio_denominator: string | null;
  cash_amount: string | null;
  source: string;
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

export type OutlookContextResponse = {
  exchange: string;
  tradingsymbol: string;
  horizon: "pre_market" | "intraday" | "next_session";
  decision_time: string;
  target_time: string;
  direction_mode: "CONTEXT_ONLY" | "ACTIVE";
  edge_status: "NO_PROVEN_EDGE" | "PROVISIONAL" | "EDGE";
  show_probabilities: boolean;
  status: string;
  is_no_call: boolean;
  no_call_reason: string | null;
  gate_reasons: string[];
  gating_flags: Record<string, boolean>;
  data_freshness: Freshness;
  is_simulated: boolean;
  ledger_status: string;
  ledger_persisted: boolean;
  ledger_error: string | null;
  probs: Record<"UP" | "FLAT" | "DOWN", number> | null;
  prob_intervals: Record<"UP" | "FLAT" | "DOWN", [number, number]> | null;
  structure: {
    trend: string;
    structure_label: string;
    support_zones: { kind: string; level: string; zone_low: string; zone_high: string; touches: number }[];
    resistance_zones: { kind: string; level: string; zone_low: string; zone_high: string; touches: number }[];
  };
  events: {
    event_in_horizon_window?: boolean;
    has_unknown_major_event?: boolean;
    minutes_to_next_high_event?: number | null;
    active_events?: { name: string; category: string; impact: string; status: string }[];
    unknown_events?: { name: string; status: string }[];
  };
  news_tilt: {
    status: string;
    tilt: number | null;
    in_probability: boolean;
    item_count?: number;
    cluster_count?: number;
    stale_excluded_count?: number;
    rumour_excluded_count?: number;
    top_3_items?: {
      title: string;
      source: string;
      source_tier: string;
      published_at: string;
      age_hours: number;
      url: string;
      sentiment?: string;
      explanation_source?: string;
    }[];
    excluded_rumour?: { title: string; source: string; age_hours: number; reason: string }[];
    excluded_stale?: { title: string; source: string; age_hours: number; reason: string }[];
    note?: string;
  };
  volatility_context: {
    status: string;
    expected_range_source: string;
    har_shadow_only: boolean;
    expected_abs_ret_pct: number | null;
    expected_hl_range_pct: number | null;
    atr_abs_scale: number | null;
    atr_hl_scale: number | null;
    note: string | null;
    india_vix_reference?: {
      status: string;
      reason: string | null;
      provider_freshness: string;
      vix_spot: number | null;
      daily_sigma_pct: number | null;
      implied_abs_ret_pct: number | null;
      implied_hl_range_pct: number | null;
      implied_hl_range_qlike_pct: number | null;
      abs_scale: number | null;
      hl_mean_scale: number | null;
      hl_qlike_scale: number | null;
      calibration_basis: string | null;
      vix_history_n: number;
    };
  };
  disclaimer: string;
};

export type OutlookDiagnosticsResponse = OutlookContextResponse & {
  forecast_group_id: string;
  snapshot_hash: string;
  train_bar_count: number;
  shadow_direction_model: {
    model_name: string;
    model_version: string;
    shadow_mode: boolean;
    probs: Record<"UP" | "FLAT" | "DOWN", number> | null;
    prob_intervals: Record<"UP" | "FLAT" | "DOWN", [number, number]> | null;
    bias_label: string | null;
  };
  shadow_volatility_model: {
    model_name: string;
    shadow_mode: boolean;
    abs_ret_pct: number | null;
    hl_range_pct: number | null;
    baselines: Record<string, { abs_ret_pct: number | null; hl_range_pct: number | null }>;
  };
  baselines: {
    climatology: Record<"UP" | "FLAT" | "DOWN", number>;
    smoothed_persistence: Record<"UP" | "FLAT" | "DOWN", number>;
  };
  scorecard: {
    edge_status: string;
    resolved_n: number;
    min_edge_n: number;
    simulated_excluded_count: number;
    model_metrics: { name: string; log_loss: number; brier_score: number; accuracy: number } | null;
    climatology_metrics: { name: string; log_loss: number; brier_score: number; accuracy: number } | null;
    persistence_metrics: { name: string; log_loss: number; brier_score: number; accuracy: number } | null;
    logloss_diff_vs_best_baseline: number | null;
    logloss_diff_ci_95: [number, number] | null;
  } | null;
  recent_ledger_rows: {
    id: number;
    forecast_group_id: string;
    created_at_utc: string;
    forecast_type: string;
    model_name: string;
    model_role: string;
    prob_up: number | null;
    prob_flat: number | null;
    prob_down: number | null;
    vol_pred_abs_pct: number | null;
    vol_pred_hl_pct: number | null;
    bias_label: string;
    no_call_reason: string | null;
    is_simulated: boolean;
  }[];
};

export type OutlookExplainResponse = {
  status: string;
  reason: string | null;
  explanation_source: "AI" | "RULE_BASED";
  provider: string | null;
  model: string | null;
  llm_status?: string;
  edge_status: string;
  direction_mode: string;
  output: {
    summary: string;
    drivers: { fact_id: string; text: string }[];
    risks: string[];
    what_would_change_the_view: string[];
    missing_or_stale_notice: string | null;
    edge_status: string;
    direction_mode: string;
  } | null;
};

export type LlmDiagnosticsResponse = {
  llm_configured: boolean;
  status_label: string;
  configured_providers: {
    name: string;
    model: string;
    interface?: string;
    base_url?: string;
    safety_rpm?: number;
    safety_daily_budget?: number;
    free_tier_rpm?: number;
    free_tier_rpd?: number;
  }[];
  today_usage: {
    provider: string;
    usage_date: string;
    requests_count: number;
    prompt_tokens: number;
    completion_tokens: number;
    total_tokens: number;
    errors_count: number;
    fallbacks_count: number;
    cache_hits_count: number;
  }[];
  recent_audit_logs: {
    id: number;
    created_at: string;
    task_type: string;
    provider: string;
    model: string;
    fallback_from: string | null;
    status: string;
    input_fact_ids: string[];
    raw_output: string;
    error_message: string | null;
    prompt_tokens: number | null;
    completion_tokens: number | null;
    total_tokens: number | null;
    latency_ms: number | null;
  }[];
};

export type SchedulerJobsDiagnosticsResponse = {
  timestamp_ist: string;
  session_state: string;
  session_label: string;
  unknown_calendar_guard_active: boolean;
  holiday_guard_active: boolean;
  calendar_source: string;
  job_statuses: {
    job_name: string;
    status: string;
    run_key: string | null;
    session_state: string | null;
    finished_at: string | null;
    error_message: string | null;
    summary_json: Record<string, unknown>;
  }[];
  recent_runs: {
    job_name: string;
    run_key: string;
    session_state: string;
    status: string;
    started_at: string;
    finished_at: string;
    summary_json: Record<string, unknown>;
    error_message: string | null;
  }[];
};

export type OptionsConfigResponse = {
  risk_free_rate: number;
  dividend_yield: number;
  day_count_basis: number;
  expiry_close_ist: string;
  disclosures: string[];
  chain_feed_status: "UNAVAILABLE" | "ACTIVE";
  chain_feed_reason: string;
};

export type OptionsAnalyzeResponse = {
  status: string;
  exercise_style: "EUROPEAN";
  ttm_years: number;
  rate: number;
  dividend_yield: number;
  volatility_used: number;
  iv: {
    status: "OK" | "UNAVAILABLE";
    iv: number | null;
    iv_pct: number | null;
    iterations: number;
    method: string;
    reason: string | null;
  } | null;
  greeks: {
    price: number;
    intrinsic_value: number;
    extrinsic_value: number;
    delta: number;
    gamma: number;
    theta_per_day: number;
    vega_per_1pct: number;
    rho_per_1pct: number;
  };
  provenance: {
    provenance: "COMPUTED_BSM" | "PROVIDER" | "DUAL_COMPARE";
    provider_name: string | null;
    computed_bsm: Record<string, number> | null;
    provider: Record<string, number> | null;
    diffs: Record<string, number>;
  };
  payoff: {
    status: string;
    net_cashflow_inr: number;
    max_profit_inr: number | string | null;
    max_loss_inr: number | string | null;
    breakevens: number[];
    curve: { spot: number; pnl: number }[];
    disclosures: string[];
  } | null;
  disclosures: string[];
};

export type TipVerificationCheck = {
  id: string;
  label: string;
  passed: boolean;
  detail: string;
};

export type VerifiedTipPayload = {
  exchange: string;
  tradingsymbol: string;
  contractLabel: string;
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
  confluenceScore?: string;
  riskReward?: number;
  expiryDate?: string;
  expiryLabel?: string;
  expiryType?: "WEEKLY" | "MONTHLY";
  dteDays?: number;
  isExpiryDay?: boolean;
  riskLevel?: "LOW" | "MODERATE" | "BLOCKED";
  riskNote?: string;
  isSimulated: boolean;
};

export type TipVerificationResponse = {
  exchange: string;
  tradingsymbol: string;
  short_name: string;
  timeframe: string;
  mode: "FNO" | "SPOT";
  verdict: "VERIFIED_TIP" | "MODERATE_RISK_TIP" | "PRACTICE_TIP" | "NO_CALL";
  is_verified: boolean;
  is_practice: boolean;
  risk_level?: "LOW" | "MODERATE" | "BLOCKED";
  risk_note?: string;
  spot: number | null;
  freshness: Freshness;
  session_state: string;
  confluence_score: string;
  risk_reward: number | null;
  expiry_date?: string;
  expiry_label?: string;
  expiry_type?: "WEEKLY" | "MONTHLY";
  dte_days?: number;
  is_expiry_day?: boolean;
  summary: string;
  reason: string;
  checks: TipVerificationCheck[];
  tip: VerifiedTipPayload | null;
  disclaimer: string;
};

export type TipScanResponse = {
  results: TipVerificationResponse[];
  verified_count: number;
  no_call_count: number;
  disclaimer: string;
};

export const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "http://127.0.0.1:5000";

export async function fetchJson<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch(url, init);
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return (await res.json()) as T;
}
