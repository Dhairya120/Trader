# Database schema

**Status:** Prompt 1 deliverable. DDL for Phase 0 to apply. Later phases add columns only through migrations.  
**Engine:** PostgreSQL 16 or newer (tested on 19; with TimescaleDB extension when available; plain PostgreSQL 16+ fallback skips hypertable/compression policies while preserving all tables, enums, indexes, and append-only ledger triggers).  
**Time:** every `timestamptz` is stored in UTC. The session calendar uses `Asia/Kolkata`.

Money and prices use `numeric`, never `float`.

---

## 1. Types

```sql
CREATE TYPE freshness_state AS ENUM
  ('LIVE', 'DELAYED', 'STALE', 'UNAVAILABLE', 'SIMULATED');

CREATE TYPE session_state AS ENUM
  ('CLOSED_WEEKEND', 'CLOSED_HOLIDAY', 'PRE_OPEN', 'OPEN',
   'POST_CLOSE', 'SPECIAL_SESSION', 'UNKNOWN');

CREATE TYPE source_tier AS ENUM
  ('official', 'reputable_publisher', 'social_unverified');

CREATE TYPE news_class AS ENUM ('FACT', 'RUMOUR');

CREATE TYPE setup_style AS ENUM ('intraday', 'swing');

CREATE TYPE setup_direction AS ENUM ('long', 'short');

CREATE TYPE setup_status AS ENUM ('actionable', 'NO_TRADE', 'locked_daily_loss');

CREATE TYPE paper_trade_status AS ENUM ('open', 'closed', 'cancelled');
```

## 2. Instruments

Identity is `(exchange, tradingsymbol)`, not `instrument_token`. Kite reuses tokens for expired derivatives. The token is updated every dump and is only a subscription key.

```sql
CREATE TABLE instruments (
  id                bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  exchange          text NOT NULL,
  tradingsymbol     text NOT NULL,
  name              text,
  instrument_token  bigint,
  exchange_token    text,
  instrument_type   text,
  segment           text,
  expiry            date,
  strike            numeric,
  tick_size         numeric,
  lot_size          integer,
  last_dump_on      date NOT NULL,
  is_active         boolean NOT NULL DEFAULT true,
  UNIQUE (exchange, tradingsymbol)
);

CREATE INDEX instruments_token_idx ON instruments (instrument_token);
CREATE INDEX instruments_symbol_search_idx
  ON instruments (tradingsymbol text_pattern_ops);
```

**Why.** Quotes, candles, and the watchlist point at `instruments.id`. A token change does not orphan history. `last_dump_on` plus `is_active` shows symbols that disappeared from the latest dump without deleting their candles.

## 3. Last quotes

Redis holds the hot copy. This table is the copy that survives a restart and is what the UI shows as last known after the close.

```sql
CREATE TABLE last_quotes (
  instrument_id       bigint PRIMARY KEY REFERENCES instruments (id),
  last_price          numeric,
  open                numeric,
  high                numeric,
  low                 numeric,
  prev_close          numeric,
  volume              numeric,
  change              numeric,
  change_pct          numeric,
  source              text NOT NULL,
  exchange_timestamp  timestamptz,
  received_at         timestamptz NOT NULL,
  freshness           freshness_state NOT NULL,
  updated_at          timestamptz NOT NULL DEFAULT now()
);
```

**Why.** Tick retention is a few days. Last known must not depend on it. `volume` stays null when the feed has no volume. Freshness here is the freshness at `received_at`; the API recomputes it on read so a row does not stay `LIVE` after the window passes.

## 4. Ticks

Hypertable. Short retention. Not the source for charts once the 1-minute bar exists.

```sql
CREATE TABLE ticks (
  received_at         timestamptz NOT NULL,
  instrument_id       bigint NOT NULL REFERENCES instruments (id),
  last_price          numeric NOT NULL,
  volume              numeric,
  source              text NOT NULL,
  exchange_timestamp  timestamptz,
  freshness           freshness_state NOT NULL
);

SELECT create_hypertable('ticks', 'received_at',
  chunk_time_interval => INTERVAL '1 day');

CREATE INDEX ticks_instrument_time_idx
  ON ticks (instrument_id, exchange_timestamp DESC);

ALTER TABLE ticks SET (
  timescaledb.compress,
  timescaledb.compress_segmentby = 'instrument_id',
  timescaledb.compress_orderby = 'received_at DESC'
);

SELECT add_compression_policy('ticks', INTERVAL '1 day');
SELECT add_retention_policy('ticks', INTERVAL '3 days');
```

**Why.** Ticks exist to rebuild a 1-minute bar after a crash and to debug latency. Three days covers a weekend plus the last session. They are not a market-data archive. No unique key: a feed can legally repeat a price.

## 5. Candles

One hypertable for every timeframe. The partition column is `open_time`, so the unique key includes it (Timescale requires that).

```sql
CREATE TABLE candles (
  instrument_id    bigint NOT NULL REFERENCES instruments (id),
  timeframe        text NOT NULL
    CHECK (timeframe IN
      ('1m','3m','5m','15m','30m','1h','4h','1d','1w','1mo')),
  open_time        timestamptz NOT NULL,
  open             numeric,
  high             numeric,
  low              numeric,
  close            numeric,
  volume           numeric,
  oi               numeric,
  is_gap           boolean NOT NULL DEFAULT false,
  has_gap          boolean NOT NULL DEFAULT false,
  source           text NOT NULL,
  adjustment_basis text NOT NULL DEFAULT 'unknown'
    CHECK (adjustment_basis IN ('unknown', 'raw', 'adjusted')),
  reconciled_at    timestamptz,
  PRIMARY KEY (instrument_id, timeframe, open_time)
);

SELECT create_hypertable('candles', 'open_time',
  chunk_time_interval => INTERVAL '7 days');

CREATE INDEX candles_lookup_idx
  ON candles (instrument_id, timeframe, open_time DESC);

ALTER TABLE candles SET (
  timescaledb.compress,
  timescaledb.compress_segmentby = 'instrument_id, timeframe',
  timescaledb.compress_orderby = 'open_time DESC'
);

SELECT add_compression_policy('candles', INTERVAL '14 days');
```

No retention policy on `candles`. 1-minute history is the PRD's base series for later backtests. Dropping it early would force a second backfill. Compression after 14 days is the space control. Revisit retention only if disk becomes a real constraint, and record that in a phase report.

`is_gap` marks a 1-minute bucket with no ticks and no historical bar. `has_gap` marks a resampled bar that swallowed such a minute. OHLC on a pure gap row is null. No carried-forward close.

`4h` rows are session buckets only: open 09:15 and 13:15 IST. The resampler is the only writer of `4h`. A generic `time_bucket('4 hours')` must not be used.

**Why one table.** Timeframe is part of the primary key, policies are shared, and the chart query is one shape. Continuous aggregates are not the source of truth: the 4-hour session split and the "do not interpolate gaps" rule live in tested Python, not in a clock-aligned view.

## 6. Market calendar

```sql
CREATE TABLE market_calendar (
  session_date   date PRIMARY KEY,
  state          session_state NOT NULL,
  open_at        timestamptz,
  close_at       timestamptz,
  name           text,
  source         text NOT NULL
    CHECK (source IN ('nse_calendar', 'yaml_override', 'weekend_rule', 'unknown')),
  loaded_at      timestamptz NOT NULL
);

CREATE TABLE holiday_fetch_state (
  id            smallint PRIMARY KEY DEFAULT 1 CHECK (id = 1),
  source_url    text,
  fetched_at    timestamptz,
  valid_until   timestamptz,
  last_error    text
);
```

**Why.** `market_calendar` is the cache the state machine reads. `yaml_override` wins over `nse_calendar` for the same date. Weekend rows can be generated by the clock rule and stored so the API has one lookup. `open_at` / `close_at` are null for a full close. For `SPECIAL_SESSION` they are the Muhurat (or other) window from the yaml after the owner fills real times. `holiday_fetch_state` is a single row so the UI can say when the calendar was loaded and why it was not.

If `holiday_fetch_state.last_error` is set, `valid_until` is past, and `market_calendar` has no row for today, the API returns `UNKNOWN`. It does not insert a guessed `OPEN` row.

## 7. Watchlists

Single user. No account table in Phases 0–1.

```sql
CREATE TABLE watchlists (
  id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  name        text NOT NULL,
  created_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE watchlist_items (
  watchlist_id   bigint NOT NULL REFERENCES watchlists (id) ON DELETE CASCADE,
  instrument_id  bigint NOT NULL REFERENCES instruments (id),
  position       integer NOT NULL,
  added_at       timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (watchlist_id, instrument_id)
);
```

**Why.** Add and remove must survive a restart. `position` is the keyboard order. Instruments come from the dump, so a typed symbol that does not match is rejected rather than inserted as a fake row.

## 8. Provider sessions

The access token is ciphertext. The application encrypts with `APP_SECRET` before insert. Logs use `id` and `expires_at` only.

```sql
CREATE TABLE provider_sessions (
  id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  provider      text NOT NULL,
  user_id       text,
  access_token  bytea NOT NULL,
  created_at    timestamptz NOT NULL,
  expires_at    timestamptz NOT NULL,
  invalidated_at timestamptz
);

CREATE INDEX provider_sessions_active_idx
  ON provider_sessions (provider, expires_at DESC)
  WHERE invalidated_at IS NULL;
```

**Why.** The script file `.kite_token.json` is the pre-app tool. The running service needs a row it can expire at 06:00 IST without putting the token in the frontend or in log lines. `bytea` makes accidental text logging slightly harder; it is not a substitute for the encryption step. No plaintext secret column.

## 9. News (Phase 3)

```sql
CREATE TABLE news_items (
  id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  source         text NOT NULL,
  source_tier    source_tier NOT NULL,
  classification news_class NOT NULL,
  url            text NOT NULL,
  title          text NOT NULL,
  body           text,
  published_at   timestamptz NOT NULL,
  fetched_at     timestamptz NOT NULL,
  content_hash   text NOT NULL,
  UNIQUE (source, url)
);

CREATE INDEX news_items_published_idx ON news_items (published_at DESC);
CREATE INDEX news_items_hash_idx ON news_items (content_hash);
```

**Why.** `published_at` is the publisher's time, so the UI can show age and refuse to call an old item breaking. `content_hash` supports dedupe when the same story has two URLs. Body text is untrusted input to the LLM.

## 10. Indicator snapshots (Phase 2)

```sql
CREATE TABLE indicator_snapshots (
  instrument_id  bigint NOT NULL REFERENCES instruments (id),
  timeframe      text NOT NULL,
  as_of          timestamptz NOT NULL,
  name           text NOT NULL,
  params         jsonb NOT NULL,
  values         jsonb NOT NULL,
  source         text NOT NULL,
  freshness      freshness_state NOT NULL,
  PRIMARY KEY (instrument_id, timeframe, as_of, name, params)
);
```

**Why.** Explanations and later facts JSON cite stored indicator values. `params` (for example EMA length) is in the key so two settings do not overwrite each other. Insufficient history is a null value plus a reason field inside `values`, not a made-up number.

## 11. Risk config and daily lockout

```sql
CREATE TABLE risk_config (
  id                    smallint PRIMARY KEY DEFAULT 1 CHECK (id = 1),
  capital               numeric NOT NULL,
  risk_per_trade_pct    numeric NOT NULL,
  risk_per_trade_inr    numeric,
  max_daily_loss_inr    numeric NOT NULL,
  max_trades_per_day    integer NOT NULL,
  max_open_positions    integer NOT NULL,
  min_reward_risk       numeric NOT NULL,
  style                 setup_style NOT NULL,
  costs_verified_on     date,
  updated_at            timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE daily_risk_state (
  session_date          date PRIMARY KEY,
  realized_loss_inr     numeric NOT NULL DEFAULT 0,
  state                 text NOT NULL
    CHECK (state IN ('TRADING', 'LOCKED_DAILY_LOSS', 'LOCKED_MAX_TRADES')),
  locked_at             timestamptz,
  reason                text
);
```

**Why.** One config row, edited by the owner, not guessed by the model. `costs_verified_on` empty means the sizer refuses to run (see `docs/RISK_ARCHITECTURE.md`). The lockout row is per IST date. The worker inserts the next `TRADING` row at 00:00 IST. Nothing in the LLM path updates this table.

Phase 0 creates the tables. Phase 4 is the first writer of trading decisions into them. Seed values wait for the owner's answers in PRD §16.

## 12. Trade setups (Phase 4)

```sql
CREATE TABLE trade_setups (
  id                    bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  instrument_id         bigint NOT NULL REFERENCES instruments (id),
  style                 setup_style NOT NULL,
  setup_type            text NOT NULL,
  status                setup_status NOT NULL,
  no_trade_reason       text,
  direction             setup_direction,
  entry_low             numeric,
  entry_high            numeric,
  stop_loss             numeric,
  target_1              numeric,
  target_2              numeric,
  target_3              numeric,
  reward_risk           numeric,
  quantity              integer,
  max_loss_inr          numeric,
  holding_period        text,
  confidence_note       text,
  invalidation          text,
  facts                 jsonb NOT NULL,
  data_freshness        freshness_state NOT NULL,
  analysis_at           timestamptz NOT NULL,
  backtest_sample_size  integer,
  CHECK (
    (status = 'actionable' AND direction IS NOT NULL AND stop_loss IS NOT NULL)
    OR (status <> 'actionable')
  )
);

CREATE INDEX trade_setups_analysis_idx ON trade_setups (analysis_at DESC);
```

**Why.** Prices exist only when status is actionable, and only as outputs of the setup engine. `facts` keeps the inputs that justified the row. `confidence_note` is text from rules (sample size, regime), not an LLM probability. Below the configured minimum sample, callers store null sample stats and the UI shows `INSUFFICIENT DATA`.

## 13. Paper trades and journal (Phase 4)

```sql
CREATE TABLE paper_trades (
  id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  setup_id         bigint REFERENCES trade_setups (id),
  instrument_id    bigint NOT NULL REFERENCES instruments (id),
  status           paper_trade_status NOT NULL,
  direction        setup_direction NOT NULL,
  quantity         integer NOT NULL CHECK (quantity > 0),
  entry_price      numeric NOT NULL,
  exit_price       numeric,
  stop_loss        numeric NOT NULL,
  target           numeric,
  opened_at        timestamptz NOT NULL,
  closed_at        timestamptz,
  pnl_inr          numeric,
  charges_inr      numeric,
  price_source     text NOT NULL
);

CREATE TABLE journal_entries (
  id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  paper_trade_id   bigint REFERENCES paper_trades (id),
  session_date     date NOT NULL,
  instrument_id    bigint REFERENCES instruments (id),
  strategy         text,
  notes            text,
  market_conditions text,
  emotional_notes  text,
  created_at       timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX paper_trades_opened_idx ON paper_trades (opened_at DESC);
CREATE INDEX journal_entries_date_idx ON journal_entries (session_date DESC);
```

**Why.** Paper fills store `price_source` (the quote or candle id's source string) so a simulated fill cannot be mistaken for a Kite fill. No broker order id column, because no order is sent. Journal text is the owner's notes, separate from the numeric trade row.

## 14. Backtests (Phase 5)

```sql
CREATE TABLE backtest_runs (
  id                  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  strategy            text NOT NULL,
  params              jsonb NOT NULL,
  started_at          timestamptz NOT NULL,
  finished_at         timestamptz,
  sample_size         integer,
  win_rate            numeric,
  avg_win             numeric,
  avg_loss            numeric,
  profit_factor       numeric,
  max_drawdown        numeric,
  sharpe              numeric,
  net_profit          numeric,
  costs_verified_on   date,
  in_sample           boolean NOT NULL,
  notes               text NOT NULL DEFAULT ''
);
```

**Why.** A run with `sample_size` under the configured minimum must not be labelled profitable. That rule is in the application; the column is here so the report can show the sample. `in_sample` distinguishes walk-forward folds. `costs_verified_on` copies the date from the cost file used for that run.

## 15. Corporate actions

```sql
CREATE TABLE corporate_actions (
  id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  instrument_id   bigint NOT NULL REFERENCES instruments (id),
  action_type     text NOT NULL CHECK (action_type IN ('split', 'bonus', 'dividend')),
  ex_date         date NOT NULL,
  ratio_numerator numeric,
  ratio_denominator numeric,
  cash_amount     numeric,
  source          text NOT NULL,
  UNIQUE (instrument_id, action_type, ex_date)
);
```

**Why.** Backtests need an adjusted series. Until `candles.adjustment_basis` is `adjusted`, consumers treat prices as unverified. Empty table means "we do not have actions yet", not "there were none".

## 15b. Market Outlook append-only ledger (Stage 3, PostgreSQL 16+ / TimescaleDB)

```sql
CREATE TABLE IF NOT EXISTS outlook_forecasts (
  id                     bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  forecast_group_id      uuid NOT NULL,
  created_at_utc         timestamptz NOT NULL DEFAULT now(),
  instrument_id          bigint REFERENCES instruments (id),
  exchange               text NOT NULL,
  tradingsymbol          text NOT NULL,
  horizon                text NOT NULL CHECK (horizon IN ('pre_market', 'intraday', 'next_session')),
  forecast_type          text NOT NULL DEFAULT 'direction' CHECK (forecast_type IN ('direction', 'volatility')),
  model_name             text NOT NULL,
  model_role             text NOT NULL CHECK (model_role IN ('shadow', 'baseline', 'active')),
  decision_time          timestamptz NOT NULL,
  target_time            timestamptz NOT NULL,
  model_version          text NOT NULL,
  feature_snapshot       jsonb NOT NULL,
  feature_hash           text NOT NULL,
  feature_availability   jsonb NOT NULL,
  prob_up                numeric,
  prob_flat              numeric,
  prob_down              numeric,
  prob_intervals         jsonb,
  expected_range_pct     jsonb,
  vol_pred_abs_pct       numeric,
  vol_pred_hl_pct        numeric,
  news_tilt_snapshot     jsonb NOT NULL DEFAULT '{}'::jsonb,
  gating_flags           jsonb NOT NULL DEFAULT '{}'::jsonb,
  bias_label             text NOT NULL,
  no_call_reason         text,
  data_freshness         freshness_state NOT NULL,
  is_simulated           boolean NOT NULL DEFAULT false,
  shadow_mode            boolean NOT NULL DEFAULT true,
  UNIQUE (forecast_group_id, model_name, forecast_type)
);

CREATE OR REPLACE FUNCTION prevent_outlook_forecast_mutation()
RETURNS trigger AS $$
BEGIN
  RAISE EXCEPTION 'outlook_forecasts is append-only; % is forbidden', TG_OP;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS outlook_forecasts_immutable ON outlook_forecasts;
CREATE TRIGGER outlook_forecasts_immutable
  BEFORE UPDATE OR DELETE ON outlook_forecasts
  FOR EACH ROW EXECUTE FUNCTION prevent_outlook_forecast_mutation();

DROP TRIGGER IF EXISTS outlook_forecasts_no_truncate ON outlook_forecasts;
CREATE TRIGGER outlook_forecasts_no_truncate
  BEFORE TRUNCATE ON outlook_forecasts
  FOR EACH STATEMENT EXECUTE FUNCTION prevent_outlook_forecast_mutation();

CREATE TABLE IF NOT EXISTS outlook_outcomes (
  forecast_id              bigint PRIMARY KEY REFERENCES outlook_forecasts (id),
  resolved_at              timestamptz NOT NULL DEFAULT now(),
  entry_price              numeric NOT NULL,
  exit_price               numeric NOT NULL,
  high_price               numeric,
  low_price                numeric,
  realised_return_pct      numeric NOT NULL,
  realised_class           text NOT NULL CHECK (realised_class IN ('UP', 'FLAT', 'DOWN')),
  realised_abs_return_pct  numeric NOT NULL,
  realised_hl_range_pct    numeric,
  source                   text NOT NULL,
  is_simulated             boolean NOT NULL DEFAULT false
);

CREATE OR REPLACE FUNCTION prevent_outlook_outcomes_truncate()
RETURNS trigger AS $$
BEGIN
  RAISE EXCEPTION 'outlook_outcomes cannot be truncated (% is forbidden)', TG_OP;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS outlook_outcomes_no_truncate ON outlook_outcomes;
CREATE TRIGGER outlook_outcomes_no_truncate
  BEFORE TRUNCATE ON outlook_outcomes
  FOR EACH STATEMENT EXECUTE FUNCTION prevent_outlook_outcomes_truncate();

-- Restricted non-owner runtime role (INSERT / SELECT only on ledger tables)
REVOKE ALL ON outlook_forecasts, outlook_outcomes FROM PUBLIC, outlook_writer;
GRANT SELECT, INSERT ON TABLE outlook_forecasts, outlook_outcomes TO outlook_writer;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO outlook_writer;
```

**Why.** Every direction decision logs three sibling rows under one `forecast_group_id`: the shadow direction model (`multinomial_logistic`) plus `climatology` and `smoothed_persistence` baselines, so forward resolution in `outlook_outcomes` compares like with like. Statement-level `BEFORE TRUNCATE` guards complement the row-level `BEFORE UPDATE OR DELETE` trigger (because PostgreSQL row triggers do not fire on `TRUNCATE`), and the non-owner `outlook_writer` role restricts runtime database connections to `INSERT`/`SELECT` only on the ledger tables (`NO MemoryStore` fallback). **Runtime vs Migration Rule:** The Market Outlook ledger runtime uses **only** `outlook_writer` (`OUTLOOK_LEDGER_DATABASE_URL`, enforced at startup without `SUPERUSER`/`CREATEDB`/`CREATEROLE` or `UPDATE`/`DELETE`/`TRUNCATE` privileges), whereas table-owner credentials (`DATABASE_URL` / `trader`) are for schema migrations (`python -m app.schema`) and isolated verification only.

## 16. What is deliberately absent

- No `orders` table and no broker order id.
- No users table in Phases 0–1. Remote auth, when it exists, adds one before any non-localhost bind.
- No float price columns.
- No unique key on `instrument_token`.
