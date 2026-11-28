# Zerodha Kite Connect v3 Integration Notes

**Date read:** 2026-11-28  
**Scope:** Phase 1 market data (`KiteProvider`, `backend/providers/kite/`). No order endpoints are used anywhere in this repository.

## Official sources consulted

| Topic | URL | Date read |
|---|---|---|
| User & login session | https://kite.trade/docs/connect/v3/user/ | 2026-11-28 |
| Instruments & market quotes | https://kite.trade/docs/connect/v3/market-quotes/ | 2026-11-28 |
| WebSocket streaming | https://kite.trade/docs/connect/v3/websocket/ | 2026-11-28 |
| Historical candles | https://kite.trade/docs/connect/v3/historical/ | 2026-11-28 |
| Exceptions & rate limits | https://kite.trade/docs/connect/v3/exceptions/ | 2026-11-28 |
| Kite Connect terms | https://www.kite.trade/terms/ | 2026-11-28 |
| Static IP order rules | https://support.zerodha.com/category/trading-and-markets/general-kite/kite-api/articles/static-ip | 2026-11-28 |
| Kite API pricing & data plan | https://support.zerodha.com/category/trading-and-markets/general-kite/kite-api/articles/what-are-the-charges-for-kite-apis | 2026-11-28 |
| NSE trading holidays (2026) | https://www.nseindia.com/resources/exchange-communication-holidays | 2026-11-28 |
| NSE holiday circulars (2026) | https://nsearchives.nseindia.com/content/circulars/CMTR71775.pdf and https://nsearchives.nseindia.com/content/circulars/CMTR72260.pdf | 2026-11-28 |

## Authentication and token lifecycle

1. Redirect the user to `KiteConnect(api_key=...).login_url()`.
2. The user completes password and 2FA/TOTP in Zerodha's browser flow (never automated).
3. Kite redirects to `KITE_REDIRECT_URL` (`http://127.0.0.1:5000/callback`) with `status=success` and a short-lived one-time `request_token`.
4. `POST /session/token` exchanges `request_token` with `checksum = SHA-256(api_key + request_token + api_secret)` for an `access_token`.
5. Per regulatory rules in Kite User docs, `access_token` expires around **06:00 IST the next day** (or earlier if invalidated via web logout / session delete).
6. Store encrypted in `provider_sessions.access_token` (Fernet derived from `APP_SECRET`). On `TokenException` or HTTP `403`, mark the session invalidated and require a fresh manual login.

## Rate limits, WebSocket caps, and plans

- **Plan requirement:** Live ticks and historical candles require the paid **Connect** plan (₹500/month per API key). The free Personal plan has no market data.
- **WebSocket (`wss://ws.kite.trade`):** Up to **3 connections per API key** and **3,000 instruments per connection**. Phase 1 uses 1 connection in `MODE_QUOTE` (LTP, OHLC, volume, exchange timestamp). Heartbeat frames carry no live trade timestamp and must not refresh `exchange_timestamp`.
- **REST Quote (`/quote`):** Up to **500 instruments per call**, capped at **1 request/second**.
- **REST Historical (`/instruments/historical/:token/:interval`):** Capped at **3 requests/second** (`429 Too Many Requests` above cap).

## Historical intervals and span limits

- Supported Kite intervals: `minute`, `3minute`, `5minute`, `10minute`, `15minute`, `30minute`, `60minute`, `day`.
- Kite has **no** `4h`, `1w`, or `1mo` endpoint; `4h` is resampled from `1m` (anchored at `09:15` IST: `09:15–13:15` and `13:15–15:30`), while weekly/monthly aggregate from `1d`.
- Single-request span limits: ~60 days for `minute`, ~90–100 days for `3/5/10minute`, ~180 days for `15/30minute`, ~365 days for `60minute`, and ~2000 days for `day`.
- **Corporate-action adjustments:** Zerodha documentation/support notes state equity history is back-adjusted for splits, bonus issues, rights, demergers, and extraordinary dividends (>= 2%), with adjustments processed asynchronously (often over weekends). Because the exact adjustment state per symbol cannot be toggled or audited per-bar via the historical endpoint, Phase 1 persists bars with `adjustment_basis = 'unknown'` until verified against `corporate_actions` before Phase 5 backtesting.

## Instrument dump and index tradingsymbols

- `GET /instruments` (daily dump, best pulled around `08:30 IST`) maps `(exchange, tradingsymbol)` -> `instrument_token`. Tokens are **never hard-coded** and derivative tokens can be reused after expiry.
- Candidate `(exchange, tradingsymbol)` pairs resolved from the daily dump in `backend/market/universe.py`:

| Role | Label | Exchange | Candidate `tradingsymbol`s in dump | Verification status |
|---|---|---|---|---|
| Headline | NIFTY 50 | NSE | `NIFTY 50` | Confirmed in Kite index docs / smoke target; dump resolution pending live Kite login |
| Headline | NIFTY BANK | NSE | `NIFTY BANK` | Confirmed in smoke target; dump resolution pending live Kite login |
| Headline | SENSEX | BSE | `SENSEX` | Confirmed in smoke target; BSE entitlement pending live Kite login |
| Sector | NIFTY IT | NSE | `NIFTY IT` | Candidate; dump resolution pending live Kite login |
| Sector | FINANCIAL SERVICES | NSE | `NIFTY FIN SERVICE`, `NIFTY FINANCIAL SERVICES` | `NIFTY FIN SERVICE` confirmed in Kite docs; dump resolution pending live Kite login |
| Sector | AUTO | NSE | `NIFTY AUTO` | Candidate; dump resolution pending live Kite login |
| Sector | PHARMA | NSE | `NIFTY PHARMA` | Candidate; dump resolution pending live Kite login |
| Sector | FMCG | NSE | `NIFTY FMCG` | Candidate; dump resolution pending live Kite login |
| Sector | METAL | NSE | `NIFTY METAL` | Candidate; dump resolution pending live Kite login |
| Sector | ENERGY | NSE | `NIFTY ENERGY` | Candidate; dump resolution pending live Kite login |
| Sector | MIDCAP | NSE | `NIFTY MIDCAP 100`, `NIFTY MIDCAP 50` | Candidate; dump resolution pending live Kite login |
| Sector | SMALLCAP | NSE | `NIFTY SMLCAP 100`, `NIFTY SMALL 100`, `NIFTY SMALLCAP 100` | `NIFTY SMALL 100` seen in Kite docs alongside `NIFTY SMLCAP 100`; dump resolution pending live Kite login |

*Note: Once a live Kite session syncs the morning dump, inspect `instruments` (`segment = 'NSE-INDICES'` / `'BSE-INDICES'`) and update any confirmed `tradingsymbol` notes here.*

