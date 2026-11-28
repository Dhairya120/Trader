"""FastAPI process. Binds to 127.0.0.1:5000 so the Kite redirect URL stays put."""

from __future__ import annotations

import asyncio
import json
import logging
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from decimal import Decimal

from fastapi import FastAPI, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import RedirectResponse
from ingest.candles import Bar, LiveCandleBuilder, TickEvent
from ingest.freshness import classify
from ingest.resample import resample
from market.holidays import load_calendar, sync_calendar_to_store
from market.session import IST, evaluate_session
from market.universe import resolve
from providers.base import InstrumentRecord, QuoteRecord
from providers.factory import build_provider
from providers.kite.provider import KiteProvider, next_6am_ist
from pydantic import BaseModel

from app.config import Settings
from app.crypto import decrypt_token, encrypt_token
from app.quotes import dashboard_rows, dec_str, persist_quotes
from app.schema import migrate
from app.store import MemoryStore, PostgresStore

log = logging.getLogger("market")

INTERVALS = {
    "1m": "minute",
    "3m": "3minute",
    "5m": "5minute",
    "15m": "15minute",
    "30m": "30minute",
    "1h": "60minute",
    "1d": "day",
}
RESAMPLE_TIMEFRAMES = {"3m", "5m", "15m", "30m", "1h", "4h"}
VALID_TIMEFRAMES = {"1m", "3m", "5m", "15m", "30m", "1h", "4h", "1d"}


class WatchlistIn(BaseModel):
    name: str


class WatchItemIn(BaseModel):
    exchange: str
    tradingsymbol: str


class Hub:
    def __init__(self) -> None:
        self.clients: set[asyncio.Queue] = set()

    async def publish(self, message: dict) -> None:
        for queue in list(self.clients):
            if queue.full():
                continue
            queue.put_nowait(message)


def create_app(
    settings: Settings | None = None,
    store: MemoryStore | None = None,
    provider=None,
) -> FastAPI:
    settings = settings or Settings()
    calendar = load_calendar(settings.holidays_path)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.settings = settings
        app.state.calendar = calendar
        app.state.hub = Hub()
        app.state.db_error = None
        app.state.redis_error = None
        app.state.live_quotes = {}
        app.state.candle_builder = LiveCandleBuilder()
        app.state.loop = asyncio.get_running_loop()
        app.state.redis = _redis(settings)
        if app.state.redis is None:
            app.state.redis_error = "unavailable"
        if store is None:
            app.state.store, app.state.db_error = _open_store(settings)
        else:
            app.state.store = store
        sync_calendar_to_store(calendar, app.state.store)
        app.state.store.ensure_daily_risk_state(datetime.now(IST).date())
        if provider is None:
            token, expiry = _saved_token(app.state.store, settings)
            app.state.provider = build_provider(
                settings,
                token,
                expiry,
                on_session_invalid=lambda: app.state.store.invalidate_session("kite"),
            )
        else:
            app.state.provider = provider
        _bootstrap(app.state.store, app.state.provider)
        _start_provider_stream(app)
        task = asyncio.create_task(_poll(app))
        yield
        task.cancel()
        try:
            app.state.provider.stop_stream()
        except Exception:
            log.debug("Ignoring stream stop error during shutdown", exc_info=True)

    app = FastAPI(title="Market terminal", lifespan=lifespan)
    app.state.settings = settings
    app.state.calendar = calendar
    app.state.hub = Hub()
    app.state.db_error = None
    app.state.redis_error = "unavailable"
    app.state.redis = None
    app.state.live_quotes = {}
    app.state.candle_builder = LiveCandleBuilder()
    if store is not None:
        app.state.store = store
    if provider is not None:
        app.state.provider = provider
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[settings.frontend_origin, "http://localhost:3000"],
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.get("/health")
    def health():
        db_up = app.state.db_error is None and app.state.store.kind == "postgres"
        database = "up" if db_up else "unavailable"
        if store is not None and store.kind == "memory":
            database = "memory"
        return {
            "status": "ok" if database == "up" and app.state.redis_error is None else "degraded",
            "database": database,
            "redis": "up" if app.state.redis_error is None else "unavailable",
            "provider": app.state.provider.name,
        }

    @app.get("/api/provider/status")
    def provider_status():
        current = app.state.provider.status()
        return {
            "provider": current.provider,
            "connected": current.connected,
            "message": current.message,
            "expires_at": current.expires_at.isoformat() if current.expires_at else None,
            "last_error": current.last_error,
            "login_path": "/auth/kite/login" if current.provider == "kite" else None,
        }

    @app.get("/api/session")
    def session():
        snap = evaluate_session(datetime.now(IST), app.state.calendar)
        return {
            "state": snap.state.value,
            "label": snap.label,
            "allows_live": snap.allows_live,
            "detail": snap.detail,
            "calendar": app.state.calendar.source,
        }

    @app.get("/api/quotes")
    def quotes():
        session_snap, cards, watch = dashboard_rows(
            app.state.store,
            app.state.provider,
            app.state.settings,
            app.state.calendar,
            live_cache=app.state.live_quotes,
        )
        return {
            "session": {
                "state": session_snap.state.value,
                "label": session_snap.label,
                "allows_live": session_snap.allows_live,
                "detail": session_snap.detail,
                "calendar": app.state.calendar.source,
            },
            "indices": [row for row in cards if row["role"] == "headline"],
            "sectors": [row for row in cards if row["role"] == "sector"],
            "watchlist": watch,
        }

    @app.get("/api/instruments/search")
    def search(q: str = ""):
        rows = app.state.store.search(q)
        return [
            {
                "id": row.id,
                "exchange": row.exchange,
                "tradingsymbol": row.tradingsymbol,
                "name": row.name,
            }
            for row in rows
        ]

    @app.get("/api/watchlists")
    def watchlists():
        return [
            {
                "id": item.id,
                "name": item.name,
                "items": [
                    {
                        "instrument_id": entry.instrument_id,
                        "exchange": entry.exchange,
                        "tradingsymbol": entry.tradingsymbol,
                        "position": entry.position,
                    }
                    for entry in item.items
                ],
            }
            for item in app.state.store.list_watchlists()
        ]

    @app.post("/api/watchlists", status_code=201)
    def create_watchlist(body: WatchlistIn):
        watchlist = app.state.store.create_watchlist(body.name)
        return {"id": watchlist.id, "name": watchlist.name, "items": []}

    @app.delete("/api/watchlists/{watchlist_id}")
    def delete_watchlist(watchlist_id: int):
        app.state.store.delete_watchlist(watchlist_id)
        return {"ok": True}

    @app.post("/api/watchlists/{watchlist_id}/items")
    def add_item(watchlist_id: int, body: WatchItemIn):
        exchange = body.exchange.strip().upper()
        symbol = body.tradingsymbol.strip().upper()
        if (
            app.state.store.get(exchange, symbol) is None
            and app.state.provider.name == "simulated"
        ):
            _add_simulated_symbol(app.state.store, exchange, symbol)
        try:
            item = app.state.store.add_item(watchlist_id, exchange, symbol)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        row = app.state.store.get(exchange, symbol)
        if row is not None and row.instrument_token is not None:
            app.state.provider.subscribe({row.instrument_token: (exchange, symbol)})
        return {
            "instrument_id": item.instrument_id,
            "exchange": item.exchange,
            "tradingsymbol": item.tradingsymbol,
        }

    @app.delete("/api/watchlists/{watchlist_id}/items/{instrument_id}")
    def remove_item(watchlist_id: int, instrument_id: int):
        app.state.store.remove_item(watchlist_id, instrument_id)
        return {"ok": True}

    @app.get("/api/candles")
    def candles(
        exchange: str = "",
        tradingsymbol: str = "",
        instrument: str = "",
        timeframe: str = "5m",
        from_ts: str | None = Query(default=None, alias="from"),
        to_ts: str | None = Query(default=None, alias="to"),
    ):
        if timeframe not in VALID_TIMEFRAMES:
            raise HTTPException(
                status_code=400,
                detail="timeframe must be 1m, 3m, 5m, 15m, 30m, 1h, 4h, or 1d",
            )
        if instrument and ":" in instrument:
            ex_part, sym_part = instrument.split(":", 1)
        else:
            ex_part, sym_part = exchange, tradingsymbol
        ex_clean = ex_part.strip().upper()
        sym_clean = sym_part.strip().upper()
        row = app.state.store.get(ex_clean, sym_clean)
        if row is None or row.instrument_token is None:
            raise HTTPException(status_code=404, detail="instrument is not in the dump")

        end = _parse_ts(to_ts) or datetime.now(IST)
        start = _parse_ts(from_ts) or (end - timedelta(days=5 if timeframe != "1d" else 120))
        cached = _load_or_build_candles(
            app.state.store,
            app.state.provider,
            row.id,
            row.instrument_token,
            timeframe,
            start,
            end,
        )
        return {
            "exchange": ex_clean,
            "tradingsymbol": sym_clean,
            "timeframe": timeframe,
            "candles": [
                {
                    "time": int(bar.open_time.timestamp()),
                    "open": dec_str(bar.open),
                    "high": dec_str(bar.high),
                    "low": dec_str(bar.low),
                    "close": dec_str(bar.close),
                    "volume": dec_str(bar.volume),
                    "is_gap": bar.is_gap,
                    "has_gap": bar.has_gap,
                    "source": bar.source,
                }
                for bar in cached
                if not bar.is_gap
            ],
        }

    @app.get("/auth/kite/login")
    def kite_login():
        current = app.state.provider
        if not isinstance(current, KiteProvider):
            raise HTTPException(status_code=400, detail="DATA_PROVIDER is not kite")
        if not current.api_key or not current.api_secret:
            raise HTTPException(status_code=400, detail="Kite API key is not configured")
        return RedirectResponse(current.login_url())

    @app.get("/callback")
    def kite_callback(request_token: str = "", status: str = ""):
        current = app.state.provider
        if not isinstance(current, KiteProvider):
            raise HTTPException(status_code=400, detail="DATA_PROVIDER is not kite")
        if status != "success" or not request_token:
            raise HTTPException(status_code=400, detail="Kite login was not completed")
        token, user_id, expiry = current.exchange(request_token)
        blob = encrypt_token(app.state.settings.app_secret, token)
        now = datetime.now(IST)
        app.state.store.save_session("kite", user_id, blob, now, expiry)
        log.info("Kite session stored for user %s until %s", user_id, expiry.isoformat())
        _bootstrap(app.state.store, current)
        _start_provider_stream(app)
        return RedirectResponse(app.state.settings.frontend_origin)

    @app.websocket("/ws/market")
    async def market_ws(socket: WebSocket):
        await socket.accept()
        queue: asyncio.Queue = asyncio.Queue(maxsize=200)
        app.state.hub.clients.add(queue)
        try:
            session_snap, cards, watch = dashboard_rows(
                app.state.store,
                app.state.provider,
                app.state.settings,
                app.state.calendar,
                live_cache=app.state.live_quotes,
            )
            await socket.send_json(
                {
                    "type": "snapshot",
                    "session": {
                        "state": session_snap.state.value,
                        "label": session_snap.label,
                        "allows_live": session_snap.allows_live,
                        "detail": session_snap.detail,
                        "calendar": app.state.calendar.source,
                    },
                    "indices": [row for row in cards if row["role"] == "headline"],
                    "sectors": [row for row in cards if row["role"] == "sector"],
                    "watchlist": watch,
                }
            )
            while True:
                message = await queue.get()
                await socket.send_json(message)
        except WebSocketDisconnect:
            return
        finally:
            app.state.hub.clients.discard(queue)

    return app


def _load_or_build_candles(
    store: MemoryStore,
    provider,
    instrument_id: int,
    instrument_token: int,
    timeframe: str,
    start: datetime,
    end: datetime,
) -> list[Bar]:
    cached = store.load_candles(instrument_id, timeframe, start, end)
    if cached:
        return cached
    if timeframe in RESAMPLE_TIMEFRAMES:
        minute_bars = store.load_candles(instrument_id, "1m", start, end)
        if not minute_bars and provider.status().connected:
            raw_min = provider.historical(instrument_token, start, end, "minute")
            minute_bars = _records_to_bars(raw_min)
            if minute_bars:
                store.save_candles(instrument_id, "1m", minute_bars)
        if minute_bars:
            resampled = resample(minute_bars, timeframe)
            if resampled:
                store.save_candles(instrument_id, timeframe, resampled)
            return resampled
    if not provider.status().connected or timeframe not in INTERVALS:
        return []
    raw = provider.historical(instrument_token, start, end, INTERVALS[timeframe])
    bars = _records_to_bars(raw)
    if bars:
        store.save_candles(instrument_id, timeframe, bars)
    return bars


def _records_to_bars(raw) -> list[Bar]:
    return [
        Bar(
            open_time=item.open_time,
            open=item.open,
            high=item.high,
            low=item.low,
            close=item.close,
            volume=item.volume,
            is_gap=item.open is None,
            source=item.source,
        )
        for item in raw
    ]


def _parse_ts(text: str | None) -> datetime | None:
    if not text:
        return None
    parsed = datetime.fromisoformat(text)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=IST)


def active_subscriptions(store: MemoryStore) -> dict[int, tuple[str, str]]:
    subs: dict[int, tuple[str, str]] = {}
    for item in resolve(store.symbol_map()):
        if item.found and item.instrument_token is not None:
            subs[item.instrument_token] = (item.exchange, item.tradingsymbol)
    for watchlist in store.list_watchlists():
        for entry in watchlist.items:
            row = store.get(entry.exchange, entry.tradingsymbol)
            if row is not None and row.instrument_token is not None:
                subs[row.instrument_token] = (row.exchange, row.tradingsymbol)
    return subs


def _start_provider_stream(app: FastAPI) -> None:
    provider = app.state.provider
    if not provider.can_stream():
        return
    subs = active_subscriptions(app.state.store)
    if not subs:
        return

    def on_quotes(quotes: list[QuoteRecord]) -> None:
        _handle_stream_quotes(app, quotes)

    provider.start_stream(subs, on_quotes)


def _handle_stream_quotes(app: FastAPI, quotes: list[QuoteRecord]) -> None:
    now = datetime.now(IST)
    session = evaluate_session(now, app.state.calendar)
    settings: Settings = app.state.settings
    store: MemoryStore = app.state.store
    index_keys = {(item.exchange, item.tradingsymbol) for item in resolve(store.symbol_map())}
    tick_rows: list[tuple[int, QuoteRecord, str]] = []
    for quote in quotes:
        key = (quote.exchange, quote.tradingsymbol)
        app.state.live_quotes[key] = quote
        row = store.get(*key)
        if row is None:
            continue
        kind = "index" if key in index_keys else "equity"
        freshness = classify(
            now,
            quote.exchange_timestamp,
            session=session,
            kind=kind,
            provider_connected=True,
            source=quote.source,
            stale_index_seconds=settings.stale_index_seconds,
            stale_equity_seconds=settings.stale_equity_seconds,
            unavailable_seconds=settings.unavailable_seconds,
        )
        tick_rows.append((row.id, quote, freshness))
        if quote.last_price is not None and quote.exchange_timestamp is not None:
            closed = app.state.candle_builder.ingest(
                row.id,
                TickEvent(quote.last_price, quote.exchange_timestamp, quote.volume),
                source=quote.source,
            )
            if closed:
                store.save_candles(row.id, "1m", closed)
    if tick_rows:
        store.save_ticks(tick_rows)
    persist_quotes(
        store,
        quotes,
        now=now,
        session=session,
        settings=settings,
        provider_connected=True,
        index_keys=index_keys,
    )
    loop: asyncio.AbstractEventLoop | None = getattr(app.state, "loop", None)
    if loop is not None and not loop.is_closed():
        session_snap, cards, watch = dashboard_rows(
            store,
            app.state.provider,
            settings,
            app.state.calendar,
            live_cache=app.state.live_quotes,
        )
        _cache_redis(app, cards + watch)
        asyncio.run_coroutine_threadsafe(
            app.state.hub.publish(
                {
                    "type": "snapshot",
                    "session": {
                        "state": session_snap.state.value,
                        "label": session_snap.label,
                        "allows_live": session_snap.allows_live,
                        "detail": session_snap.detail,
                        "calendar": app.state.calendar.source,
                    },
                    "indices": [row for row in cards if row["role"] == "headline"],
                    "sectors": [row for row in cards if row["role"] == "sector"],
                    "watchlist": watch,
                }
            ),
            loop,
        )


def _open_store(settings: Settings) -> tuple[MemoryStore, str | None]:
    try:
        import psycopg
        from psycopg.rows import dict_row

        conn = psycopg.connect(
            settings.database_url,
            autocommit=True,
            connect_timeout=2,
            row_factory=dict_row,
        )
        migrate(conn)
        store = PostgresStore(conn)
        log.info("TimescaleDB schema ready")
        return store, None
    except Exception as exc:
        log.warning("Database unavailable (%s). Using an in-memory store.", type(exc).__name__)
        return MemoryStore(), type(exc).__name__


def _redis(settings: Settings):
    try:
        import redis

        client = redis.Redis.from_url(settings.redis_url, socket_connect_timeout=1)
        client.ping()
        return client
    except Exception:
        return None


def _saved_token(store: MemoryStore, settings: Settings) -> tuple[str | None, datetime | None]:
    saved = store.load_session()
    if saved is None or not settings.app_secret:
        return None, None
    blob, expiry, _user = saved
    try:
        return decrypt_token(settings.app_secret, blob), expiry
    except Exception:
        log.warning("Stored Kite session could not be decrypted")
        return None, None


def _bootstrap(store: MemoryStore, provider) -> None:
    status = provider.status()
    if not status.connected:
        return
    try:
        store.upsert_instruments(provider.instruments())
        store.ensure_watchlist()
    except Exception:
        log.exception("Instrument sync failed")


async def _poll(app: FastAPI) -> None:
    while True:
        try:
            session_snap, cards, watch = dashboard_rows(
                app.state.store,
                app.state.provider,
                app.state.settings,
                app.state.calendar,
                live_cache=app.state.live_quotes,
            )
            _cache_redis(app, cards + watch)
            await app.state.hub.publish(
                {
                    "type": "snapshot",
                    "session": {
                        "state": session_snap.state.value,
                        "label": session_snap.label,
                        "allows_live": session_snap.allows_live,
                        "detail": session_snap.detail,
                        "calendar": app.state.calendar.source,
                    },
                    "indices": [row for row in cards if row["role"] == "headline"],
                    "sectors": [row for row in cards if row["role"] == "sector"],
                    "watchlist": watch,
                }
            )
        except Exception:
            log.exception("quote poll failed")
        await asyncio.sleep(2)


def _cache_redis(app: FastAPI, rows: list[dict]) -> None:
    client = app.state.redis
    if client is None:
        return
    for row in rows:
        if row.get("last_price") is None:
            continue
        key = f"tick:latest:{row['exchange']}:{row['tradingsymbol']}"
        payload = json.dumps(row)
        client.set(key, payload)
        client.publish("ticks", payload)


app = create_app()


def _add_simulated_symbol(store: MemoryStore, exchange: str, symbol: str) -> None:
    token = 9_100_000_000 + (sum(ord(char) for char in f"{exchange}:{symbol}") % 1_000_000)
    store.upsert_instruments(
        [
            InstrumentRecord(
                exchange=exchange,
                tradingsymbol=symbol,
                name=symbol,
                instrument_token=token,
                exchange_token=None,
                instrument_type="EQ",
                segment="SIMULATED",
                tick_size=Decimal("0.05"),
                lot_size=1,
            )
        ]
    )


def _expiry_used_by_tests(now: datetime) -> datetime:
    return next_6am_ist(now)
