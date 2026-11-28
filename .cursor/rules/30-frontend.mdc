---
description: Frontend conventions for the trading terminal UI
globs: frontend/**
alwaysApply: false
---

# Frontend

- Next.js App Router, React, TypeScript `strict`, Tailwind. No `any` without a comment explaining why.
- The browser never talks to the market data vendor and never sees API keys. It only talks to our backend (REST + WebSocket).
- Dark theme by default, professional terminal look: dense but readable, tabular numerals for prices, restrained colour (green/red only for direction), no decorative gradients, subtle animation only where it aids usability (e.g. brief tick flash).
- Every data widget shows a freshness badge (`LIVE | DELAYED | STALE | UNAVAILABLE | SIMULATED`) and last-update time in IST. SIMULATED data gets a persistent watermark.
- When the market is closed, show the session state and label values as "last known". Never display closed-market values as live.
- Charts: TradingView Lightweight Charts. Timeframes 1m/5m/15m/1h/D in Phase 1 (more later). Keep chart state (timeframe, overlays) in the URL or app state; keep data fetching out of chart components.
- Handle WebSocket disconnects visibly: reconnect with backoff and flip badges to `STALE`/`UNAVAILABLE`.
- Responsive: usable on a phone (stacked panels) and dense on desktop. Keyboard-friendly watchlist.
- Keep a visible disclaimer: analysis tool, not investment advice.
