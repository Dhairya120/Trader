# Cursor kickoff prompts

Run these **in order**, in separate chats. Use **Plan mode** for Prompt 1 and Agent mode for Prompt 2. Do not skip Prompt 1.

Before you start: complete `docs/DATA_SETUP.md` through step 6 so you know your Kite account really returns data.

---

## Prompt 1 — Architecture only (no application code)

~~~
Read docs/PRD.md and everything in .cursor/rules/ first. We are NOT writing application code in this task.

Produce these documents, and nothing else:

1. docs/ARCHITECTURE.md
   - Component diagram (Mermaid) and the data flow: Kite Connect -> provider interface -> tick ingest -> Redis -> candle builder -> TimescaleDB -> indicator engine -> facts JSON -> AI layer -> API/WebSocket -> frontend.
   - Module boundaries and the folder structure for a monorepo (frontend/, backend/, config/, scripts/, docs/, docker-compose.yml).
   - How the risk engine is isolated from the LLM (what it consumes/produces, why the LLM can never touch prices).
   - Failure modes: token expiry at 6 AM IST, WebSocket drops, stale data, provider outage, holiday calendar unavailable. For each, the exact UI/behaviour.
2. docs/SCHEMA.md
   - TimescaleDB/PostgreSQL DDL for: instruments, ticks (short retention), candles (hypertable, per timeframe policy), market_sessions/holidays, watchlists, news_items, indicator_snapshots, trade_setups, paper_trades, journal_entries, risk_config, backtest_runs, corporate_actions, provider_sessions (token + expiry, no plaintext secrets in logs).
   - Indexes, retention and compression policies. Brief rationale per table.
3. docs/RISK_ARCHITECTURE.md
   - Pure-function design of the risk engine, config file layout for costs, daily-loss lockout state machine, and the test plan.
4. docs/PROVIDERS.md
   - Short comparison of Kite Connect vs TrueData vs Global Datafeeds vs NSE Data & Analytics for personal use. For every claim, cite the official page you read via @Web and the date. If you cannot verify something, write "unverified" instead of guessing. Kite facts in the PRD and rules are already verified; do not contradict them without a source.
5. docs/ROADMAP.md
   - Confirm or propose changes to the phases in the PRD, with acceptance criteria for Phase 0 and Phase 1.

Rules for this task:
- No application code, no dependency installs, no scaffolding.
- If the PRD is ambiguous or contradictory, list it under "Open questions" at the end of ARCHITECTURE.md instead of choosing silently.
- When finished, STOP and wait for my review. Summarise the 5 most important decisions you made.
~~~

---

## Prompt 2 — Phase 0 + Phase 1 (scaffold and live dashboard)

Use only after you have reviewed and approved the Prompt 1 documents.

~~~
Read docs/PRD.md, docs/ARCHITECTURE.md, docs/SCHEMA.md, and all rules in .cursor/rules/. Build Phase 0 and Phase 1 ONLY. Do not start Phase 2.

Reference implementation for Kite auth, instrument lookup, quotes, historical candles and WebSocket ticks: scripts/kite_login.py and scripts/kite_smoke_test.py. Re-check Kite's current official docs (@Web) and write notes to docs/integrations/kite.md with URLs and today's date.

Phase 0
- Monorepo scaffold per ARCHITECTURE.md; docker-compose.yml for TimescaleDB and Redis; .env.example (no real secrets); .gitignore covering .env and .kite_token.json; lint/format/test tooling; a README with run instructions.

Phase 1
1. Backend (Python, FastAPI):
   - MarketDataProvider interface; KiteProvider; SimulatedProvider (APP_ENV=development only, watermarked, clearly separated).
   - Daily Kite login flow in-app: /auth/kite/login -> redirect, callback exchanges request_token, stores access_token with expiry at next 6 AM IST. Expose provider/session status to the UI. Do not automate 2FA.
   - Instrument sync from Kite's dump (no hard-coded tokens). Resolve NIFTY 50, NIFTY BANK, SENSEX and the sector indices listed in the PRD.
   - Tick ingest -> Redis (latest tick cache + pub/sub) -> WebSocket fan-out to the browser. Freshness state per instrument.
   - 1-minute candle builder from ticks, plus historical backfill; resampling for 5m/15m/1h; daily from daily history.
   - Market session state machine + holiday calendar (+ config/market_holidays.yaml override). UNKNOWN if the calendar can't be loaded.
   - Watchlist CRUD (persisted in the database).
2. Frontend (Next.js, TypeScript, Tailwind, Lightweight Charts):
   - Top bar: market session state, IST clock, data/session status, disclaimer.
   - Index cards: LTP, change, % change, open, high, low, prev close, volume if available, freshness badge.
   - Sector index strip.
   - Watchlist panel with add/remove NSE/BSE symbols and live prices.
   - Candlestick chart with 1m/5m/15m/1h/D, volume bars, zoom/scroll/crosshair, line/candle toggle.
   - Dark terminal theme, responsive, no secrets in the bundle.
3. Tests: session state machine (weekend, holiday, 09:00/09:15/15:30 boundaries), candle builder and resampling, freshness transitions, provider interface contract tests using clearly labelled fixtures.

Acceptance checklist (report each as VERIFIED, NOT VERIFIED, or FAILED with evidence):
- [ ] docker compose up starts DB and Redis; backend and frontend start from README steps.
- [ ] Without a valid Kite token the UI shows "session expired / log in" and NO prices appear as live.
- [ ] After login, index prices appear with source + timestamp + freshness.
- [ ] Outside market hours the UI shows the market closed and labels values "last known".
- [ ] Disconnecting the network flips badges to STALE, then UNAVAILABLE; reconnect recovers.
- [ ] No API keys or tokens in the frontend bundle, logs, or git.
- [ ] SimulatedProvider is unreachable when APP_ENV is not development.
- [ ] Tests pass.
- [ ] During a live session, compared with the broker terminal (manual check by me).

Rules:
- Work in small commits; stop and ask if anything in the PRD is ambiguous.
- If I run you while the market is closed, say which checks could not be verified instead of claiming success.
- End by writing docs/PHASE_1_REPORT.md (verified / not verified / known gaps) and STOP.
~~~
