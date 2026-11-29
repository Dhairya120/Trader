# Roadmap

**Status:** Prompt 1. Confirms the PRD phases. Does not add a phase and does not pull later work forward.  
**Source:** `docs/PRD.md` §5, with the acceptance detail from `docs/CURSOR_PROMPTS.md` Prompt 2.

No change to phase boundaries. Two clarifications, both inside work the PRD already assigns:

- The resampler built in Phase 1 understands the 09:15 IST anchor and the special 4-hour session split, and tests cover them. The Phase 1 chart still offers only 1m, 5m, 15m, 1h, and D.
- Week and month bars are stored as aggregations of daily bars when those charts arrive (Phase 2). The `candles` table can hold `1w` and `1mo` from Phase 0 so the schema does not migrate just to add a label.

---

## Phase 0 — Foundation

Repo scaffold, Compose, environment template, lint and test tooling, architecture docs.

**In scope**

- Monorepo folders from `docs/ARCHITECTURE.md`.
- `docker-compose.yml`: TimescaleDB (PostgreSQL 16 or newer; tested on 19) and Redis 7, published on `127.0.0.1` only.
- Apply `docs/SCHEMA.md`.
- `.env.example` brought in line with the architecture (`APP_SECRET`, `DATA_PROVIDER`, existing Kite and database keys). No real secrets.
- `.gitignore` already covers `.env` and `.kite_token.json`; keep it that way.
- Backend and frontend processes start and serve a health route and a page that shows the disclaimer.
- Ruff, pytest, ESLint, TypeScript `strict`.

**Out of scope**

Kite calls, charts, watchlist behaviour, indicators, AI.

**Done when**

- `docker compose up` starts the database and Redis.
- Backend and frontend start using the README steps.
- `lint` and `test` pass.
- Nothing in this phase needs a Kite login.

## Phase 1 — Live market dashboard

**In scope**

- `MarketDataProvider`, `KiteProvider`, and `SimulatedProvider` (development only, watermark, unreachable otherwise).
- In-app login on port 5000: `/auth/kite/login` → `/callback` → encrypted row in `provider_sessions`, expiry next 06:00 IST. No 2FA automation.
- Instrument sync from the dump. Index tokens resolved by symbol, including the sector set, with the actual tradingsymbols written into `docs/integrations/kite.md`.
- Ticks to Redis (cache and pub/sub) to the browser WebSocket. Freshness on every quote.
- 1-minute builder, historical backfill, resample to 5m, 15m, and 1h. Daily bars from daily history. Gap rows, no interpolation. 4-hour function tested, not shown in the chart yet.
- Session state machine and holiday calendar (`config/market_holidays.yaml` override). `UNKNOWN` if the calendar cannot be loaded.
- Watchlist create, add, remove, persisted.
- UI: top bar, index cards, sector strip, watchlist, candlestick chart (1m / 5m / 15m / 1h / D, volume, zoom, scroll, crosshair, line/candle). Dark terminal, responsive.
- Tests: session boundaries (weekend, holiday, 09:00, 09:15, 15:30), candle builder and resampling, freshness transitions, provider contract tests on fixtures labelled as fixtures.
- Re-read Kite's official docs and save `docs/integrations/kite.md` with URLs and the date.

**Out of scope**

Indicators beyond what a candle needs, news, LLM calls, risk sizing, paper trades, options, alerts, drawing tools.

**Done when** each line is marked VERIFIED, NOT VERIFIED, or FAILED with evidence in `docs/PHASE_1_REPORT.md`:

- `docker compose up` starts the database and Redis; backend and frontend start from the README.
- With no valid Kite token the UI shows "session expired / log in" and no price is badged live.
- After login, index prices show source, timestamp, and freshness.
- Outside market hours the UI shows the market closed and labels values last known.
- Disconnecting the network moves badges to `STALE`, then `UNAVAILABLE`; reconnect recovers.
- No API key or token in the frontend bundle, logs, or git.
- `SimulatedProvider` is unreachable when `APP_ENV` is not `development`.
- Tests pass.
- During a live session, prices match the broker terminal. That row is the owner's manual check. If the market is closed when the phase is built, the report says NOT VERIFIED for this row.

## Phase 2 — Technical analysis

PRD §6. In-house indicators with unit tests against reference values. Trend and structure, support and resistance, breakouts, volume and volatility. Breadth and movers from the subscribed universe once a constituent list source exists; until then those panels show `UNAVAILABLE`. Pre-market and closing report skeletons. Chart timeframes expand toward 3m, 30m, 4h, W, M. No LLM-written levels.

## Phase 3 — News and AI summary

Official and permitted RSS first. Dedupe, source tier, fact vs rumour, age. LLM only through `LLMClient`, facts JSON in, schema JSON out, numeric guard. Provider and model come from the environment after the owner answers PRD §16. Missing or stale inputs are stated, not filled.

## Phase 4 — Risk, setups, paper trading, journal

Blocked on the owner's numbers: capital, risk per trade, max daily loss, max trades per day, and the open question of realized vs mark-to-market daily loss. Engine as in `docs/RISK_ARCHITECTURE.md`. Charge rates stay empty until `docs/integrations/costs.md` cites the current official schedules. Setups emit `NO_TRADE` when rules fail. Paper blotter uses real prices and sends no orders. Stops are never widened. Size is never increased because the last trade lost. Daily loss lock stops new actionable setups.

## Phase 5 — Backtests and empirical scenarios

No look-ahead, costs on, walk-forward. Probabilities are historical frequencies with a minimum sample. Below it, `INSUFFICIENT DATA`. Adjustment basis must be known before a result is treated as split-adjusted.

## Phase 6 — Options and fundamentals

Option chain from the dump plus quotes, after a fresh check of Kite's current docs. Greeks only if the formula inputs are real and the output is labelled as computed, or via a new licensed provider. Fundamentals only after a source and a licence. High open interest is not drawn as guaranteed support.

## Phase 7 — Alerts, journal analytics, drawing tools

Lightweight Charts primitives for trendline and Fibonacci. Alerts. Journal stats. Still one user, still no live orders.

---

## Before Phase 0 code

Prompt 1 stops for review. Phase 0 code starts only after these documents are accepted.

`docs/DATA_SETUP.md` is still a manual step. Architecture does not need a Kite session. Phase 1's live-session checklist does. The smoke test should pass, or its gaps should be written down, before that checklist is called VERIFIED.

## Suggested build order inside Phase 0 + Phase 1

Small commits, after review:

1. Phase 0 scaffold, Compose, schema, empty health page, tooling.
2. Provider interface, Kite session, instrument sync.
3. Quotes and freshness, then the WebSocket fan-out.
4. Candles, resample, session calendar.
5. Watchlist and the terminal UI.
6. `docs/PHASE_1_REPORT.md` and stop. Phase 2 waits for a new request.
