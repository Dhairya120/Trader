---
description: Conventions for market data providers, candles, sessions and time handling
globs: backend/**/providers/**,backend/**/market/**,backend/**/ingest/**
alwaysApply: false
---

# Data, providers and sessions

## Provider abstraction
- All market data goes through a `MarketDataProvider` interface (connect, subscribe, unsubscribe, historical candles, quotes, instruments, health/freshness). No Kite-specific types may leak outside `providers/kite/`.
- Implementations: `KiteProvider` (live), `SimulatedProvider` (development only, watermarked). Adding another vendor must not require changes outside `providers/`.

## Kite specifics (verified against official docs; re-check before changing)
- Login flow: redirect to Kite login with `api_key` → receive one-time `request_token` (short-lived) at the registered redirect URL → POST `/session/token` with checksum `SHA-256(api_key + request_token + api_secret)` → `access_token`.
- The access token expires around 6 AM IST next day. Persist it with its expiry; when expired, mark the provider `UNAVAILABLE` and prompt a new login in the UI. Do not automate the login/2FA step.
- WebSocket: `wss://ws.kite.trade`. Max 3 connections per API key, max 3,000 instruments per connection. Stay well under; shard if needed.
- The Personal plan has no market data. Live and historical data need the paid Connect plan.
- Handle reconnects with backoff, resubscribe after reconnect, and flip freshness to `STALE` when no tick arrives within the configured threshold (more tolerant for illiquid symbols).

## Candles and resampling
- Store 1-minute candles as the base. Resample to 3m/5m/15m/30m/1h/4h anchored at 09:15 IST. Daily/weekly/monthly come from daily history.
- Build live candles from ticks; reconcile with provider historical candles after close and overwrite with the official values.
- Never drop or interpolate gaps silently; record them.

## Time and sessions
- Use timezone-aware datetimes everywhere. Persist UTC; convert to `Asia/Kolkata` at the edges.
- Session state machine: `CLOSED_WEEKEND | CLOSED_HOLIDAY | PRE_OPEN | OPEN | POST_CLOSE | SPECIAL_SESSION | UNKNOWN`. Calendar = cached NSE calendar + `config/market_holidays.yaml` override.
- Test weekends, holidays, 09:00/09:15/15:30 boundaries, and special sessions.
