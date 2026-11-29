"""Idempotent schema from docs/SCHEMA.md. Supports TimescaleDB or plain PostgreSQL 16."""

from __future__ import annotations

import re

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
      volume_freshness text NOT NULL DEFAULT 'LIVE',
      PRIMARY KEY (instrument_id, timeframe, open_time)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS provider_budget_usage (
      provider text NOT NULL,
      usage_date date NOT NULL,
      priority text NOT NULL,
      count integer NOT NULL DEFAULT 0,
      updated_at timestamptz NOT NULL DEFAULT now(),
      PRIMARY KEY (provider, usage_date, priority)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS history_gaps (
      instrument_id bigint NOT NULL REFERENCES instruments (id),
      timeframe text NOT NULL,
      gap_start timestamptz NOT NULL,
      gap_end timestamptz NOT NULL,
      reason text NOT NULL,
      recorded_at timestamptz NOT NULL DEFAULT now(),
      PRIMARY KEY (instrument_id, timeframe, gap_start)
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
    """
    CREATE TABLE IF NOT EXISTS outlook_forecasts (
      id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
      forecast_group_id uuid NOT NULL,
      created_at_utc timestamptz NOT NULL DEFAULT now(),
      instrument_id bigint REFERENCES instruments (id),
      exchange text NOT NULL,
      tradingsymbol text NOT NULL,
      horizon text NOT NULL CHECK (horizon IN ('pre_market', 'intraday', 'next_session')),
      forecast_type text NOT NULL DEFAULT 'direction'
        CHECK (forecast_type IN ('direction', 'volatility')),
      model_name text NOT NULL,
      model_role text NOT NULL CHECK (model_role IN ('shadow', 'baseline', 'active')),
      decision_time timestamptz NOT NULL,
      target_time timestamptz NOT NULL,
      model_version text NOT NULL,
      feature_snapshot jsonb NOT NULL,
      feature_hash text NOT NULL,
      feature_availability jsonb NOT NULL,
      prob_up numeric,
      prob_flat numeric,
      prob_down numeric,
      prob_intervals jsonb,
      expected_range_pct jsonb,
      vol_pred_abs_pct numeric,
      vol_pred_hl_pct numeric,
      news_tilt_snapshot jsonb NOT NULL DEFAULT '{}'::jsonb,
      gating_flags jsonb NOT NULL DEFAULT '{}'::jsonb,
      bias_label text NOT NULL,
      no_call_reason text,
      data_freshness freshness_state NOT NULL,
      is_simulated boolean NOT NULL DEFAULT false,
      shadow_mode boolean NOT NULL DEFAULT true,
      UNIQUE (forecast_group_id, model_name, forecast_type)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS outlook_outcomes (
      forecast_id bigint PRIMARY KEY REFERENCES outlook_forecasts (id),
      resolved_at timestamptz NOT NULL DEFAULT now(),
      entry_price numeric NOT NULL,
      exit_price numeric NOT NULL,
      high_price numeric,
      low_price numeric,
      realised_return_pct numeric NOT NULL,
      realised_class text NOT NULL CHECK (realised_class IN ('UP', 'FLAT', 'DOWN')),
      realised_abs_return_pct numeric NOT NULL,
      realised_hl_range_pct numeric,
      source text NOT NULL,
      is_simulated boolean NOT NULL DEFAULT false
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS news_intelligence (
      content_hash text PRIMARY KEY,
      event_cluster_id text NOT NULL,
      explanation_source text NOT NULL CHECK (explanation_source IN ('AI', 'RULE_BASED')),
      provider text,
      model text,
      category text NOT NULL,
      affected_assets jsonb NOT NULL DEFAULT '[]'::jsonb,
      impact_direction smallint NOT NULL CHECK (impact_direction IN (-1, 0, 1)),
      sentiment text NOT NULL CHECK (sentiment IN ('positive', 'negative', 'neutral')),
      potential_impact text NOT NULL CHECK (potential_impact IN ('high', 'medium', 'low')),
      short_term_impact text NOT NULL,
      long_term_impact text NOT NULL,
      explanation text NOT NULL,
      surprise text NOT NULL CHECK (surprise IN ('expected', 'unexpected', 'unknown')),
      horizon text NOT NULL CHECK (horizon IN ('intraday', 'days', 'weeks')),
      supporting_fact_ids jsonb NOT NULL DEFAULT '[]'::jsonb,
      raw_output text,
      labeled_at timestamptz NOT NULL DEFAULT now()
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS llm_response_cache (
      cache_key text PRIMARY KEY,
      task_type text NOT NULL,
      content_hash text NOT NULL,
      provider text NOT NULL,
      model text NOT NULL,
      response_json jsonb NOT NULL,
      raw_output text NOT NULL,
      input_fact_ids jsonb NOT NULL DEFAULT '[]'::jsonb,
      created_at timestamptz NOT NULL DEFAULT now()
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS llm_budget_usage (
      provider text NOT NULL,
      usage_date date NOT NULL,
      requests_count integer NOT NULL DEFAULT 0,
      prompt_tokens bigint NOT NULL DEFAULT 0,
      completion_tokens bigint NOT NULL DEFAULT 0,
      total_tokens bigint NOT NULL DEFAULT 0,
      errors_count integer NOT NULL DEFAULT 0,
      fallbacks_count integer NOT NULL DEFAULT 0,
      cache_hits_count integer NOT NULL DEFAULT 0,
      updated_at timestamptz NOT NULL DEFAULT now(),
      PRIMARY KEY (provider, usage_date)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS llm_audit_logs (
      id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
      created_at timestamptz NOT NULL DEFAULT now(),
      task_type text NOT NULL,
      content_hash text NOT NULL,
      provider text NOT NULL,
      model text NOT NULL,
      fallback_from text,
      status text NOT NULL,
      input_fact_ids jsonb NOT NULL DEFAULT '[]'::jsonb,
      raw_output text NOT NULL,
      error_message text,
      prompt_tokens integer,
      completion_tokens integer,
      total_tokens integer,
      latency_ms double precision
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS scheduler_job_runs (
      job_name text NOT NULL,
      run_key text NOT NULL,
      session_state text NOT NULL,
      status text NOT NULL CHECK (
        status IN (
          'SUCCESS',
          'FAILED',
          'SKIPPED_HOLIDAY',
          'SKIPPED_UNKNOWN_CALENDAR',
          'SKIPPED_BUDGET'
        )
      ),
      started_at timestamptz NOT NULL,
      finished_at timestamptz NOT NULL,
      summary_json jsonb NOT NULL DEFAULT '{}'::jsonb,
      error_message text,
      PRIMARY KEY (job_name, run_key)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS market_reports (
      id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
      report_date date NOT NULL,
      kind text NOT NULL CHECK (kind IN ('pre_market', 'closing', 'next_day_prep')),
      title text NOT NULL,
      generated_at timestamptz NOT NULL,
      session_state text NOT NULL,
      payload jsonb NOT NULL DEFAULT '{}'::jsonb,
      UNIQUE (report_date, kind)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS chart_drawings (
      id text PRIMARY KEY,
      exchange text NOT NULL,
      tradingsymbol text NOT NULL,
      timeframe text NOT NULL,
      kind text NOT NULL CHECK (kind IN ('trendline', 'horizontal', 'fibonacci', 'rectangle')),
      points jsonb NOT NULL DEFAULT '[]'::jsonb,
      label text NOT NULL DEFAULT '',
      color text NOT NULL DEFAULT '#60a5fa',
      created_at timestamptz NOT NULL DEFAULT now()
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS price_alert_rules (
      id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
      exchange text NOT NULL,
      tradingsymbol text NOT NULL,
      condition text NOT NULL CHECK (condition IN ('above', 'below')),
      target_price numeric NOT NULL,
      active boolean NOT NULL DEFAULT true,
      triggered_at timestamptz,
      created_at timestamptz NOT NULL DEFAULT now()
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS in_app_alerts (
      id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
      category text NOT NULL CHECK (
        category IN ('price_level', 'setup_triggered', 'news', 'risk_lockout')
      ),
      severity text NOT NULL CHECK (severity IN ('info', 'warning', 'critical')),
      exchange text,
      tradingsymbol text,
      title text NOT NULL,
      message text NOT NULL,
      acknowledged boolean NOT NULL DEFAULT false,
      dedupe_key text UNIQUE,
      created_at timestamptz NOT NULL DEFAULT now()
    )
    """,
)

OUTLOOK_APPEND_ONLY_SQL: tuple[str, ...] = (
    """
    CREATE OR REPLACE FUNCTION prevent_outlook_forecast_mutation()
    RETURNS trigger AS $$
    BEGIN
      RAISE EXCEPTION 'outlook_forecasts is append-only; % is forbidden', TG_OP;
    END;
    $$ LANGUAGE plpgsql
    """,
    "DROP TRIGGER IF EXISTS outlook_forecasts_immutable ON outlook_forecasts",
    """
    CREATE TRIGGER outlook_forecasts_immutable
      BEFORE UPDATE OR DELETE ON outlook_forecasts
      FOR EACH ROW EXECUTE FUNCTION prevent_outlook_forecast_mutation()
    """,
    "DROP TRIGGER IF EXISTS outlook_forecasts_no_truncate ON outlook_forecasts",
    """
    CREATE TRIGGER outlook_forecasts_no_truncate
      BEFORE TRUNCATE ON outlook_forecasts
      FOR EACH STATEMENT EXECUTE FUNCTION prevent_outlook_forecast_mutation()
    """,
    """
    CREATE OR REPLACE FUNCTION prevent_outlook_outcomes_truncate()
    RETURNS trigger AS $$
    BEGIN
      RAISE EXCEPTION 'outlook_outcomes cannot be truncated (% is forbidden)', TG_OP;
    END;
    $$ LANGUAGE plpgsql
    """,
    "DROP TRIGGER IF EXISTS outlook_outcomes_no_truncate ON outlook_outcomes",
    """
    CREATE TRIGGER outlook_outcomes_no_truncate
      BEFORE TRUNCATE ON outlook_outcomes
      FOR EACH STATEMENT EXECUTE FUNCTION prevent_outlook_outcomes_truncate()
    """,
)

_PG_IDENT_RE = re.compile(r"^[a-z_][a-z0-9_]*$")


def build_restricted_role_sql(role_name: str, role_password: str) -> tuple[str, ...]:
    """DDL granting INSERT/SELECT only on Outlook ledger tables (no UPDATE/DELETE/TRUNCATE)."""
    if not _PG_IDENT_RE.match(role_name):
        raise ValueError(f"Invalid Postgres role identifier: {role_name!r}")
    if not role_password or role_password == "change_me":
        raise ValueError("Restricted app role requires a non-default password")
    pw_lit = "'" + role_password.replace("'", "''") + "'"
    return (
        f"""
        DO $$
        BEGIN
          IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{role_name}') THEN
            CREATE ROLE {role_name} NOINHERIT LOGIN PASSWORD {pw_lit};
          ELSE
            IF EXISTS (
              SELECT 1 FROM pg_roles
              WHERE rolname = '{role_name}' AND (rolsuper OR rolcreatedb OR rolcreaterole)
            ) THEN
              RAISE EXCEPTION 'Refusing privileged ledger role %', '{role_name}';
            END IF;
            ALTER ROLE {role_name} NOINHERIT LOGIN PASSWORD {pw_lit};
          END IF;
        END $$
        """,
        f"GRANT USAGE ON SCHEMA public TO {role_name}",
        "REVOKE ALL ON outlook_forecasts, outlook_outcomes FROM PUBLIC",
        f"REVOKE ALL ON outlook_forecasts, outlook_outcomes FROM {role_name}",
        f"GRANT SELECT, INSERT ON TABLE outlook_forecasts, outlook_outcomes TO {role_name}",
        f"GRANT SELECT ON TABLE instruments, candles, last_quotes TO {role_name}",
        f"GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO {role_name}",
    )


def ensure_outlook_restricted_role(
    conn,
    *,
    role_name: str = "outlook_writer",
    role_password: str,
) -> None:
    """Create or update restricted INSERT/SELECT-only Postgres role for Outlook ledger."""
    for stmt in build_restricted_role_sql(role_name, role_password):
        conn.execute(stmt)


def _has_timescaledb(conn) -> bool:
    row = conn.execute(
        "SELECT 1 FROM pg_available_extensions WHERE name = 'timescaledb'"
    ).fetchone()
    return bool(row)


def migrate(conn) -> bool:
    """Apply idempotent schema. Returns True if TimescaleDB is enabled, False on plain Postgres."""
    has_timescale = _has_timescaledb(conn)
    if has_timescale:
        conn.execute("CREATE EXTENSION IF NOT EXISTS timescaledb")
    for name, labels in ENUMS.items():
        _ensure_enum(conn, name, labels)
    for statement in TABLES:
        conn.execute(statement)
    for statement in OUTLOOK_APPEND_ONLY_SQL:
        conn.execute(statement)
    conn.execute("ALTER TABLE trade_setups ADD COLUMN IF NOT EXISTS confidence_note text")
    conn.execute(
        "ALTER TABLE candles ADD COLUMN IF NOT EXISTS volume_freshness text NOT NULL DEFAULT 'LIVE'"
    )
    _indexes(conn)
    if has_timescale:
        _hypertable(conn, "ticks", "received_at", "1 day")
        _hypertable(conn, "candles", "open_time", "7 days")
        _policies(conn)
    else:
        conn.execute(
            "CREATE INDEX IF NOT EXISTS ix_ticks_inst_received_desc "
            "ON ticks (instrument_id, received_at DESC)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS ix_candles_inst_tf_open_desc "
            "ON candles (instrument_id, timeframe, open_time DESC)"
        )
    return has_timescale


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
        (
            "CREATE INDEX IF NOT EXISTS outlook_forecasts_lookup_idx "
            "ON outlook_forecasts (exchange, tradingsymbol, horizon, forecast_type, "
            "model_name, created_at_utc DESC)"
        ),
        (
            "CREATE INDEX IF NOT EXISTS outlook_forecasts_target_idx "
            "ON outlook_forecasts (target_time)"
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


def run_cli_migrations() -> int:
    """Apply schema migrations and restricted outlook_writer role using owner DATABASE_URL."""
    from urllib.parse import unquote, urlparse

    import psycopg
    from psycopg.rows import dict_row

    from app.config import Settings

    settings = Settings()
    parsed_ledger = urlparse(settings.outlook_ledger_database_url.strip())
    role_pw = settings.outlook_app_password or (
        unquote(parsed_ledger.password) if parsed_ledger.password else ""
    )
    with psycopg.connect(
        settings.database_url,
        autocommit=True,
        connect_timeout=5,
        row_factory=dict_row,
    ) as conn:
        has_ts = migrate(conn)
        if role_pw and role_pw != "change_me":
            ensure_outlook_restricted_role(
                conn,
                role_name=settings.outlook_ledger_role,
                role_password=role_pw,
            )
    role = settings.outlook_ledger_role
    print(f"Migrations complete (timescaledb={has_ts}, restricted_role={role})")
    return 0


if __name__ == "__main__":
    raise SystemExit(run_cli_migrations())
