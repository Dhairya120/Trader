# Phase 4 Completion Report

**Date:** 2026-11-28  
**Scope:** Deterministic risk engine, verified statutory/brokerage costs, rule-based intraday & swing setups (`NO TRADE` gate), paper trading blotter, and trading journal analytics (`docs/PRD.md` §7, §9, §12; `docs/RISK_ARCHITECTURE.md`).

---

## Owner Risk Settings Applied

- **Capital:** `₹1,00,000`
- **Risk per trade:** `1%` (`₹1,000` cap)
- **Max daily loss:** `2%` (`₹2,000`), measured on **realized paper P&L only**
- **Max trades per day:** `3`, **Min R:R:** `1.5`, **Preferred style:** both intraday & swing

---

## Verified

- **Official Charge Schedule (`docs/integrations/costs.md` & `config/costs.yaml`):**
  - Verified against `https://zerodha.com/charges` on `2026-11-28` (`verified_on: "2026-11-28"`, `max_age_days: 180`).
  - Covers brokerage, NSE (`0.00297%`) & BSE (`0.00375%`) exchange transaction fees, STT, SEBI (`0.0001%`), Stamp Duty, GST (`18%`), DP sell charge (`₹13 + GST`), plus explicit slippage (`5 bps`) and liquidity cap (`0.01`).
- **Pure Risk Engine (`backend/risk/`):**
  - Zero LLM, HTTP, or DB imports inside `backend/risk/`.
  - Verified every table-driven & property test case from `docs/RISK_ARCHITECTURE.md` §7 in `backend/tests/test_risk.py` (exact `Decimal` lot sizing, stop-on-wrong-side, zero-risk, tiny prices, missing/stale `costs_unverified`, `rr_below_min`, `data_not_live` on `STALE`/`SIMULATED`, `liquidity_cap`, daily-loss & max-trades lockout remaining locked even if limits increase mid-day until IST date changes, and no stop-widening path).
- **Deterministic Setups (`backend/setups/engine.py`):**
  - Implements intraday (`opening_range_breakout`, `first_15m_range`, `vwap_breakout`, `sr_breakout`, `trend_continuation`, `pullback`, `momentum`, `volume_breakout`, `reversal`, `gap_up_down`) and swing (`1 day`, `2-3 days`, `1 week`, `2 weeks`, `1 month`) setups.
  - Refuses actionable setups during closed/pre-open/unknown sessions, non-`LIVE` data (`SIMULATED`, `STALE`, `UNAVAILABLE`), or active daily lockout, emitting explicit `NO_TRADE` reasons.
  - Draws Entry / Stop / T1 lines on `PriceChart.tsx` when an actionable setup is active.
- **Paper Trading & Journal (`backend/paper/`):**
  - Zero live order calls anywhere; records `price_source`, deducts verified statutory charges on close, updates `daily_risk_state`, enforces the `30`-trade `"TRUSTED"` gate (`compute_paper_stats`), and computes journal analytics (`overtrading_days`, `poor_rr_trades`, `stop_violations`, `best_strategies`, `monthly_pnl`).
- **Tests, Lint, Build & Live Probe:**
  - `ruff check backend`: `All checks passed!`
  - `pytest backend\tests -v`: `46 passed in 15.64s`
  - `frontend` `npm run lint` + `npm run build` + `SECRET_SCAN_LEAKS: []` passed.
  - Live probe verified HTTP 200 on `/api/risk/config`, `/api/risk/state`, `/api/setups`, `/api/paper/trades`, `/api/journal`, `/` and exact sizing on `/api/risk/size` (`quantity: 453`, `max_loss_inr: 998.32`, `reward_risk: 1.72`).

---

## Not Verified / Known Gaps

1. **Live-market actionable setup & paper trade flow:** Tested end-to-end with unit/integration fixtures and closed-market/simulated guards; live `OPEN` session execution with real Kite `LIVE` ticks awaits a trading-day Kite login.
2. **PostgreSQL `paper_trades` / `journal_entries` / `trade_setups` SQL queries:** Persistence verified in `MemoryStore`; live TimescaleDB SQL execution awaits Docker/PostgreSQL installation on this host.
3. **Phase 6+:** Options chain/Greeks, fundamentals, drawing tools, and alerts are not started yet.

