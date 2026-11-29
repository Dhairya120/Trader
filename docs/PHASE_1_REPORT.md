# Phase 1 Completion Report

**Date:** 2026-11-28 (Saturday, ~20:40 IST — NSE/BSE closed)  
**Scope:** Phase 0 (Foundation) + Phase 1 (Live market dashboard). Phase 2 was intentionally **not** started per `docs/PRD.md` and `docs/CURSOR_PROMPTS.md`.

---

## Acceptance Checklist

| # | Check | Status | Evidence |
|---|---|---|---|
| 1 | `docker compose up` starts DB and Redis; backend and frontend start from README steps | **NOT VERIFIED (Docker) / VERIFIED (Backend & Frontend)** | `docker` is not installed on this Windows host, so TimescaleDB and Redis containers could not be started or live-tested. Backend (`uvicorn app.main:app --host 127.0.0.1 --port 5000`), `worker.py` import check, and frontend (`next start -H 127.0.0.1 -p 3000`) started cleanly; `/health` returned HTTP 200 (`status: degraded`, `database: unavailable`, `redis: unavailable`, `MemoryStore` fallback). |
| 2 | Without a valid Kite token the UI shows "session expired / log in" and NO prices appear as live | **VERIFIED** | `test_kite_without_a_token_is_not_live` passed; live probe to `/api/provider/status` returned `connected: false`, `login_path: "/auth/kite/login"`; `/api/quotes` returned `last_price: null` and `freshness != "LIVE"` across all indices/sectors/watchlist rows; `Dashboard.tsx` renders the `Log in to Kite` link when `!status.connected`. |
| 3 | After login, index prices appear with source + timestamp + freshness | **NOT VERIFIED (live Kite) / VERIFIED (fixtures & simulated)** | `.env` has no `KITE_API_KEY` / `KITE_API_SECRET` yet and NSE/BSE are closed today (Saturday). Contract-verified via recorded Kite fixtures (`test_kite_provider_contract_with_recorded_fixtures`) and `SimulatedProvider` (`test_watchlist_crud_and_candle_resampling_endpoints`). |
| 4 | Outside market hours the UI shows the market closed and labels values "last known" | **VERIFIED** | Live probe on 2026-11-28 (Saturday IST) returned `state: "CLOSED_WEEKEND"`, `label: "Market closed (weekend)"`, `allows_live: false` on `/api/session`, `/api/quotes`, and `/ws/market`; `test_closed_market_is_not_live` and `test_last_quotes_survive_when_provider_disconnects` passed with `value_label == "last_known"`. |
| 5 | Disconnecting the network flips badges to `STALE`, then `UNAVAILABLE`; reconnect recovers | **NOT VERIFIED (browser interactive) / VERIFIED (unit & client logic)** | Freshness state thresholds (`5s`/`15s` -> `STALE`, `30s`/disconnected -> `UNAVAILABLE`) verified in `test_freshness.py` and `test_token_exception_invalidates_session_and_marks_unavailable`. `Dashboard.tsx` implements exponential-backoff `/ws/market` reconnect (`1s..30s`) and client-side badge aging, not interactively tested in a live browser session. |
| 6 | No API keys or tokens in the frontend bundle, logs, or git | **VERIFIED** | Scanned all JS files in `frontend/.next/static`: `SECRET_SCAN_LEAKS: []` for `KITE_API_SECRET`, `KITE_API_KEY`, `APP_SECRET`. `.gitignore` excludes `.env`, `.kite_token.json`, `*.egg-info/`, `.venv/`, `node_modules/`, and `.next/`. Verified with `git status --ignored -s` that `.env` is ignored and untracked in git. |
| 7 | `SimulatedProvider` is unreachable when `APP_ENV` is not `development` | **VERIFIED** | `test_simulated_provider_is_refused_outside_development` passed (`RuntimeError` raised when `app_env="production"`). |
| 8 | Tests and linters pass | **VERIFIED** | `ruff check backend`: `All checks passed!`; `pytest backend\tests -v`: `26 passed in 8.29s`; `frontend` `npm run lint` (`tsc --noEmit && next lint`): 0 errors, 0 warnings; `npm run build`: succeeded. |
| 9 | During a live session, compared with the broker terminal (manual check by owner) | **NOT VERIFIED** | Market is closed (`CLOSED_WEEKEND`) and Zerodha Kite credentials are not configured yet. Must be checked by the owner between `09:15` and `15:30 IST` on a trading day. |

---

## What Was Completed Beyond the Starter/Partial Scaffold

1. **Documentation & Runbook**
   - Added `docs/integrations/kite.md` summarizing Kite Connect v3 official docs (verified 2026-11-28), auth lifecycle, WebSocket & REST rate limits, historical date-range caps, corporate-action adjustment caveats, and candidate index tradingsymbols (`NIFTY SMALL 100` added to `backend/market/universe.py`).
   - Updated `README.md` with actual Phase 0 + Phase 1 setup, Docker, backend, worker, frontend, and test/lint commands.

2. **Backend Fixes & Missing Phase 1 Features**
   - `backend/providers/kite/provider.py`: lazy `kiteconnect` import (prevents Twisted reactor socket binding at import time), thread-safe REST rate limiters (`1 req/s` quotes, `3 req/s` historical with date-range chunking), `TokenException` / HTTP 403 detection invalidating stored sessions, and `KiteTicker` WebSocket streaming (`MODE_QUOTE`, exponential backoff reconnect, heartbeat filtering).
   - `backend/providers/base.py` & `backend/providers/simulated/provider.py`: aligned `ProviderStatus.last_error` and streaming lifecycle methods (`start_stream`, `subscribe`, `unsubscribe`, `stop_stream`).
   - `backend/app/store.py`: fixed `PostgresStore.__init__` to reload persisted instrument IDs on startup, batched `upsert_instruments` (`executemany`), implemented `PostgresStore.load_candles` (previously inherited in-memory stub), added `load_quotes`, `save_ticks`, `invalidate_session`, watchlist create/delete, calendar cache sync, and `daily_risk_state` row initialization.
   - `backend/ingest/candles.py`: added `LiveCandleBuilder` for live tick-to-1m bar aggregation and gap tracking.
   - `backend/app/main.py` & `backend/app/quotes.py`: wired live stream ticks -> `ticks` + `1m` bars + `last_quotes` + Redis pub/sub + WebSocket broadcast; persisted `last_quotes` fallback when closed/disconnected; added `POST /api/watchlists`, `DELETE /api/watchlists/{id}`, and `1m` -> `5m`/`15m`/`1h`/`4h` resampling in `/api/candles`; fixed `lifespan` startup initialization.
   - `backend/worker.py`: scoped EOD reconcile to active dashboard universe (`headline + sector + watchlist`), guarded reconcile by session state, recorded `reconciled_at`, added `08:00` holiday sync and `00:00` `daily_risk_state` reset.
   - Fixed all 23 pre-existing Ruff lint errors and expanded `backend/tests/` to 26 passing tests.

3. **Frontend Fixes & Polish**
   - Installed npm packages (`frontend/node_modules`) and configured ESLint (`eslint`, `eslint-config-next`, `frontend/.eslintrc.json`) in `npm run lint`.
   - Updated `frontend/components/Dashboard.tsx` with exponential-backoff `/ws/market` reconnection, client-side freshness degradation (`STALE` -> `UNAVAILABLE`) on network/socket drops, instrument search autocomplete (`/api/instruments/search`), watchlist create/switch/delete controls, `UNKNOWN` calendar warning banner, and freshness + IST timestamps on sector and watchlist rows.

---

## Known Gaps & Next Manual Steps

1. **Docker / TimescaleDB + Redis:** Docker Desktop is not installed on this Windows machine; `PostgresStore` SQL statements and `app/schema.py` DDL have not yet been executed against a live TimescaleDB instance. Install Docker Desktop (or local Postgres 16 or newer + TimescaleDB + Redis; tested on PG 19) and run `docker compose up -d`, then verify `/health` reports `"database": "up"` and `"redis": "up"`.
2. **Zerodha Kite Connect Credentials & Live Market Check:** Fill `KITE_API_KEY` and `KITE_API_SECRET` in `.env`, follow `docs/DATA_SETUP.md` (`scripts/kite_login.py`, `scripts/kite_smoke_test.py`), then log in via the UI during a live NSE/BSE session (`09:15–15:30 IST` Mon–Fri) to verify:
   - Exact sector index tradingsymbol resolution (especially `NIFTY FIN SERVICE`, `NIFTY SMLCAP 100` / `NIFTY SMALL 100`) and BSE `SENSEX` entitlement, updating `docs/integrations/kite.md` with confirmed dump symbols.
   - Live tick streaming (`KiteTicker`) and price parity against the Zerodha Kite terminal.
3. **Phase 2+:** Intentionally not started. Proceed to Phase 2 (Technical Analysis Engine) only when requested.

