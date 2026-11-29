# Deferred & Key-Dependent Items (`docs/DEFERRED.md`)

**Updated:** 2026-11-29 IST  
**Policy:** Per `.agents/rules/50-keys-policy.md`, live-data and paid-credential features are deferred until their keys or runtime dependencies are provided. Nothing here uses fabricated data or simulated live claims.

---

## 1. Blocked on Paid Market Data Provider Credentials (Groww)

| Item | Why Deferred | What Is Needed to Unblock |
|---|---|---|
| Live & historical market data adapter (`GrowwProvider`) | Groww free trial has no live market data; planned decision is paid Groww API later (do not build vendor-specific code yet). | Paid Groww API subscription (~₹499/month + tax), API credentials stored in `.env`, Stage B provider-agnostic interfaces + `docs/ADD_A_PROVIDER.md`. |
| Live ticks, WebSocket streaming, live breadth, & intraday quotes | Cannot verify exchange tick cadence, lag, depth, or NIFTY 100 breadth freshness without an authenticated feed during NSE/BSE market hours. | Paid Groww key + smoke test during `09:15–15:30 IST` on a trading day (`APP_ENV=development` `SimulatedProvider` does not count as live evidence). |
| Intraday setup validation & 60m intraday outlook | Yahoo research CSVs contain daily `1d` bars only (`data/research/`); zero real `1m`/`5m`/`15m` history exists locally. | Groww historical intraday candles (`1m`, `5m`, `10m`, `60m`, `240m`, up to ~3 months per official docs) stored in PostgreSQL `candles`. |
| Outlook Gate 2 / Stage 2b re-run on official exchange history | Yahoo Finance v8 archives (`data/research/`) are unofficial and contain documented holiday/Budget-day omissions (`docs/DATA_SETUP.md`). | Official reconciled broker/NSE `1d` and `15m` candles from paid provider; re-run expanding-window walk-forward and overwrite research baseline. |
| Multi-symbol confluence scanner | Scanning 50–100 NSE symbols meaningfully requires live/historical quotes within provider rate limits and validated setup rules. | Paid Groww batch quotes (`get_ltp` / `get_ohlc` up to 50 symbols/call) + Stage B `RequestBudgetManager` + Stage E validated rules. |
| Live option chain & provider Greeks | `OptionsPanel` calculations are pure Black-Scholes-Merton math; live IV/OI/max-pain population requires live option chain quotes. | Paid Groww option-chain integration mapping strike OI, volume, IV, and provider Greeks. |
| Real forward ledger accumulation & edge gate evaluation (`N >= 100`) | PostgreSQL `outlook_forecasts` / `outlook_outcomes` is restricted, trigger-protected, and empty (`0` rows); collecting `N >= 100` non-simulated resolved outcomes requires daily live closes. | Paid live daily candles running continuously on `worker.py` IST schedules (`is_simulated=false`). |

---

## 2. Blocked on Optional External Service / Alert Keys

| Item | Why Deferred | What Is Needed to Unblock |
|---|---|---|
| Live LLM news labelling & AI market summaries | User may optionally add free-tier Google Gemini (primary) and Groq (fallback) keys to `.env`; absent keys leave live LLM calls disabled (`"LLM not configured"`). | Add `GEMINI_API_KEY` and/or `GROQ_API_KEY` to `.env`, then run `scripts/llm_smoke_test.py` (Stage C) for `VERIFIED` live status. |
| External notifications (Telegram / email alerts) | No bot token or SMTP credentials configured; Stage F delivers in-app UI alerts only. | Telegram bot token + chat ID or SMTP credentials stored in `.env`. |

---

## 3. Infrastructure & Planned Later Stages

| Item | Status & Scope | Notes |
|---|---|---|
| Redis pub/sub & hot cache (`redis://localhost:6379/0`) | **NOT VERIFIED** locally (Redis not started on host; backend degrades cleanly without Redis). | Install/start Docker Compose Redis 7 or local Redis bound to `127.0.0.1:6379`. |
| TimescaleDB extension policies (hypertables/compression/retention) | **Optional** (`timescaledb=False` on local PostgreSQL 19.0; plain Postgres indexes active). | Use Docker Compose `timescale/timescaledb` or local TimescaleDB extension if compression/retention policies are desired. |
| Scheduled automated reports archive view & IST worker persistence | Partially wired (`overview.reports` shows skeletons); automated persisted IST job execution and Diagnostics job status arrive in **Stage D**. | Implemented in Stage D without live provider keys (calendar/holiday-gated). |
| Subset helper endpoints (`GET /api/session`, `GET /api/ai/facts`) | **Intentionally helper-only** in backend API. | Identical data already rendered via `/api/quotes` + `/ws/market` (`session`) and `POST /api/ai/summary` (`facts`). |
