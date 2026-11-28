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

export const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "http://127.0.0.1:5000";
