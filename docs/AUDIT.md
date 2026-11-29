# Read-Only Codebase Audit (`docs/AUDIT.md`)

**Audit Date:** 2026-11-29 IST  
**Branch:** `feature/market-outlook` (post frozen-clock fix in Step 2)  
**Scope:** Verification of Phases 0–5 runtime code, tests, API/UI contracts, indicator math, backtester look-ahead safety, transaction cost schedule, and `STALE`/`UNAVAILABLE`/`SIMULATED` gating.

---

## Executive Summary

| Area | Status | Evidence & Notes |
|---|---|---|
| Backend lint (`ruff check backend`) | **VERIFIED** | `All checks passed!` |
| Frontend static lint (`tsc --noEmit && next lint`) | **VERIFIED** | Zero ESLint warnings/errors |
| Backend test suite (`pytest backend\tests -v`) | **VERIFIED** | **52 passed** across 9 test files after injecting clock into `create_app` (uncovered and fixed post-midnight `00:26 IST` failure in `test_provider.py`) |
| API / UI wiring | **VERIFIED (with 3 unexposed backend utility routes)** | Every dashboard panel maps cleanly; `/api/corporate-actions`, `/api/session`, and `/api/ai/facts` have no standalone UI form/trigger (see details below) |
| Indicators vs reference values | **PARTIAL (`sma`/`ema`/`vwap`/`rsi`-monotone VERIFIED; remaining 6 assert non-`None` only)** | Exact numeric reference checks exist for `sma`, `ema`, `session_vwap`, and monotone `rsi`; `bollinger`, `atr`, `macd`, `supertrend`, `adx`, `stoch_rsi` currently assert non-`None`/direction only (`test_indicators.py:101-110`) |
| Backtester zero look-ahead | **VERIFIED (with 1 minor wall-clock audit note)** | `run_backtest` feeds strictly `clean[:i + 1]` and fills at `clean[i + 1].open`; verified by spy prefix + future crash mutation test (`test_backtest_setups.py:153-207`) |
| `config/costs.yaml` sources | **VERIFIED** | Matches `docs/integrations/costs.md` (`https://zerodha.com/charges`, `https://zerodha.com/brokerage-calculator`, `verified_on: 2026-11-28`, 180-day expiry guard) |
| No setups/trades from `STALE`/`UNAVAILABLE`/`SIMULATED` | **VERIFIED** | `evaluate_setup`, `open_paper_trade`, and `size_position` all strictly reject `freshness != "LIVE"` |
| Live Kite / PostgreSQL / Redis runtime | **NOT VERIFIED** | No live Kite API key (`DATA_PROVIDER=kite` empty), Docker/Postgres/Redis not installed (`MemoryStore` fallback active) |

---

## 1. Tests Present and Passing

Command executed on 2026-11-29 IST: `backend\.venv\Scripts\python.exe -m pytest backend\tests -v` -> **`52 passed, 1 warning in 42.41s`** (`StarletteDeprecationWarning` from `fastapi.testclient`).

| Test File | Tests | Result | Audit Observations |
|---|---:|---|---|
| `backend/tests/test_session.py` | 6 | Passed | Covers weekends, weekdays without calendar (`UNKNOWN`), 2026 boundaries (`08:59:59`, `09:00:00`, `09:15:00`, `15:30:00`), unpublished Muhurat times (`UNKNOWN`), custom special window, naive datetime rejection |
| `backend/tests/test_candles.py` | 7 | Passed | Verifies 375 session minutes, missing minutes stay `is_gap=True`, `15:30` close handling, `09:15`-anchored `5m` and `4h` (`09:15–13:15`, `13:15–15:30`) splits, live candle builder |
| `backend/tests/test_freshness.py` | 5 | Passed | Verifies index (`5s/30s`) and equity (`15s/30s`) windows, closed market never `LIVE`, `SIMULATED` watermark classification, fixture labelling |
| `backend/tests/test_provider.py` | 10 | Passed | Verifies dev-only `SimulatedProvider`, missing Kite token behavior, next `06:00 IST` expiry, `_RecordedKiteSDK` contract, heartbeat ignore, `TokenException` invalidation, last-quote survival, frozen `00:26 IST` clock behavior, and strict non-wildcard CORS |
| `backend/tests/test_indicators.py` | 7 | Passed | Verifies structure detection (`HH/HL`), `1w`/`1mo` resampling, `UNAVAILABLE` breadth without >=2 equities, and indicator calculations (see Section 3 gap note) |
| `backend/tests/test_news_ai.py` | 4 | Passed | Verifies RSS XML parsing, HTML/injection stripping, `content_hash` dedupe, stale age tagging, `NumericGuardError` rejection + regeneration + withholding on repeated failure |
| `backend/tests/test_risk.py` | 4 | Passed | Verifies `costs.yaml` loading & 180-day staleness guard, table-driven sizing (`lot_size`, `zero_risk`, `stop_on_wrong_side`, `rr_below_min`, `data_not_live`, `liquidity_cap`), lockout & IST date reset, no stop-widening functions |
| `backend/tests/test_backtest_setups.py` | 5 | Passed | Verifies `NO_TRADE` on `SIMULATED`/`locked_daily_loss`, paper trade charge subtraction & 30-trade trust gate, zero look-ahead spy test, split adjustment, walk-forward, and scenarios insufficient-sample gate |
| `backend/tests/test_outlook.py` | 4 | Passed | Stage 2 verification: config/events calendar (`UNKNOWN` flags, EST/IST conversion), point-in-time feature hash invariance, purge/embargo gap & insufficient history disablement, calibration & flat threshold |

**Bug caught during audit (`test_provider.py`):** Running tests after midnight (`00:26 IST`) caught that `test_watchlist_crud_and_candle_resampling_endpoints` previously created bars at `datetime.now(IST).replace(hour=9, minute=15)` and called `/api/candles` without `to=`, causing `00:26 < 09:15` to return `[]`. Fixed in Step 2 via `clock` dependency injection on `create_app()` plus a dedicated `00:26 IST` regression test.

---

## 2. API & UI Wiring

Verified all FastAPI routes in `backend/app/main.py` against `frontend/components/Dashboard.tsx` and `frontend/components/Phase45Panels.tsx`:

- **Matched & wired:**
  - Core & live stream: `/health`, `/api/provider/status`, `/api/quotes`, `/ws/market`, `/auth/kite/login`, `/api/instruments/search`, `/api/watchlists` (`GET`/`POST`/`DELETE` + `/items`), `/api/candles`
  - Phase 2–3: `/api/analysis`, `/api/market/overview`, `/api/news`, `/api/news/refresh`, `/api/ai/summary`
  - Phase 4–5: `/api/risk/config` (`GET`/`PUT`), `/api/risk/state`, `/api/risk/size`, `/api/setups`, `/api/setups/evaluate`, `/api/paper/trades` (`GET`/`POST` + `/{id}/close`), `/api/journal` (`GET`/`POST`), `/api/backtests` (`GET` + `/run`), `/api/scenarios`
- **Backend-only endpoints without standalone UI controls (non-breaking):**
  - `GET /api/session`: frontend receives identical `session` state via `/api/quotes` and `/ws/market`.
  - `GET /api/ai/facts`: `Explain facts` calls `POST /api/ai/summary`, which returns `{..., facts}`.
  - `POST /api/corporate-actions`: tested via unit/API fixtures; UI displays any `adjustment_warning` returned by `/api/backtests/run`, while manual corporate-action entry is API-only for now.
- **CORS & Security:** FastAPI binds `127.0.0.1:5000`; `CORSMiddleware` restricts origins to explicit `settings.allowed_origins` (`127.0.0.1:3000`, `localhost:3000`, `[::1]:3000`, plus optional `CORS_ORIGINS`, rejecting `*`). No secrets appear in `frontend/` or git commits.

---

## 3. Indicators vs Reference Values (`backend/indicators/ta.py`)

- **VERIFIED against exact numeric expected values (`test_indicators.py:46-78`):**
  - `sma(vals, 3)` matches `[None, None, 12.0, 14.0, 16.0]`.
  - `ema(vals, 3)` matches `[None, None, 12.0, 14.0, 16.0]` (SMA seed + `2/(N+1)` multiplier).
  - `rsi(up, 14)` matches `None` on `< 15` bars and `100.0` on monotone increasing series.
  - `session_vwap` matches `(100*10 + 110*30)/40 = 107.5`, resets per IST date, and returns `None` when volume is `None`.
- **GAP (`PARTIAL` verification in `test_indicators.py:90-111`):**
  - `bollinger`, `atr`, `macd`, `supertrend`, `adx`, and `stoch_rsi` are verified only for non-`None` return type, expected bar warmup count (`insufficient data`), and bullish `supertrend` direction on a rising synthetic ramp—**not** yet compared numerically element-by-element against TA-Lib or independent worked tables.
  - Visual code inspection of `ta.py` confirms Wilder smoothing in `atr` (`ta.py:221-226`) and zero look-ahead indexing (`bars[0..idx]`), with `fibonacci_retracement` operating safely over trailing bars (`>= 5`).

---

## 4. Backtester Zero-Lookahead Audit (`backend/backtest/engine.py`)

- **VERIFIED:**
  - `run_backtest` (`backtest/engine.py:80-220`) passes strictly the slice `prefix = clean[:i + 1]` to `evaluator(prefix, strategy)`.
  - Pending signals generated at bar `i` execute strictly on bar `i + 1` at `bar_open` (`backtest/engine.py:101-115`), never `clean[i].close`.
  - Intraday/open exit checks (`backtest/engine.py:150-163`) evaluate stop-loss conservatively before target on the same bar.
  - Regression test `test_no_lookahead_future_bar_cannot_alter_signal` (`test_backtest_setups.py:153-207`) replaces bar `N+1` with a crash (`10, 11, 5, 6`) and verifies exact identical prefix observations and entry fill at `bars_a[30].open`.
- **Minor wall-clock note (`backtest/engine.py:131`):** `SizeRequest(..., as_of_date=date.today())` checks `costs.is_verified` against system date rather than the simulated bar date; safe within 180 days of `2026-11-28`, will reject historical runs with `costs_unverified` once `date.today()` passes `2026-11-28 + 180d` unless `costs.yaml` is refreshed.

---

## 5. Transaction Cost Schedule (`config/costs.yaml` & `backend/risk/costs.py`)

- **VERIFIED (`costs.yaml:1-38`, `docs/integrations/costs.md:1-31`):**
  - Sources cited: `https://zerodha.com/charges` and `https://zerodha.com/brokerage-calculator`, `verified_on: "2026-11-28"`, `max_age_days: 180`.
  - Values verified against documented Zerodha equity schedule: Delivery brokerage `0%`, Intraday `min(0.03%, Rs 20/order)`; STT delivery `0.1%` buy+sell, intraday `0.025%` sell; NSE exchange txn `0.00297%`, BSE `0.00375%`; SEBI `0.0001%`; Stamp duty delivery `0.015%` buy, intraday `0.003%` buy; GST `18%` on brokerage + exchange txn + SEBI + DP; DP `Rs 13 + 18% GST` delivery sell.
  - Modeling assumptions clearly separated: `slippage.bps: 5`, `liquidity.max_fraction_of_avg_volume: 0.01`.
  - Unit verified by `test_costs_yaml_is_verified_and_loads_cleanly` (`test_risk.py:65-69`).

---

## 6. Gate Against `STALE`, `UNAVAILABLE`, and `SIMULATED` Data

- **Setup Engine (`backend/setups/engine.py:153-157`):** Strictly returns `NO_TRADE` unless `session_state in {"OPEN", "SPECIAL_SESSION"}` AND `freshness == "LIVE"`. Verified by `test_setup_returns_no_trade_on_lockout_and_non_live` (`freshness="SIMULATED"` -> `NO_TRADE`).
- **Paper Blotter (`backend/paper/blotter.py:69-70`):** Strictly raises `ValueError("Paper trading requires LIVE market prices...")` whenever `freshness != "LIVE"`.
- **Position Sizer (`backend/risk/sizer.py:69-70`):** Strictly returns `rejected_reason="data_not_live"` whenever `freshness != "LIVE"`. Verified in `test_risk.py:118-119` for both `"STALE"` and `"SIMULATED"`.
- **Server-side API enforcement (`backend/app/main.py:667-799`):** `/api/setups/evaluate` and `POST /api/paper/trades` recompute `freshness` server-side via `classify(...)` from the stored/live quote timestamp, session calendar, and provider connection status rather than trusting client flags (`POST /api/risk/size` alone lets the user supply interactive "what-if" freshness in the manual calculator widget).

