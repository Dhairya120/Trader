# Zerodha & Indian Statutory Equity Charges (Phase 4)

**Date verified:** 2026-11-28  
**Scope:** Phase 4 deterministic risk sizing (`backend/risk/`) and Phase 5 cost-aware backtesting (`backend/backtest/`). Equity cash segment (NSE/BSE) only.

## Official Sources Consulted

| Topic | Source URL | Date verified |
|---|---|---|
| Zerodha Brokerage & Statutory Charges | https://zerodha.com/charges | 2026-11-28 |
| Zerodha Brokerage Calculator | https://zerodha.com/brokerage-calculator | 2026-11-28 |

## Verified Schedule (Equity Delivery & Equity Intraday)

| Component | Equity Delivery (CNC) | Equity Intraday (MIS) | Notes |
|---|---|---|---|
| **Brokerage** | `₹0` (Free) | `min(0.03%, ₹20)` per executed order | Applied per leg (entry + exit) |
| **STT** | `0.1%` on Buy and Sell | `0.025%` on Sell side only | Central government tax; not subject to GST |
| **Exchange Txn (NSE)** | `0.00297%` (`₹2.97 / lakh`) | `0.00297%` (`₹2.97 / lakh`) | Both Buy & Sell; IPFT bundled on NSE |
| **Exchange Txn (BSE)** | `0.00375%` (`₹3.75 / lakh`) | `0.00375%` (`₹3.75 / lakh`) | Standard Groups A/B/non-exclusive |
| **SEBI Turnover Fee** | `0.0001%` (`₹10 / crore`) | `0.0001%` (`₹10 / crore`) | Both Buy & Sell |
| **Stamp Duty** | `0.015%` on Buy side only | `0.003%` on Buy side only | State government levy; not subject to GST |
| **GST** | `18%` | `18%` | Applied on `(Brokerage + Exchange Txn + SEBI)` |
| **DP Charge** | `₹13 + 18% GST = ₹15.34` per scrip on sell | `₹0` | Fixed per delivery sell scrip/day |

## Modeling Parameters (Explicit Assumptions)

- **Slippage:** `5 bps` (`0.05%`) per side (`entry` and `exit`), configurable in `config/costs.yaml`.
- **Liquidity Cap:** Maximum `1%` (`0.01`) of average volume unless overridden in request.
- **Staleness Guard:** `config/costs.yaml` enforces `max_age_days: 180`; if `verified_on` is `null` or older than `max_age_days`, `backend/risk` rejects sizing with `costs_unverified`.

