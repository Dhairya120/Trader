# Codebase Audit (`docs/AUDIT.md`)

**Audit Date:** 2026-11-29 IST  
**Branch:** `feature/pending-work` (Stage A audit closure from `feature/market-outlook`)  
**Scope:** Verification of Phases 0–5 & Outlook Stages 1–3 runtime code, tests, API/UI contracts for all 13 modules, indicator math, backtester look-ahead safety, transaction cost schedule, `STALE`/`UNAVAILABLE`/`SIMULATED` gating, and PostgreSQL 16 or newer (tested on 19) ledger/backup runtime.

---

## Executive Summary

| Area | Status | Evidence & Notes |
|---|---|---|
| Backend lint (`ruff check backend scripts`) | **VERIFIED** | `All checks passed!` |
| Frontend static check & build (`tsc --noEmit && next lint && next build`) | **VERIFIED** | Zero TypeScript/ESLint errors or warnings; production bundle compiled cleanly |
| Backend test suite (`pytest backend\tests -v`) | **VERIFIED** | **69 passed** across 9 test files (`test_session`, `test_candles`, `test_freshness`, `test_provider`, `test_indicators`, `test_news_ai`, `test_risk`, `test_backtest_setups`, `test_outlook`) |
| API / UI wiring (13 modules + reports) | **VERIFIED** | All 13 modules mapped API <-> UI below; `/api/corporate-actions` (`GET`/`POST` in `Phase45Panels.tsx`) and `/api/outlook/resolve` (`POST` button in `MarketOutlookPanel.tsx` Diagnostics) now wired in UI. `GET /api/session` and `GET /api/ai/facts` remain helper-only mirrors (see `docs/DEFERRED.md`). |
| Indicators vs reference values (`backend/indicators/ta.py`) | **VERIFIED** | Resolved Stage A closure (previously `PARTIAL`): `test_indicators.py` now asserts exact worked numeric values for `sma`, `ema`, `rsi`, `session_vwap`, `bollinger`, `atr`, `macd`, `supertrend`, `adx`, and `stoch_rsi`. |
| Backtester zero look-ahead (`backend/backtest/engine.py`) | **VERIFIED** | `run_backtest` feeds strictly `clean[:i + 1]` and fills at `clean[i + 1].open`; wall-clock note closed via injected `as_of_date` parameter passed from `_now(app).astimezone(IST).date()` (`test_backtest_as_of_date_respects_cost_expiry_without_wall_clock`). |
| `config/costs.yaml` sources | **VERIFIED** | Matches `docs/integrations/costs.md` (`https://zerodha.com/charges`, `https://zerodha.com/brokerage-calculator`, `verified_on: 2026-11-28`, 180-day expiry guard) |
| No setups/trades from `STALE`/`UNAVAILABLE`/`SIMULATED` | **VERIFIED** | `evaluate_setup`, `open_paper_trade`, and `size_position` all strictly reject `freshness != "LIVE"` |
| PostgreSQL 16 or newer (tested on 19) ledger & backup/restore | **VERIFIED** | `8/8` checks passing in `scripts/verify_outlook_postgres.py` (throwaway `market_verify` DB, restricted `outlook_writer` role, immutable triggers/guards); `scripts/db_backup_restore.py verify` proves `pg_dump`/`pg_restore` into throwaway `market_backup_verify` DB (`20` tables, `3` triggers intact). |
| Live market data provider (Groww) & Redis runtime | **NOT VERIFIED** | Deferred to `docs/DEFERRED.md` per `.agents/rules/50-keys-policy.md`: no paid Groww key yet; live LLM keys optional (`"LLM not configured"` when absent); Redis not running locally on Windows. |

---

## 1. Tests Present and Passing (`69 passed`)

| Test File | Tests | Scope Verified |
|---|---:|---|
| `backend/tests/test_session.py` | 6 | Weekends, `UNKNOWN` without calendar, 2026 boundaries (`08:59:59`, `09:00:00`, `09:15:00`, `15:30:00`), unpublished Muhurat `UNKNOWN`, special session window, naive datetime rejection |
| `backend/tests/test_candles.py` | 7 | 375 session minutes, missing minutes stay `is_gap=True`, `15:30` close, `09:15`-anchored `5m` and `4h` splits, live candle builder |
| `backend/tests/test_freshness.py` | 5 | Index (`5s/30s`) and equity (`15s/30s`) windows, closed market never `LIVE`, `SIMULATED` watermark, fixture labelling |
| `backend/tests/test_provider.py` | 10 | Dev-only `SimulatedProvider`, missing Kite token behavior, `06:00 IST` expiry, `_RecordedKiteSDK` contract, heartbeat ignore, `TokenException` invalidation, last-quote survival, frozen `00:26 IST` clock, strict non-wildcard CORS |
| `backend/tests/test_indicators.py` | 8 | Exact worked mathematical assertions for `sma`, `ema`, `rsi`, `session_vwap`, `bollinger`, `atr`, `macd`, `supertrend`, `adx`, `stoch_rsi`; structure `HH/HL`; `1w`/`1mo` resample; `UNAVAILABLE` breadth |
| `backend/tests/test_news_ai.py` | 4 | RSS XML parsing, HTML/injection stripping, `content_hash` dedupe, stale age tagging, `NumericGuardError` rejection + regeneration + withholding |
| `backend/tests/test_risk.py` | 4 | `costs.yaml` loading & 180-day staleness guard, table-driven sizing edge cases, lockout & IST date reset, no stop-widening functions |
| `backend/tests/test_backtest_setups.py` | 6 | `NO_TRADE` on `SIMULATED`/`locked_daily_loss`, paper trade charge subtraction & 30-trade gate, zero look-ahead spy test, split adjustment, walk-forward, scenarios insufficient-sample gate, `GET`/`POST /api/corporate-actions`, injected `as_of_date` cost-expiry test |
| `backend/tests/test_outlook.py` | 19 | Stage 1–3 Outlook suite: point-in-time isolation, purge/embargo walk-forward, calibration, Stage 2b volatility baseline checks, raw ATR default, Postgres-only append-only ledger & `INSERT`/`SELECT`-only `outlook_writer` enforcement, gating (`EVENT_RISK`, `CONFLICTING`), India VIX provider interface, outcome resolver, scorecard |

---

## 2. Module-by-Module API & UI Wiring Audit

| Module | Backend Module(s) | API Route(s) | UI Component(s) | Status | Notes |
|---|---|---|---|---|---|
| `session` | `backend/market/session.py`, `holidays.py` | `GET /api/session`, `GET /api/quotes`, `WS /ws/market` | `Dashboard.tsx` | **VERIFIED** | UI renders live session badge, detail, and `UNKNOWN` warning banner from `/api/quotes` & WS snapshots (`/api/session` is a direct helper mirror). |
| `breadth` | `backend/market/breadth.py` | `GET /api/market/overview` | `Dashboard.tsx` | **VERIFIED** | Market Overview renders A/D breadth, sector rankings, and `UNAVAILABLE` panels for FII/DII & global cues (`external_unavailable_panels`). |
| `candles/resample` | `backend/ingest/candles.py`, `resample.py` | `GET /api/candles` | `Dashboard.tsx`, `PriceChart.tsx` | **VERIFIED** | Timeframe toggles (`1m`..`1mo`) load resampled bars into `PriceChart`. |
| `ta` | `backend/indicators/ta.py` | `GET /api/analysis` | `Dashboard.tsx`, `PriceChart.tsx` | **VERIFIED** | Indicator values & EMA/VWAP/BB overlays plotted & listed in Technical Analysis panel. |
| `structure` | `backend/indicators/structure.py` | `GET /api/analysis` | `Dashboard.tsx`, `PriceChart.tsx` | **VERIFIED** | Trend, HH/HL label, volume/volatility status, and S/R price lines rendered cleanly. |
| `news` (+ `ai`) | `backend/news/*`, `backend/ai/*` | `GET /api/news`, `POST /api/news/refresh`, `GET /api/ai/facts`, `POST /api/ai/summary` | `Dashboard.tsx` | **VERIFIED** | News panel displays freshness/stale age and refreshes RSS feeds; AI summary panel calls `POST /api/ai/summary` (`/api/ai/facts` is helper mirror). |
| `setups` | `backend/setups/engine.py` | `GET /api/setups`, `POST /api/setups/evaluate` | `Phase45Panels.tsx`, `PriceChart.tsx` | **VERIFIED** | Setup evaluation panel evaluates rule types and plots selected setup lines on `PriceChart`. |
| `risk` | `backend/risk/*` | `GET/PUT /api/risk/config`, `GET /api/risk/state`, `POST /api/risk/size` | `Phase45Panels.tsx` | **VERIFIED** | Risk config form, daily lockout badge, and manual position sizer all wired cleanly. |
| `paper` | `backend/paper/blotter.py` | `GET/POST /api/paper/trades`, `POST /api/paper/trades/{id}/close` | `Phase45Panels.tsx` | **VERIFIED** | Open/close paper trades and view 30-trade trust statistics (`requires LIVE prices`). |
| `journal` | `backend/paper/journal.py` | `GET/POST /api/journal` | `Phase45Panels.tsx` | **VERIFIED** | Trade journal logging & behavioral analytics counters wired in `Phase45Panels.tsx`. |
| `backtest` | `backend/backtest/engine.py`, `adjustments.py` | `GET /api/backtests`, `POST /api/backtests/run`, `GET/POST /api/corporate-actions` | `Phase45Panels.tsx` | **VERIFIED** | Walk-forward runner (`adjustment_warning` visible) plus inline Corporate Actions form & list added in Stage A. |
| `scenarios` | `backend/backtest/scenarios.py` | `GET /api/scenarios` | `Phase45Panels.tsx` | **VERIFIED** | Fetches scenario distribution for selected symbol/timeframe with explicit `INSUFFICIENT DATA` badges. |
| `outlook` | `backend/outlook/*` | `GET /api/outlook/latest`, `POST /api/outlook/refresh`, `GET /api/outlook/diagnostics`, `GET /api/outlook/scorecard`, `POST /api/outlook/resolve` | `MarketOutlookPanel.tsx` | **VERIFIED** | Main view enforces context-only (`NO_PROVEN_EDGE`, no probs); hidden Diagnostics panel exposes shadow/baseline probs, HAR shadow vol, forward scorecard, and `"Resolve Due"` button (`POST /api/outlook/resolve`). |
| `reports` *(extra)* | `backend/reports/skeletons.py` | `GET /api/market/overview` (`reports.pre_market`, `reports.closing`) | `Dashboard.tsx` | **VERIFIED (skeletons)** | Rendered via Market Overview tabs; automated IST schedule execution & archive diagnostics arrive in Stage D (`docs/DEFERRED.md`). |

**CORS & Security:** FastAPI binds `127.0.0.1:5000`; `CORSMiddleware` restricts origins to explicit `settings.allowed_origins` (`127.0.0.1:3000`, `localhost:3000`, `[::1]:3000`, plus optional `CORS_ORIGINS`, rejecting `*`). `.env`, `.kite_token.json`, and `backups/` are gitignored and absent from frontend bundles and commits.

---

## 3. Indicators vs Reference Values (`backend/indicators/ta.py`)

- **VERIFIED (`test_indicators.py`):**
  - `sma`, `ema`, `rsi`, `session_vwap`: exact arithmetic references verified (`test_sma_and_ema_reference_values`, `test_rsi_monotone_and_insufficient_history`, `test_session_vwap_resets_per_ist_day_and_rejects_missing_volume`).
  - `bollinger`, `atr`, `macd`, `supertrend`, `adx`, `stoch_rsi`: worked numeric reference tests added in Stage A (`test_remaining_indicators_exact_reference_values`) checking exact band widths, Wilder ATR/DM/DX smoothing chains, EMA MACD histogram math, Supertrend ratcheting/flip, and StochRSI `%K`/`%D` calculations within `1e-9`.

---

## 4. Backtester Zero-Lookahead Audit (`backend/backtest/engine.py`)

- **VERIFIED:**
  - `run_backtest` feeds strictly `clean[:i + 1]` and executes pending signals at `clean[i + 1].open` (`test_no_lookahead_future_bar_cannot_alter_signal`).
  - `SizeRequest(..., as_of_date=...)` now receives an explicit `as_of_date: date | None = None` passed from `main.py` (`now.astimezone(IST).date()`) and tested deterministically in `test_backtest_as_of_date_respects_cost_expiry_without_wall_clock` (`2026-11-29` executes vs `2028-01-01` rejects as expired), removing wall-clock `date.today()` coupling.

---

## 5. Transaction Cost Schedule & Safety Gating

- **Transaction Costs (`config/costs.yaml`, `backend/risk/costs.py`):** **VERIFIED** (`verified_on: "2026-11-28"`, `max_age_days: 180`, Zerodha schedule URLs cited in `docs/integrations/costs.md`).
- **Freshness & Simulated Gating:** **VERIFIED** — `evaluate_setup`, `open_paper_trade`, and `size_position` all strictly enforce `freshness == "LIVE"`.

---

## 6. PostgreSQL 16 or Newer (Tested on 19) Ledger & Backup Verification

- **Schema & Role Isolation:** **VERIFIED** on live local PostgreSQL `19.0` (`scripts/verify_outlook_postgres.py` passes **8/8** checks inside throwaway `market_verify` DB; app runtime connects exclusively as non-owner `outlook_writer` with `INSERT`/`SELECT`-only privileges; `UPDATE`/`DELETE`/`TRUNCATE` blocked for `outlook_writer` and `TRUNCATE` trigger-blocked for owner).
- **Backup & Restore:** **VERIFIED** via `scripts/db_backup_restore.py verify` (`pg_dump` custom archive into gitignored `backups/` -> `pg_restore` into throwaway `market_backup_verify` DB -> `20` tables, matching row counts, and all `3` ledger triggers verified, then throwaway DB dropped cleanly).
- **Deferred Live Dependencies:** Paid Groww data provider, live market hours verification, optional Gemini/Groq LLM keys, and Redis runtime remain tracked in [DEFERRED.md](DEFERRED.md) as **NOT VERIFIED**.
