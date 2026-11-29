"""Kite Connect adapter. This is the only module that talks to Kite."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from datetime import datetime, timedelta
from decimal import Decimal

from market.session import IST

from providers.base import (
    CandleRecord,
    InstrumentRecord,
    ProviderStatus,
    QuoteCallback,
    QuoteRecord,
)
from providers.capabilities import ProviderCapabilityDescriptor, get_capability_descriptor
from providers.session_state import ProviderSessionState, evaluate_provider_session_state

log = logging.getLogger(__name__)

_MAX_WS_INSTRUMENTS = 3000
_MAX_QUOTE_KEYS = 500
_HISTORICAL_SPAN_DAYS: dict[str, int] = {
    "minute": 55,
    "3minute": 90,
    "5minute": 90,
    "10minute": 90,
    "15minute": 170,
    "30minute": 170,
    "60minute": 350,
    "day": 1800,
}


class _RateLimiter:
    """Simple monotonic rate limiter for Kite REST endpoints."""

    def __init__(self, calls_per_second: float) -> None:
        self._interval = 1.0 / calls_per_second
        self._lock = threading.Lock()
        self._last = 0.0

    def wait(self) -> None:
        with self._lock:
            now = time.monotonic()
            remaining = self._interval - (now - self._last)
            if remaining > 0:
                time.sleep(remaining)
            self._last = time.monotonic()


class KiteProvider:
    name = "kite"

    def volatility_index_symbol(self) -> tuple[str, str] | None:
        """Kite Connect exchange and tradingsymbol for India VIX."""
        return ("NSE", "INDIA VIX")

    def __init__(
        self,
        api_key: str,
        api_secret: str,
        access_token: str | None,
        expires_at: datetime | None,
        on_session_invalid: Callable[[], None] | None = None,
    ) -> None:
        self.api_key = api_key
        self.api_secret = api_secret
        self.access_token = access_token
        self.expires_at = expires_at
        self.on_session_invalid = on_session_invalid
        self.last_error: str | None = None
        self._quote_limiter = _RateLimiter(1.0)
        self._historical_limiter = _RateLimiter(3.0)
        self._stream_lock = threading.Lock()
        self._ticker = None
        self._ws = None
        self._subscriptions: dict[int, tuple[str, str]] = {}
        self._on_quotes: QuoteCallback | None = None

    def capabilities(self) -> ProviderCapabilityDescriptor:
        if not self.api_key or not self.api_secret:
            return get_capability_descriptor("unconfigured")
        return get_capability_descriptor("kite")

    def status(self, now: datetime | None = None) -> ProviderStatus:
        cur = (now or datetime.now(IST)).astimezone(IST)
        state = evaluate_provider_session_state(
            has_credentials=bool(self.api_key and self.api_secret),
            has_token=bool(self.access_token),
            expires_at=self.expires_at,
            last_error=self.last_error,
            now=cur,
            requires_login=True,
        )
        if state == ProviderSessionState.NOT_CONFIGURED:
            return ProviderStatus(
                self.name,
                False,
                "Provider API keys not configured. Add credentials to .env, then log in.",
                last_error=self.last_error,
                session_state=state.value,
            )
        if state == ProviderSessionState.ERROR:
            return ProviderStatus(
                self.name,
                False,
                self.last_error or "Provider session error — re-authenticate or check credentials.",
                self.expires_at,
                last_error=self.last_error,
                session_state=state.value,
            )
        if state in {ProviderSessionState.LOGGED_OUT, ProviderSessionState.EXPIRED}:
            msg = (
                "logged out — log in to start session"
                if state == ProviderSessionState.LOGGED_OUT
                else "session expired — log in"
            )
            return ProviderStatus(
                self.name,
                False,
                msg,
                self.expires_at,
                last_error=self.last_error,
                session_state=state.value,
            )
        return ProviderStatus(
            self.name,
            True,
            "Kite session active",
            self.expires_at,
            last_error=self.last_error,
            session_state=state.value,
        )

    def login_url(self) -> str:
        client = self._client()
        return client.login_url()

    def exchange(self, request_token: str) -> tuple[str, str | None, datetime]:
        client = self._client()
        session = client.generate_session(request_token, api_secret=self.api_secret)
        token = session["access_token"]
        self.access_token = token
        expiry = next_6am_ist(datetime.now(IST))
        self.expires_at = expiry
        self.last_error = None
        return token, session.get("user_id"), expiry

    def invalidate_session(self, reason: str) -> None:
        self.access_token = None
        self.last_error = reason
        if self.on_session_invalid is not None:
            try:
                self.on_session_invalid()
            except Exception:
                log.exception("Failed to persist Kite session invalidation")
        self.stop_stream()

    def instruments(self) -> list[InstrumentRecord]:
        self._require_session()
        client = self._authed()
        rows: list[InstrumentRecord] = []
        try:
            for exchange in ("NSE", "BSE"):
                for raw in client.instruments(exchange):
                    rows.append(_instrument(raw))
        except Exception as exc:
            self._handle_api_error(exc)
            raise
        self.last_error = None
        return rows

    def quotes(self, keys: list[tuple[str, str]]) -> list[QuoteRecord]:
        self._require_session()
        if not keys:
            return []
        client = self._authed()
        quotes: list[QuoteRecord] = []
        for offset in range(0, len(keys), _MAX_QUOTE_KEYS):
            chunk = keys[offset : offset + _MAX_QUOTE_KEYS]
            query = [f"{exchange}:{symbol}" for exchange, symbol in chunk]
            self._quote_limiter.wait()
            try:
                payload = client.quote(query)
            except Exception as exc:
                self._handle_api_error(exc)
                raise
            received = datetime.now(IST)
            for key in query:
                row = payload.get(key)
                if not row:
                    continue
                exchange, symbol = key.split(":", 1)
                quotes.append(_quote_from_rest(exchange, symbol, row, received))
        self.last_error = None
        return quotes

    def historical(
        self,
        instrument_token: int,
        start: datetime,
        end: datetime,
        interval: str,
    ) -> list[CandleRecord]:
        self._require_session()
        client = self._authed()
        span_days = _HISTORICAL_SPAN_DAYS.get(interval, 55)
        candles: list[CandleRecord] = []
        cursor = start
        while cursor < end:
            chunk_end = min(end, cursor + timedelta(days=span_days))
            self._historical_limiter.wait()
            try:
                rows = client.historical_data(instrument_token, cursor, chunk_end, interval)
            except Exception as exc:
                self._handle_api_error(exc)
                raise
            for row in rows:
                candles.append(
                    CandleRecord(
                        open_time=_aware(row["date"]) or datetime.now(IST),
                        open=_dec(row.get("open")),
                        high=_dec(row.get("high")),
                        low=_dec(row.get("low")),
                        close=_dec(row.get("close")),
                        volume=_dec(row.get("volume")),
                        source="kite",
                    )
                )
            cursor = chunk_end + timedelta(seconds=1)
        self.last_error = None
        return candles

    def can_stream(self) -> bool:
        return self.status().connected

    def start_stream(
        self,
        subscriptions: dict[int, tuple[str, str]],
        on_quotes: QuoteCallback,
    ) -> None:
        if not self.status().connected:
            return
        with self._stream_lock:
            self._subscriptions = dict(list(subscriptions.items())[:_MAX_WS_INSTRUMENTS])
            self._on_quotes = on_quotes
            if self._ticker is not None:
                self._resubscribe_locked()
                return
            ticker_cls = _kite_ticker_cls()
            ticker = ticker_cls(
                self.api_key,
                self.access_token,
                reconnect=True,
                reconnect_max_tries=50,
                reconnect_max_delay=30,
            )

            def on_connect(ws, _response) -> None:
                with self._stream_lock:
                    self._ws = ws
                    self.last_error = None
                    tokens = list(self._subscriptions.keys())
                    if tokens:
                        ws.subscribe(tokens)
                        ws.set_mode(ws.MODE_QUOTE, tokens)

            def on_ticks(_ws, ticks: list[dict]) -> None:
                received = datetime.now(IST)
                parsed: list[QuoteRecord] = []
                with self._stream_lock:
                    sub_map = dict(self._subscriptions)
                    callback = self._on_quotes
                for tick in ticks:
                    quote = normalize_tick(tick, sub_map, received)
                    if quote is not None:
                        parsed.append(quote)
                if parsed and callback is not None:
                    callback(parsed)

            def on_error(_ws, code, reason) -> None:
                text = f"WebSocket error {code}: {reason}"
                log.warning(text)
                self.last_error = text
                if _is_token_failure(code, reason):
                    self.invalidate_session("session expired — log in")

            def on_close(_ws, code, reason) -> None:
                with self._stream_lock:
                    self._ws = None
                if code != 1000:
                    self.last_error = f"WebSocket closed ({code}): {reason}"
                if _is_token_failure(code, reason):
                    self.invalidate_session("session expired — log in")

            ticker.on_connect = on_connect
            ticker.on_ticks = on_ticks
            ticker.on_error = on_error
            ticker.on_close = on_close
            self._ticker = ticker
            ticker.connect(threaded=True)

    def subscribe(self, subscriptions: dict[int, tuple[str, str]]) -> None:
        if not subscriptions:
            return
        with self._stream_lock:
            for token, pair in subscriptions.items():
                if (
                    len(self._subscriptions) >= _MAX_WS_INSTRUMENTS
                    and token not in self._subscriptions
                ):
                    log.warning("Skipping subscription %s: WebSocket instrument cap reached", token)
                    continue
                self._subscriptions[token] = pair
            if self._ws is not None:
                tokens = list(subscriptions.keys())
                self._ws.subscribe(tokens)
                self._ws.set_mode(self._ws.MODE_QUOTE, tokens)

    def unsubscribe(self, tokens: list[int]) -> None:
        if not tokens:
            return
        with self._stream_lock:
            for token in tokens:
                self._subscriptions.pop(token, None)
            if self._ws is not None:
                self._ws.unsubscribe(tokens)

    def stop_stream(self) -> None:
        with self._stream_lock:
            ticker = self._ticker
            self._ticker = None
            self._ws = None
        if ticker is not None:
            try:
                ticker.close()
            except Exception:
                log.debug("Ignoring error closing KiteTicker", exc_info=True)

    def _resubscribe_locked(self) -> None:
        if self._ws is not None and self._subscriptions:
            tokens = list(self._subscriptions.keys())
            self._ws.subscribe(tokens)
            self._ws.set_mode(self._ws.MODE_QUOTE, tokens)

    def _handle_api_error(self, exc: Exception) -> None:
        if _is_token_exception(exc):
            self.invalidate_session("session expired — log in")
        else:
            self.last_error = f"{type(exc).__name__}: {exc}"

    def _require_session(self) -> None:
        if not self.status().connected:
            raise PermissionError(self.status().message)

    def _client(self):
        kite_cls = _kite_connect_cls()
        if not self.api_key:
            raise PermissionError("Kite API key is not configured")
        return kite_cls(api_key=self.api_key)

    def _authed(self):
        client = self._client()
        client.set_access_token(self.access_token)
        return client


def normalize_tick(
    raw: dict,
    subscriptions: dict[int, tuple[str, str]],
    received: datetime,
) -> QuoteRecord | None:
    """Convert a Kite WebSocket packet into QuoteRecord. Heartbeats return None."""
    token = raw.get("instrument_token")
    last_price = _dec(raw.get("last_price"))
    stamp = raw.get("exchange_timestamp") or raw.get("last_trade_time")
    if token is None or last_price is None or stamp is None:
        return None
    pair = subscriptions.get(int(token))
    if pair is None:
        return None
    exchange, symbol = pair
    ohlc = raw.get("ohlc") or {}
    return QuoteRecord(
        exchange=exchange,
        tradingsymbol=symbol,
        instrument_token=int(token),
        last_price=last_price,
        open=_dec(ohlc.get("open")),
        high=_dec(ohlc.get("high")),
        low=_dec(ohlc.get("low")),
        prev_close=_dec(ohlc.get("close")),
        volume=_dec(raw.get("volume_traded") or raw.get("volume")),
        source="kite",
        exchange_timestamp=_aware(stamp),
        received_at=received,
    )


def _quote_from_rest(exchange: str, symbol: str, row: dict, received: datetime) -> QuoteRecord:
    ohlc = row.get("ohlc") or {}
    stamp = row.get("timestamp") or row.get("last_trade_time")
    return QuoteRecord(
        exchange=exchange,
        tradingsymbol=symbol,
        instrument_token=row.get("instrument_token"),
        last_price=_dec(row.get("last_price")),
        open=_dec(ohlc.get("open")),
        high=_dec(ohlc.get("high")),
        low=_dec(ohlc.get("low")),
        prev_close=_dec(ohlc.get("close")),
        volume=_dec(row.get("volume")),
        source="kite",
        exchange_timestamp=_aware(stamp),
        received_at=received,
    )


def _kite_connect_cls():
    from kiteconnect import KiteConnect

    return KiteConnect


def _kite_ticker_cls():
    from kiteconnect import KiteTicker

    return KiteTicker


def _is_token_exception(exc: Exception) -> bool:
    name = type(exc).__name__
    text = str(exc).lower()
    return name == "TokenException" or "token" in text and ("expired" in text or "invalid" in text)


def _is_token_failure(code: object, reason: object) -> bool:
    text = str(reason or "").lower()
    return code == 403 or "403" in text or "token" in text


def next_6am_ist(now: datetime) -> datetime:
    expiry = now.astimezone(IST).replace(hour=6, minute=0, second=0, microsecond=0)
    if expiry <= now.astimezone(IST):
        expiry += timedelta(days=1)
    return expiry


def _instrument(raw: dict) -> InstrumentRecord:
    raw_ext = raw.get("exchange_token")
    return InstrumentRecord(
        exchange=raw.get("exchange") or "",
        tradingsymbol=raw.get("tradingsymbol") or "",
        name=raw.get("name") or None,
        instrument_token=raw.get("instrument_token"),
        exchange_token=str(raw_ext) if raw_ext is not None else None,
        instrument_type=raw.get("instrument_type"),
        segment=raw.get("segment"),
        tick_size=_dec(raw.get("tick_size")),
        lot_size=raw.get("lot_size"),
    )


def _dec(value: object) -> Decimal | None:
    if value is None or value == "":
        return None
    return Decimal(str(value))


def _aware(value: object) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=IST)
    text = str(value)
    if not text:
        return None
    parsed = datetime.fromisoformat(text)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=IST)
