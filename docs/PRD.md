# Personal Indian Market Intelligence Platform — PRD v2

**Status:** source of truth for Cursor. Build **only the phase you are asked to build**. If something here conflicts with a request, stop and ask.

---

## 1. Purpose

A private, single-user research terminal for the Indian equity and index market (NSE/BSE). It combines live exchange data, technical analysis, news, historical statistics and LLM-written explanations to help one trader find setups and manage risk.

**It does not:** guarantee profits, predict prices with certainty, place real orders, serve other users, or redistribute market data.

**Explicitly out of scope**
- Live order placement or any auto-trading (paper trading only).
- Multi-user or public hosting. Broker data licences and SEBI research-analyst rules make sharing signals or data a different legal product.
- Native mobile apps (responsive web only).

---

## 2. Locked technical decisions

| Area | Decision | Notes |
|---|---|---|
| Frontend | Next.js (App Router), React, TypeScript (strict), Tailwind CSS, TradingView Lightweight Charts | Lightweight Charts has **no built-in drawing tools**. Phase 7 builds trendline/Fibonacci tools with its plugin/primitives API. |
| Backend | **One Python service**: FastAPI + asyncio | Ingestion, indicators, risk engine, AI orchestration, backtests. No separate Node API. |
| Realtime | Backend WebSocket → browser. Redis pub/sub + latest-tick cache | |
| Database | PostgreSQL + TimescaleDB | Hypertables for ticks (short retention) and candles. |
| Jobs | APScheduler in a worker process | Add a real queue only when a job needs retries/persistence. |
| Indicators | In-house pandas/NumPy module, unit-tested against reference values | TA-Lib allowed as a **dev/test-only** reference. Avoids native-install pain. |
| Market data | Zerodha Kite Connect (paid "Connect" plan) via the official `kiteconnect` SDK | Always behind the `MarketDataProvider` interface. |
| LLM | Behind an `LLMClient` interface; provider/model chosen by env vars | Default decided in `ARCHITECTURE.md`. |
| Auth | Phases 1–2: bind to `127.0.0.1` only. Before any remote deploy: Auth.js single-user login + HTTPS | |
| Local dev | Docker Compose for Postgres/Timescale + Redis | |

---

## 3. Data principles

1. **Never fabricate data.** Every displayed market value carries `source`, `exchange_timestamp`, `received_at` and a `freshness` state.
2. **Freshness states:** `LIVE`, `DELAYED`, `STALE`, `UNAVAILABLE`, `SIMULATED`. `SIMULATED` is allowed only when `APP_ENV=development`, must be provided by a clearly named `SimulatedProvider`, and must show a visible watermark on every widget using it.
3. **Time:** store UTC, display `Asia/Kolkata`. All session logic uses IST.
4. **Candles:** store 1-minute candles as the base series. Resample 3m/5m/15m/30m/1h/4h from 1m, anchored to the NSE session open (09:15). 4h bars therefore are 09:15–13:15 and 13:15–15:30 (partial). Daily/weekly/monthly come from daily history.
5. **Corporate actions:** keep a `corporate_actions` table. Verify whether provider history is split/bonus-adjusted; backtests must use adjusted series.
6. **Instrument tokens** are resolved from the provider's instrument dump at startup/daily. Never hard-code them.

### Market session state machine (IST)

`CLOSED_WEEKEND`, `CLOSED_HOLIDAY`, `PRE_OPEN` (09:00–09:15), `OPEN` (09:15–15:30), `POST_CLOSE` (after 15:30), `SPECIAL_SESSION` (e.g. Muhurat; from the calendar), `UNKNOWN`.

Holiday calendar = fetched NSE calendar (cached) + `config/market_holidays.yaml` manual override. If the calendar can't be loaded, state is `UNKNOWN` with a visible warning — **never assume the market is open.**

---

## 4. Data source matrix

| Need | Planned source | Status |
|---|---|---|
| Live ticks, quotes, historical candles (stocks, indices) | Kite Connect | Verified available on paid Connect plan. |
| Kite limits | Up to 3 WebSocket connections per API key, up to 3,000 instruments each | Verified in docs. Stay well below 3,000. |
| Access token | Expires ~6 AM IST daily; needs one manual login per trading day | Verified. UI must show "session expired — log in". |
| Option chain | Build from Kite instrument dump + quotes | **Verify** in Phase 6. |
| Market breadth, top gainers/losers, most active | Compute from the subscribed universe (e.g. NIFTY 500 constituents) | Needs constituent lists (source TBD). |
| FII/DII flows | No reliable official API assumed | Show `UNAVAILABLE` if no trustworthy source. |
| Global markets, crude, gold, USD/INR | Source TBD in Phase 3 | Show `UNAVAILABLE` rather than guess. |
| News | Official RSS/feeds first (RBI, SEBI, PIB, NSE/BSE announcements), then reputable publishers' RSS (**check each ToS**) | Phase 3. |
| Fundamentals | Source TBD in Phase 6 | Evaluate cost/licence first. |

Unofficial scraping of NSE/BSE web endpoints is fragile and may breach terms. Prefer licensed or official sources; if scraping is ever used, isolate it behind an interface and mark it as best-effort.

---

## 5. Roadmap and acceptance criteria

### Phase 0 — Foundation
Repo scaffold, Docker Compose, `.env.example`, lint/format/test tooling, `docs/ARCHITECTURE.md`, `docs/SCHEMA.md`.
**Done when:** `docker compose up` starts DB+Redis; backend and frontend start; CI-style check (`lint + test`) passes.

### Phase 1 — Live market dashboard
- `MarketDataProvider` interface, `KiteProvider`, dev-only `SimulatedProvider`.
- Daily Kite login flow in-app (login → callback → store token with 6 AM IST expiry → UI shows session status).
- Instrument sync; tick ingest → Redis → WebSocket → browser.
- Market session state machine + holiday handling.
- Cards for NIFTY 50, SENSEX, BANK NIFTY (+ sector indices): LTP, change, % change, open, high, low, prev close, volume where available, freshness badge.
- Watchlist (add/remove NSE/BSE stocks, persisted).
- Candlestick chart: 1m, 5m, 15m, 1h, Daily; volume bars; zoom/scroll/crosshair; line/candle toggle.
- Dark terminal-style layout, responsive.
**Done when (see `docs/CURSOR_PROMPTS.md` for the full checklist):** during a market session, index prices match the broker terminal within normal tick latency; killing the network flips badges to `STALE`/`UNAVAILABLE`; outside market hours the UI says the market is closed and shows last-known values labelled as such; no secrets in the frontend bundle.

### Phase 2 — Technical analysis engine
All indicators in §6 with unit tests vs reference values; trend/structure detection (HH/HL, LH/LL, sideways), support/resistance, breakouts/breakdowns/false breakouts, volume spikes, volatility; breadth, top movers, sector performance; pre-market and closing report skeletons.

### Phase 3 — News intelligence + AI market summary
News ingestion, dedupe, source tiers, fact-vs-rumour classification, sentiment/impact tagging; grounded AI summaries (§8).

### Phase 4 — Risk engine, trade setups, paper trading, journal
Deterministic risk engine (§9), intraday and swing setup generators with explicit `NO TRADE` state, paper trading, trading journal.

### Phase 5 — Backtesting and statistical scenarios
Backtester (§10), walk-forward validation, empirical scenario probabilities (§10).

### Phase 6 — Options and long-term analysis
Option chain, OI/PCR/IV/Greeks, risk of premium loss/time decay; fundamentals module.

### Phase 7 — Alerts, journal analytics, drawing tools, polish

---

## 6. Technical analysis requirements

**Indicators:** RSI, MACD, VWAP (session-anchored), EMA 9/20/50/100/200, SMA (configurable), Bollinger Bands, ATR, Supertrend, ADX, Stochastic RSI, Fibonacci retracement.
**Detection:** bullish/bearish/sideways trend, higher-highs/higher-lows, lower-highs/lower-lows, support/resistance zones, breakouts, breakdowns, false breakouts, reversals, volume spikes, unusual volatility.
**Charts:** candlestick/line, volume, zoom/scroll/crosshair, S/R levels, entry/exit markers, stop and target lines; drawing tools in Phase 7.
**Timeframes:** 1m, 3m, 5m, 15m, 30m, 1h, 4h, D, W, M.
**Indices:** NIFTY 50, SENSEX, BANK NIFTY; plus NIFTY IT, FINANCIAL SERVICES, AUTO, PHARMA, FMCG, METAL, ENERGY, MIDCAP, SMALLCAP.

All analysis uses real data only. Insufficient history ⇒ output "insufficient data", never an estimate.

---

## 7. Trade setup requirements (Phase 4)

Fields: instrument, style (intraday/swing), direction, entry zone, stop-loss, T1/T2/T3, risk:reward, position size, max loss, expected holding period, confidence, supporting indicators, relevant news, invalidation condition, analysis timestamp, data freshness, historical backtest stats for that setup type.

Intraday setup types: opening-range breakout, VWAP breakout, S/R breakout, trend continuation, pullback, momentum, volume breakout, reversal, gap up/down, first-15-minute range.
Swing horizons: 1 day, 2–3 days, 1 week, 2 weeks, 1 month.

**Generate a setup only when all rule conditions pass.** Otherwise show: `NO TRADE — Market conditions are not favorable.` Do not force signals daily.
**Setup prices (entry, stop, targets) come only from the deterministic engine, never from the LLM.**

---

## 8. AI engine rules

1. The LLM never invents prices, levels, probabilities or news. It only receives a **precomputed facts JSON** (indicator values, levels, breadth, news items with source/time/link, risk-engine outputs) and writes an explanation.
2. Output is structured JSON validated against a schema: `summary`, `reasons[]` (each referencing a fact id), `risks[]`, `what_would_change_the_view[]`.
3. **Numeric guard:** post-process the output and reject/regenerate if it contains any number not present in the input facts.
4. Every conclusion must state *why* and cite which facts support it.
5. News: store original publication time and URL; deduplicate; never present an old article as breaking (show age; flag if > configured threshold). Classify source tier (official / reputable publisher / social-unverified) and mark unverified items as `RUMOUR`.
6. If inputs are missing or stale, the output must say so instead of guessing.

---

## 9. Risk engine (deterministic, no LLM)

Configurable: capital, risk per trade (% and ₹), max daily loss, max trades/day, max open positions, preferred R:R, style, preferred timeframes.

`position_size = floor(max_risk_amount / risk_per_unit)`, where `risk_per_unit = |entry − stop|` plus estimated costs per unit.

Include: brokerage, STT/transaction/other statutory charges and GST, stamp duty, slippage, liquidity cap (e.g. % of average volume), gap risk, volatility (ATR) adjustments, consecutive-loss awareness.
**Charge rates live in a config file and must be verified against current official schedules** — do not hard-code from memory.

Hard rules:
- Daily loss limit reached ⇒ stop generating actionable setups for the day.
- Never auto-increase size after a loss.
- Never widen a stop to avoid a loss.
- Reject setups whose R:R is below the configured minimum.

---

## 10. Backtesting and probabilities

- Inputs: historical candles/volume, corporate actions, costs, slippage, stop/target execution rules, position sizing.
- Outputs: total trades, win rate, avg win/loss, profit factor, max drawdown, Sharpe (where appropriate), net profit after costs, performance by market regime.
- **No look-ahead bias**; no survivorship bias (use point-in-time constituents where possible); walk-forward + out-of-sample validation.
- **Probabilities are empirical:** computed from historical frequency of similar conditions/regimes, with a **minimum sample size** (configurable, e.g. 30). Below it show `INSUFFICIENT DATA`. Show sample size and uncertainty alongside every probability.
- Never claim profitability from a small sample.

Scenario output (Nifty/Sensex/Bank Nifty): bullish, bearish, sideways, high-volatility — each with empirical probability, expected range, % move, horizon, supporting conditions, key support/resistance, invalidation level.

---

## 11. Options (Phase 6)

NIFTY/BANK NIFTY: chain, strikes, expiries, OI, change in OI, volume, IV, PCR, max pain (only if correctly computed), Greeks (Δ, Γ, Θ, ν). Every options idea must state premium-loss risk, expiry risk, volatility and time-decay risk. High OI is **not** guaranteed support/resistance.

---

## 12. Paper trading and journal (Phase 4)

- Paper trading uses real prices, never places orders; tracks live P&L, closes, history.
- Journal fields: date, instrument, strategy, entry/exit, stop, target, quantity, P&L, reasons, market conditions, emotional notes.
- Analytics: best strategies/timeframes, overtrading, poor R:R, stop violations, performance by regime; daily/weekly/monthly reports.
- **Gate:** the UI should display how many paper trades and what results exist before any setup type is labelled "trusted".

---

## 13. UI requirements

Dark terminal theme, dense but uncluttered, responsive, subtle animation only where it helps. Panels: live market status, index cards, watchlist, chart, news feed, AI analysis, trade setups, risk panel, portfolio/paper performance, alerts. Freshness badge on every data widget. Persistent disclaimer: analysis tool, not investment advice, no guarantee of profit.

---

## 14. Security and configuration

- All secrets in `.env` (backend only); ship `.env.example`; never in frontend code, logs or git.
- `.kite_token.json` and `.env` are gitignored.
- Rate-limit and back off on provider calls; handle WebSocket reconnects.
- Structured logging; no tokens in logs.

---

## 15. Testing requirements

- Unit tests for indicators, resampling, session state machine (include holidays/weekends/DST-free IST edges), risk math, numeric guard.
- Integration test for provider interface using recorded fixtures (clearly labelled as fixtures, not live data).
- Backtest tests proving no look-ahead.
- Each phase ends with a short `docs/PHASE_N_REPORT.md`: what's verified, what's not, known gaps.

---

## 16. Open questions for the owner (answer before Phase 4)

1. Trading capital, risk per trade, max daily loss, max trades per day.
2. Preferred style/timeframes (intraday-first or swing-first).
3. LLM provider/model and monthly budget.
4. Preferred news sources and any paid news API budget.
5. Will the app ever run off your laptop (VPS)? If so, auth + HTTPS become mandatory first.
