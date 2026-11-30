# Adding a Market Data Provider (`docs/ADD_A_PROVIDER.md`)

**Updated:** 2026-11-30 IST  
**Policy:** Per `.agents/rules/50-keys-policy.md`, provider-specific adapters (e.g., Groww) are only implemented once credentials are supplied. All Stage B provider-agnostic interfaces are already built and tested.

---

## 1. Architecture Overview

Every market data vendor integrates through 4 Stage B building blocks:

1. **Capability Descriptor (`config/provider_capabilities.yaml` & `backend/providers/capabilities.py`):**
   Declares hard limits before any call is made: `max_live_symbols`, `rate_limits` (quotes/history per second/minute/day), `history_limits` (max days per request by timeframe), `batch_size`, `supports_volume`, `supports_greeks`, `supports_vix`, and `token_lifetime`.
2. **Provider Protocol (`backend/providers/base.py`):**
   Implement `quotes()`, `history()`, `search()`, `stream()`, and `session_status()` returning typed `QuoteRecord` / `Bar` / `InstrumentRecord` objects with honest `freshness` and `volume_freshness` labels (never fabricate missing volume or ticks).
3. **Request Budget & Symbol Cap Guards (`backend/providers/budget.py`, `backend/providers/caps.py`):**
   - `RequestBudgetManager` enforces token buckets, priority classes (`CRITICAL`, `HIGH`, `NORMAL`, `LOW`), persisted daily usage, and `429` exponential backoff.
   - `SymbolCapGuard` trims excess subscriptions deterministically and surfaces `dropped_count` to the UI header.
4. **Factory Wiring (`backend/providers/factory.py`):**
   Register the new `DATA_PROVIDER=<vendor>` key in `build_provider()` and add `.env.example` placeholders without committing real secrets.

---

## 2. Reference Capability Mapping: Groww API (Nov 2026)

| Capability | Groww Target Mapping | Terminal Interface |
|---|---|---|
| Auth & Session | API Key / Secret token exchange (`LOGGED_OUT` -> `ACTIVE` -> `EXPIRED`) | `ProviderSessionState` (`backend/providers/base.py`) |
| Live Quotes Batch | `get_ltp` / `get_ohlc` (up to 50 symbols/call) | `UniverseQuotePoller` + `RequestBudgetManager` |
| Streaming Ticks | WebSocket / polled tick fallback with `TickEvent` | `LiveCandleBuilder` (`backend/ingest/candles.py`) |
| Historical Candles | `1m`, `5m`, `10m`, `60m`, `240m`, `1d` (chunked per `history_limits`) | Incremental backfill planner (`backend/ingest/`) |
| India VIX & Options | Spot VIX quote + Option Chain (`strike`, `OI`, `IV`, `provider_greeks`) | `resolve_volatility_index_symbol` + `merge_greek_provenance(..., "DUAL_COMPARE")` |

---

## 3. Required Contract Tests (Zero Network / Zero Live SDK Calls)

Before enabling a new provider in production, add fixture-based contract tests in `backend/tests/` modelled after `backend/tests/test_provider_layer.py`:
1. **Capability & Cap Enforcement:** Assert `SymbolCapGuard` drops symbols beyond `max_live_symbols` and reports `dropped_count`.
2. **Budget & `429` Backoff:** Assert `RequestBudgetManager` throttles low-priority requests when daily quota is near exhaustion and backs off on simulated HTTP `429`.
3. **Session State Transitions:** Assert `NOT_CONFIGURED`, `LOGGED_OUT`, `ACTIVE`, `EXPIRED`, and `ERROR` states propagate to `/api/provider/status` without crashing startup.
4. **Tick/Volume Honesty:** Assert price-only ticks keep `volume=None` until merged with polled 1m/quote volume (`volume_freshness` explicitly tagged).
5. **Dual Greek Provenance:** When option-chain Greeks are supplied, assert `merge_greek_provenance` emits `DUAL_COMPARE` with accurate `diffs`.
