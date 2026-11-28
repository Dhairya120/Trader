# Architecture

**Status:** Prompt 1 deliverable. No application code yet.  
**Source of truth:** `docs/PRD.md`. This document does not change the PRD.  
**Read on:** 2026-11-28.

---

## 1. What this system is

One person runs a research terminal on their own machine. A Python process pulls Indian market data from Zerodha Kite Connect, stores it, and serves a Next.js terminal in the browser. Later phases add indicators, news, a deterministic risk engine, paper trading, and an LLM that only explains numbers the code already computed.

The browser never calls Kite. The process never calls a Kite order endpoint. There is no second user and no public data feed.

## 2. Decisions

These are the choices this document locks so Phase 0 and Phase 1 do not invent a second design.

1. **Kite stays behind `MarketDataProvider`.** `KiteProvider` is the only module that imports `kiteconnect` or speaks `wss://ws.kite.trade`. No order, modify, or cancel call exists anywhere in the tree. Static-IP whitelisting is an order-placement rule and is out of scope while that stays true (Zerodha support, read 2026-11-28: WebSocket and non-order APIs are reachable from any IP).
2. **One Python codebase, two processes.** `backend` is the FastAPI process (REST, WebSocket, Kite callback). `worker` is the same package started as a scheduler process (APScheduler). Docker Compose runs TimescaleDB and Redis only. API, worker, and Next.js run on the host so the Kite browser redirect to `127.0.0.1` does not depend on container networking.
3. **API listens on `127.0.0.1:5000`.** That matches `KITE_REDIRECT_URL` already in `.env.example` (`http://127.0.0.1:5000/callback`), so the Kite app does not need a second redirect registration. Next.js uses port 3000 and calls only this backend. `scripts/kite_login.py` also binds port 5000; do not run it while the API is up.
4. **1-minute candles are the stored intraday base.** Higher intraday timeframes are resampled in application code, anchored at 09:15 IST. They are not Timescale continuous aggregates. A clock-aligned 4-hour bucket is wrong for this market: the session bars are 09:15–13:15 and 13:15–15:30 (the second bar is partial). Kite's historical API has no 4-hour, week, or month interval (docs read 2026-11-28), which matches the PRD rule that week and month come from daily history.
5. **Last-known quotes survive Redis.** Ticks are short-lived. A normal `last_quotes` row is upserted from ticks and from quote snapshots so a restart after the close still shows last-known values. Those values are labelled last known. They are never badged `LIVE` when the session is closed.
6. **The LLM cannot price a trade.** Risk and setup math are pure functions in `backend/risk` and `backend/setups`. They do not import the LLM client and they do not open network connections. The LLM module receives a facts JSON document and returns schema-validated JSON. A numeric guard rejects any number that was not in the facts.
7. **Closed market and missing calendar are visible states.** Freshness (`LIVE | DELAYED | STALE | UNAVAILABLE | SIMULATED`) is separate from session state. `LIVE` is allowed only while the session is `OPEN`, `PRE_OPEN`, or `SPECIAL_SESSION` and a tick or quote is inside the freshness window. If the holiday calendar cannot be loaded, session state is `UNKNOWN`. The UI says so. It does not assume the market is open.
8. **Secrets stay on the backend.** API key, API secret, and access token are read from the environment and from `provider_sessions`. The access token is encrypted with `APP_SECRET` before it is written. Logs, the Next.js bundle, and git never receive them.

Proposed freshness windows (config, not scattered constants). During an open or special session: no update for 5 seconds on an index, or 15 seconds on an equity, moves that instrument to `STALE`; no update for 30 seconds, or a dead socket, moves it to `UNAVAILABLE`. Illiquid names use the equity window unless a later config overrides them. `DELAYED` is reserved for a feed that is contractually delayed. Kite Connect live data is not that feed. These windows are proposals; see Open questions.

## 3. Component diagram

```mermaid
flowchart LR
  subgraph host["Host, bound to 127.0.0.1"]
    UI["Next.js terminal :3000"]
    API["FastAPI :5000\nREST + WebSocket + Kite callback"]
    Worker["Worker\nAPScheduler"]
  end

  subgraph data["Docker Compose"]
    Redis["Redis\nlatest tick + pub/sub"]
    DB[("TimescaleDB\ncandles, last quotes, app tables")]
  end

  Kite["Kite Connect\nREST + wss://ws.kite.trade"]
  LLM["LLM provider\nPhase 3+, env-selected"]

  UI <--> API
  API --> Redis
  API --> DB
  Worker --> DB
  Worker --> Redis
  API --> Kite
  Worker --> Kite
  API --> LLM
```

Kite is reached only from `KiteProvider`, used by the API process (login, quotes, stream) and the worker (instrument dump, historical backfill, after-close reconcile). The LLM edge does not exist until Phase 3. The arrow is drawn so the boundary is visible now.

## 4. Data flow

```mermaid
flowchart TD
  A["Kite login\nrequest_token + checksum"] --> B["access_token\nexpires next 06:00 IST"]
  B --> C["MarketDataProvider"]
  C --> D["Instrument dump\nexchange + tradingsymbol"]
  C --> E["WebSocket ticks\nand quote snapshots"]
  E --> F["Normalize\nsource, exchange_timestamp, received_at, freshness"]
  F --> G["Redis latest-tick cache"]
  F --> H["Redis pub/sub"]
  H --> I["API WebSocket\nfan-out to the browser"]
  F --> J["Upsert last_quotes"]
  F --> K["1-minute candle builder"]
  K --> L["Timescale candles"]
  L --> M["Resample 3m 5m 15m 30m 1h 4h\nanchor 09:15 IST"]
  M --> L
  C --> N["Historical backfill\nminute and day"]
  N --> L
  L --> O["Indicator engine\nPhase 2"]
  O --> P["Facts JSON"]
  J --> P
  Q["News items\nPhase 3"] --> P
  R["Risk engine output\nPhase 4"] --> P
  P --> S["LLMClient\nexplanation only"]
  S --> T["Schema check + numeric guard"]
  T --> I
  L --> I
  J --> I
```

Normalization happens inside the provider boundary before anything is cached or stored. Downstream code sees the platform's own types: instrument id, price fields, `source`, `exchange_timestamp`, `received_at`, `freshness`. Kite packet layouts do not leave `providers/kite/`.

### Login

1. UI calls `GET /auth/kite/login`. The API redirects to Kite's login URL for `KITE_API_KEY`.
2. The user completes password and TOTP in Zerodha's page. The app does not automate that step.
3. Kite redirects to `/callback` with a one-time `request_token` (a few minutes of life).
4. The API POSTs `/session/token` with checksum `SHA-256(api_key + request_token + api_secret)`.
5. The access token is stored in `provider_sessions` with `expires_at` = next 06:00 IST, using the same clock rule as `scripts/kite_login.py`.
6. If the token is missing, expired, or Kite returns `TokenException` / HTTP 403, provider status is `UNAVAILABLE` and the UI shows "session expired — log in". No quote is badged `LIVE`.

`scripts/kite_login.py` and `scripts/kite_smoke_test.py` stay as the pre-app reference. Phase 1 copies their behaviour into `KiteProvider`; it does not shell out to them.

### Streaming

- Connect to `wss://ws.kite.trade` with the official SDK (`KiteTicker`), which is what the smoke test uses.
- Subscribe instrument tokens resolved from that day's dump. Mode is `quote` for index cards and the watchlist (LTP, OHLC, volume). `full` (market depth) waits until a later phase needs depth.
- On connect or reconnect: resubscribe the full set, with exponential backoff and a cap.
- Heartbeats are not ticks. A heartbeat does not refresh `exchange_timestamp`.
- Stay on one WebSocket. The account limit is 3 connections and 3,000 instruments each (Kite WebSocket docs, read 2026-11-28). Phase 1 is the index set plus one personal watchlist.

### Candles

- The builder updates the current 1-minute bucket from ticks. A minute with no ticks is stored as a gap row (`is_gap = true`), not as a copied previous close.
- After the close (worker, proposed 15:45 IST), historical minute candles overwrite that session's built candles. The official bar wins. The overwrite is logged as a reconcile, not silently dropped.
- Resample from the 1-minute series. Buckets start at 09:15 IST. A higher-timeframe bar that contains a gap is marked `has_gap`; it is not interpolated.
- Daily bars come from Kite `interval=day`. Weekly and monthly bars are aggregated from those daily rows (Phase 2 charts; the table can hold them from Phase 1).
- Quote REST is capped at 1 request/second and historical at 3 requests/second (Kite exceptions docs, read 2026-11-28). The worker uses a limiter. It does not burst the backfill.

### Facts JSON (boundary, used from Phase 3)

The document is built only from stored rows. Illustrative shape:

```json
{
  "as_of": "2026-11-28T10:15:00+05:30",
  "session_state": "OPEN",
  "facts": [
    {
      "id": "f_ltp_nifty",
      "kind": "quote",
      "instrument": "NSE:NIFTY 50",
      "value": "24510.35",
      "source": "kite",
      "exchange_timestamp": "2026-11-28T04:45:01Z",
      "freshness": "LIVE"
    }
  ]
}
```

Numbers are strings copied from facts the code computed, so the guard can do an exact membership test. The LLM may not add a fact. Phase 1 does not call an LLM. The module exists in the folder plan so the boundary is not redesigned later.

## 5. Module boundaries and repository layout

```
frontend/                 Next.js App Router, TypeScript strict, Tailwind
backend/
  pyproject.toml
  app/
    main.py               FastAPI app, binds 127.0.0.1:5000
    api/                  REST routers
    ws/                   browser WebSocket fan-out
    db/                   SQLAlchemy / SQL models and sessions
  providers/
    base.py               MarketDataProvider protocol
    kite/                 the only Kite-specific package
    simulated/            APP_ENV=development only
  market/                 session state machine, holiday load, instrument sync
  ingest/                 ticks, 1m builder, resampler, freshness
  risk/                   pure functions, no I/O (Phase 4)
  setups/                 rule evaluation (Phase 4)
  backtest/               (Phase 5)
  ai/                     LLMClient, schema, numeric guard (Phase 3)
  news/                   (Phase 3)
  worker.py               APScheduler entrypoint
config/
  market_holidays.yaml    manual holiday and special-session overrides
  costs.yaml              charge rates; empty until verified (Phase 4)
scripts/                  kite_login.py, kite_smoke_test.py
docs/
docker-compose.yml        TimescaleDB + Redis, ports bound to 127.0.0.1
```

Import rules:

| Package | May import | Must not import |
|---|---|---|
| `providers/kite` | `kiteconnect`, `providers/base` | FastAPI routers, risk, ai |
| `providers/simulated` | `providers/base` | `kiteconnect` |
| `ingest`, `market` | provider protocol, db | `kiteconnect`, LLM SDK |
| `risk`, `setups`, `backtest` | stdlib, decimal math | network, LLM, providers |
| `ai` | facts schema | risk internals (it receives the risk engine's already-built output inside facts) |
| `frontend` | backend HTTP and WebSocket | Kite URLs, API keys, access tokens |

`SimulatedProvider` is constructed only when `APP_ENV=development`. Any other environment fails startup if the selected provider is `simulated`. Every payload it emits has `freshness=SIMULATED` and `source=simulated`. The UI watermark is not optional.

Phase 1 provider selection: `DATA_PROVIDER=kite|simulated`, default `kite`.

### Phase 1 HTTP and WebSocket surface

All routes bind to `127.0.0.1`.

| Method | Path | Role |
|---|---|---|
| GET | `/health` | process up, database and Redis reachability |
| GET | `/auth/kite/login` | redirect to Kite |
| GET | `/callback` | exchange `request_token`, store session |
| GET | `/api/provider/status` | connected, expires_at, last error; no token |
| GET | `/api/session` | session state machine result |
| GET | `/api/instruments/search?q=` | search the synced dump by symbol or name |
| GET/POST/DELETE | `/api/watchlists` and `/api/watchlists/{id}/items` | one user's lists |
| GET | `/api/quotes?ids=` | last quotes with freshness |
| GET | `/api/candles?instrument=&timeframe=&from=&to=` | stored candles |
| WS | `/ws/market` | session snapshots, quote updates, freshness changes |

Browser message shape:

```json
{
  "type": "quote",
  "instrument_id": 1,
  "tradingsymbol": "NIFTY 50",
  "exchange": "NSE",
  "last_price": "24510.35",
  "change": "120.10",
  "change_pct": "0.49",
  "open": "24400.00",
  "high": "24520.00",
  "low": "24380.00",
  "prev_close": "24390.25",
  "volume": null,
  "source": "kite",
  "exchange_timestamp": "2026-11-28T04:45:01Z",
  "received_at": "2026-11-28T04:45:01.200Z",
  "freshness": "LIVE",
  "session_state": "OPEN",
  "value_label": "live"
}
```

`value_label` is `live` or `last_known`. Prices are decimal strings. `volume` is null when the exchange packet has none (typical for indices). The UI prints a blank volume cell, not zero, when it is null.

### Frontend (Phase 1)

One dashboard route. Panels: top bar (session state, IST clock, provider status, disclaimer), index cards, sector-index strip, watchlist, chart. Chart timeframes in the UI: 1m, 5m, 15m, 1h, D. Chart library: TradingView Lightweight Charts, no drawing tools (those are Phase 7). Chart components receive candles; they do not fetch. Theme follows `.cursor/rules/30-frontend.mdc`.

### Worker schedule (IST)

| When | Job |
|---|---|
| 08:30 | Download the Kite instrument dump and upsert `instruments`. Kite's own docs say the dump is generated once a day and is best taken around 08:30. |
| 08:35 | Resolve the index set by `exchange + tradingsymbol`. If a name is missing, record it; do not substitute a hard-coded token. |
| Every open session | Keep the socket owned by the API process. The worker does not open a second Kite socket. |
| 15:45 on a day that was `OPEN` or `SPECIAL_SESSION` | Reconcile 1-minute candles from historical data. |
| 08:00 | Refresh the cached NSE holiday calendar. Failure leaves the previous cache if it is still inside its TTL; if there is no cache and no yaml, session state is `UNKNOWN`. |
| Daily date change, 00:00 IST | Reset the daily-loss lockout row (the column exists from Phase 0; the engine that writes it arrives in Phase 4). |

Index names in the PRD (NIFTY IT, Financial Services, Auto, Pharma, FMCG, Metal, Energy, Midcap, Smallcap) are descriptions. The tradingsymbol is whatever that morning's dump contains (`NIFTY 50`, `NIFTY BANK`, `SENSEX` are already confirmed by the smoke-test targets). Phase 1 searches the dump and records the match in `docs/integrations/kite.md`. It does not guess a symbol that is absent.

## 6. How the risk engine stays isolated from the LLM

```mermaid
flowchart LR
  Candles["Candles and quotes"] --> Risk["risk/*.py pure functions"]
  Config["config/costs.yaml\nverified_on required"] --> Risk
  Risk --> Setup["setups/*.py\nentry, stop, targets, size"]
  Setup --> Facts["facts JSON"]
  News["news rows"] --> Facts
  Facts --> LLM["ai/LLMClient"]
  LLM --> Guard["schema + numeric guard"]
  Guard --> UI["explanation text"]
  Setup --> UI2["prices and size\nrendered from setup rows, not from the LLM"]
```

- `position_size`, stop distance, targets, and R:R are return values of deterministic functions. The UI reads those fields from `trade_setups`.
- The LLM's `summary` and `reasons` can cite a fact id. They are not parsed back into prices.
- If the guard fails, the UI shows an explanation error. It does not show the rejected text and it does not fill prices from it.
- A setup whose inputs are `STALE`, `UNAVAILABLE`, or `SIMULATED` is not actionable. The function returns `NO_TRADE`.
- Daily loss lockout is a row written by the risk module. The setup generator checks it before emitting an actionable setup. The LLM is not asked whether the user may trade.

Details, cost-file layout, and the test plan are in `docs/RISK_ARCHITECTURE.md`.

## 7. Failure modes

| Failure | Detection | UI / behaviour |
|---|---|---|
| Access token missing, past `expires_at` (next 06:00 IST), HTTP 403, or `TokenException` | Status check before subscribe; Kite error on any call | Provider card: "session expired — log in". Quotes stay last-known or empty. Nothing is badged `LIVE`. Stream stays down until a new login. 2FA is not automated. |
| WebSocket drop | `on_close` / `on_error`, or silence past the stale window | Badges move `LIVE` → `STALE` → `UNAVAILABLE`. Reconnect with backoff, then resubscribe. A successful tick restores `LIVE` only if the session allows it. |
| Stale data while the session is open | `now - exchange_timestamp` beyond the config window. Heartbeats do not count. | `STALE`, then `UNAVAILABLE`. The last price remains on screen with its real timestamps. No interpolated price. |
| Provider outage or HTTP 429 | REST error or rate-limit response | Back off. Surface the error on the provider card. Freshness `UNAVAILABLE` for instruments that cannot be refreshed. Do not fall through to `SimulatedProvider`. |
| Holiday calendar unavailable | Fetch failed and there is no unexpired cache and `market_holidays.yaml` has no covering entry | Session state `UNKNOWN`, warning visible. Do not label the day open or closed. Quotes, if any, are last known, not `LIVE`. |
| Database or Redis down | `/health` failing | API reports unavailable. The UI shows `UNAVAILABLE`, not cached browser prices as live. |
| Market closed (`CLOSED_WEEKEND`, `CLOSED_HOLIDAY`, `POST_CLOSE`) | Session state machine | Session chip shows the state. Prices labelled "last known". `LIVE` is not used. |
| User disconnects the network | Browser socket closes; backend stops receiving ticks | Frontend badges `STALE` then `UNAVAILABLE` and shows reconnecting. Backend freshness ages on the same thresholds. Recovery resubscribes and replaces badges from the next real message. |
| `APP_ENV` is not `development` and config asks for simulated | Startup check | Process exits. The simulated provider is not registered. |

## 8. Local runtime

| Piece | Where | Bind |
|---|---|---|
| TimescaleDB (`timescale/timescaledb`, PG 16) | Compose | `127.0.0.1:5432` |
| Redis 7 | Compose | `127.0.0.1:6379` |
| FastAPI | Host venv | `127.0.0.1:5000` |
| Worker | Host venv, second process | no public port |
| Next.js | Host | `127.0.0.1:3000` |

`APP_ENV=development` is the only mode in Phases 0–1. Remote deploy is out of scope until Auth.js (single user) and HTTPS exist. That gate is already in the PRD.

Tooling decided for Phase 0: Python 3.12, `pyproject.toml`, Ruff, pytest; Node current LTS, ESLint, TypeScript `strict`. Tests for pure functions do not need Docker. Integration tests that need Postgres use Compose or are skipped with a clear message when it is down.

## 9. Open questions

Not chosen here, because the PRD leaves them open or the sources disagree:

1. **Freshness windows.** Proposed above as 5s / 15s to `STALE` and 30s to `UNAVAILABLE`. Confirm or replace before Phase 1 calls the behaviour done.
2. **What counts as daily loss** (Phase 4): realized only, or realized plus open mark-to-market? The lockout state machine is specified in `docs/RISK_ARCHITECTURE.md` against an amount. The definition of that amount is not.
3. **LLM vendor and model.** The interface and env vars (`LLM_PROVIDER`, `LLM_MODEL`, `LLM_API_KEY`) are specified. No default vendor is wired. PRD §16 asks the owner for provider, model, and monthly budget before Phase 3.
4. **Exact Kite tradingsymbols** for the sector indices, including which Midcap and Smallcap index. Resolve from the instrument dump in Phase 1. Do not hard-code from memory.
5. **NSE holiday calendar URL.** Phase 1 must read the current official calendar, record the URL and date in `docs/integrations/kite.md` (or a sibling note), and cache it. An unofficial scraped endpoint is not selected in this document.
6. **Whether Kite history for equities is split/bonus-adjusted.** Unverified here. Phase 1 stores bars as received and records `adjustment_basis = unknown` until it is checked against Kite's current docs. Backtests must not treat that series as adjusted until then.
7. **BSE entitlement on every Connect app.** The smoke test requests `BSE:SENSEX`. If a given app cannot read BSE, the SENSEX card is `UNAVAILABLE` with the provider error. Do not replace it with an NSE proxy.
8. **Zerodha's two support articles on Developer Credits** disagree (₹2,000 brokerage vs ₹500, and October vs November 2026). Pricing of the Connect plan itself is consistently ₹500 per API key per month on those pages. Credits are irrelevant to the architecture; the conflict is recorded in `docs/PROVIDERS.md`.
