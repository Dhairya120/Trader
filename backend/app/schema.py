"""Idempotent schema from docs/SCHEMA.md. Requires TimescaleDB when used."""

from __future__ import annotations

ENUMS: dict[str, tuple[str, ...]] = {
    "freshness_state": ("LIVE", "DELAYED", "STALE", "UNAVAILABLE", "SIMULATED"),
    "session_state": (
        "CLOSED_WEEKEND",
        "CLOSED_HOLIDAY",
        "PRE_OPEN",
        "OPEN",
        "POST_CLOSE",
        "SPECIAL_SESSION",
        "UNKNOWN",
    ),
    "source_tier": ("official", "reputable_publisher", "social_unverified"),
    "news_class": ("FACT", "RUMOUR"),
    "setup_style": ("intraday", "swing"),
    "setup_direction": ("long", "short"),
    "setup_status": ("actionable", "NO_TRADE", "locked_daily_loss"),
    "paper_trade_status": ("open", "closed", "cancelled"),
}

TABLES: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS instruments (
      id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
      exchange text NOT NULL,
      tradingsymbol text NOT NULL,
      name text,
      instrument_token bigint,
      exchange_token text,
      instrument_type text,
      segment text,
      expiry date,
      strike numeric,
      tick_size numeric,
      lot_size integer,
      last_dump_on date NOT NULL,
      is_active boolean NOT NULL DEFAULT true,
      UNIQUE (exchange, tradingsymbol)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS last_quotes (
      instrument_id bigint PRIMARY KEY REFERENCES instruments (id),
      last_price numeric,
      open numeric,
      high numeric,
      low numeric,
      prev_close numeric,
      volume numeric,
      change numeric,
      change_pct numeric,
      source text NOT NULL,
      exchange_timestamp timestamptz,
      received_at timestamptz NOT NULL,
      freshness freshness_state NOT NULL,
      updated_at timestamptz NOT NULL DEFAULT now()
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS ticks (
      received_at timestamptz NOT NULL,
      instrument_id bigint NOT NULL REFERENCES instruments (id),
      last_price numeric NOT NULL,
      volume numeric,
      source text NOT NULL,
      exchange_timestamp timestamptz,
      freshness freshness_state NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS candles (
      instrument_id bigint NOT NULL REFERENCES instruments (id),
      timeframe text NOT NULL CHECK (timeframe IN
        ('1m','3m','5m','15m','30m','1h','4h','1d','1w','1mo')),
      open_time timestamptz NOT NULL,
      open numeric,
      high numeric,
      low numeric,
      close numeric,
      volume numeric,
      oi numeric,
      is_gap boolean NOT NULL DEFAULT false,
      has_gap boolean NOT NULL DEFAULT false,
      source text NOT NULL,
      adjustment_basis text NOT NULL DEFAULT 'unknown'
        CHECK (adjustment_basis IN ('unknown', 'raw', 'adjusted')),
      reconciled_at timestamptz,
      PRIMARY KEY (instrument_id, timeframe, open_time)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS market_calendar (
      session_date date PRIMARY KEY,
      state session_state NOT NULL,
      open_at timestamptz,
      close_at timestamptz,
      name text,
      source text NOT NULL,
      loaded_at timestamptz NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS holiday_fetch_state (
      id smallint PRIMARY KEY DEFAULT 1 CHECK (id = 1),
      source_url text,
      fetched_at timestamptz,
      valid_until timestamptz,
      last_error text
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS watchlists (
      id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
      name text NOT NULL,
      created_at timestamptz NOT NULL DEFAULT now()
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS watchlist_items (
      watchlist_id bigint NOT NULL REFERENCES watchlists (id) ON DELETE CASCADE,
      instrument_id bigint NOT NULL REFERENCES instruments (id),
      position integer NOT NULL,
      added_at timestamptz NOT NULL DEFAULT now(),
      PRIMARY KEY (watchlist_id, instrument_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS provider_sessions (
      id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
      provider text NOT NULL,
      user_id text,
      access_token bytea NOT NULL,
      created_at timestamptz NOT NULL,
      expires_at timestamptz NOT NULL,
      invalidated_at timestamptz
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS news_items (
      id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
      source text NOT NULL,
      source_tier source_tier NOT NULL,
      classification news_class NOT NULL,
      url text NOT NULL,
      title text NOT NULL,
      body text,
      published_at timestamptz NOT NULL,
      fetched_at timestamptz NOT NULL,
      content_hash text NOT NULL,
      UNIQUE (source, url)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS indicator_snapshots (
      instrument_id bigint NOT NULL REFERENCES instruments (id),
      timeframe text NOT NULL,
      as_of timestamptz NOT NULL,
      name text NOT NULL,
      params jsonb NOT NULL,
      values jsonb NOT NULL,
      source text NOT NULL,
      freshness freshness_state NOT NULL,
      PRIMARY KEY (instrument_id, timeframe, as_of, name, params)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS risk_config (
      id smallint PRIMARY KEY DEFAULT 1 CHECK (id = 1),
      capital numeric NOT NULL,
      risk_per_trade_pct numeric NOT NULL,
      risk_per_trade_inr numeric,
      max_daily_loss_inr numeric NOT NULL,
      max_trades_per_day integer NOT NULL,
      max_open_positions integer NOT NULL,
      min_reward_risk numeric NOT NULL,
      style setup_style NOT NULL,
      costs_verified_on date,
      updated_at timestamptz NOT NULL DEFAULT now()
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS daily_risk_state (
      session_date date PRIMARY KEY,
      realized_loss_inr numeric NOT NULL DEFAULT 0,
      state text NOT NULL CHECK (state IN
        ('TRADING', 'LOCKED_DAILY_LOSS', 'LOCKED_MAX_TRADES')),
      locked_at timestamptz,
      reason text
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS trade_setups (
      id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
      instrument_id bigint NOT NULL REFERENCES instruments (id),
      style setup_style NOT NULL,
      setup_type text NOT NULL,
      status setup_status NOT NULL,
      no_trade_reason text,
      direction setup_direction,
      entry_low numeric,
      entry_high numeric,
      stop_loss numeric,
      target_1 numeric,
      target_2 numeric,
      target_3 numeric,
      reward_risk numeric,
      quantity integer,
      max_loss_inr numeric,
      holding_period text,
      confidence_note text,
      invalidation text,
      facts jsonb NOT NULL,
      data_freshness freshness_state NOT NULL,
      analysis_at timestamptz NOT NULL,
      backtest_sample_size integer
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS paper_trades (
      id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
      setup_id bigint REFERENCES trade_setups (id),
      instrument_id bigint NOT NULL REFERENCES instruments (id),
      status paper_trade_status NOT NULL,
      direction setup_direction NOT NULL,
      quantity integer NOT NULL CHECK (quantity > 0),
      entry_price numeric NOT NULL,
      exit_price numeric,
      stop_loss numeric NOT NULL,
      target numeric,
      opened_at timestamptz NOT NULL,
      closed_at timestamptz,
      pnl_inr numeric,
      charges_inr numeric,
      price_source text NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS journal_entries (
      id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
      paper_trade_id bigint REFERENCES paper_trades (id),
      session_date date NOT NULL,
      instrument_id bigint REFERENCES instruments (id),
      strategy text,
      notes text,
      market_conditions text,
      emotional_notes text,
      created_at timestamptz NOT NULL DEFAULT now()
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS backtest_runs (
      id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
      strategy text NOT NULL,
      params jsonb NOT NULL,
      started_at timestamptz NOT NULL,
      finished_at timestamptz,
      sample_size integer,
      win_rate numeric,
      avg_win numeric,
      avg_loss numeric,
      profit_factor numeric,
      max_drawdown numeric,
      sharpe numeric,
      net_profit numeric,
      costs_verified_on date,
      in_sample boolean NOT NULL,
      notes text NOT NULL DEFAULT ''
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS corporate_actions (
      id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
      instrument_id bigint NOT NULL REFERENCES instruments (id),
      action_type text NOT NULL CHECK (action_type IN ('split', 'bonus', 'dividend')),
      ex_date date NOT NULL,
      ratio_numerator numeric,
      ratio_denominator numeric,
      cash_amount numeric,
      source text NOT NULL,
      UNIQUE (instrument_id, action_type, ex_date)
    )
    """,
)


def migrate(conn) -> None:
    conn.execute("CREATE EXTENSION IF NOT EXISTS timescaledb")
    for name, labels in ENUMS.items():
        _ensure_enum(conn, name, labels)
    for statement in TABLES:
        conn.execute(statement)
    conn.execute("ALTER TABLE trade_setups ADD COLUMN IF NOT EXISTS confidence_note text")
    _indexes(conn)
    _hypertable(conn, "ticks", "received_at", "1 day")
    _hypertable(conn, "candles", "open_time", "7 days")
    _policies(conn)


def _ensure_enum(conn, name: str, labels: tuple[str, ...]) -> None:
    row = conn.execute("SELECT 1 FROM pg_type WHERE typname = %s", (name,)).fetchone()
    if row:
        return
    quoted = ", ".join("'" + label.replace("'", "''") + "'" for label in labels)
    conn.execute(f"CREATE TYPE {name} AS ENUM ({quoted})")


def _indexes(conn) -> None:
    statements = (
        "CREATE INDEX IF NOT EXISTS instruments_token_idx ON instruments (instrument_token)",
        (
            "CREATE INDEX IF NOT EXISTS instruments_symbol_search_idx "
            "ON instruments (tradingsymbol text_pattern_ops)"
        ),
        (
            "CREATE INDEX IF NOT EXISTS provider_sessions_active_idx "
            "ON provider_sessions (provider, expires_at DESC)"
        ),
    )
    for statement in statements:
        conn.execute(statement)


def _hypertable(conn, table: str, column: str, chunk: str) -> None:
    row = conn.execute(
        """
        SELECT 1 FROM timescaledb_information.hypertables
        WHERE hypertable_name = %s
        """,
        (table,),
    ).fetchone()
    if row:
        return
    conn.execute(
        f"SELECT create_hypertable('{table}', '{column}', "
        f"chunk_time_interval => INTERVAL '{chunk}')"
    )


def _policies(conn) -> None:
    statements = (
        """
        ALTER TABLE ticks SET (
          timescaledb.compress,
          timescaledb.compress_segmentby = 'instrument_id',
          timescaledb.compress_orderby = 'received_at DESC'
        )
        """,
        "SELECT add_compression_policy('ticks', INTERVAL '1 day', if_not_exists => true)",
        "SELECT add_retention_policy('ticks', INTERVAL '3 days', if_not_exists => true)",
        """
        ALTER TABLE candles SET (
          timescaledb.compress,
          timescaledb.compress_segmentby = 'instrument_id, timeframe',
          timescaledb.compress_orderby = 'open_time DESC'
        )
        """,
        "SELECT add_compression_policy('candles', INTERVAL '14 days', if_not_exists => true)",
    )
    for statement in statements:
        conn.execute(statement)
