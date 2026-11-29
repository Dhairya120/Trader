"""Quote assembly shared by REST and the WebSocket."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from ingest.freshness import classify, value_label
from market.session import IST, Calendar, SessionSnapshot, evaluate_session
from market.universe import ResolvedSymbol, resolve
from providers.base import QuoteRecord

from app.config import Settings
from app.store import MemoryStore


def dec_str(value: Decimal | None) -> str | None:
    if value is None:
        return None
    return format(value, "f")


def change_of(last: Decimal | None, prev: Decimal | None) -> tuple[Decimal | None, Decimal | None]:
    if last is None or prev is None:
        return None, None
    delta = last - prev
    if prev == 0:
        return delta, None
    return delta, (delta / prev * Decimal("100")).quantize(Decimal("0.01"))


def public_quote(
    quote: QuoteRecord | None,
    resolved: ResolvedSymbol,
    *,
    now: datetime,
    session: SessionSnapshot,
    settings: Settings,
    provider_connected: bool,
    kind: str,
) -> dict:
    if quote is None or not resolved.found:
        freshness = "UNAVAILABLE"
        return {
            "exchange": resolved.exchange,
            "tradingsymbol": resolved.tradingsymbol,
            "label": resolved.label,
            "role": resolved.role,
            "last_price": None,
            "change": None,
            "change_pct": None,
            "open": None,
            "high": None,
            "low": None,
            "prev_close": None,
            "volume": None,
            "source": None,
            "exchange_timestamp": None,
            "received_at": None,
            "freshness": freshness,
            "value_label": "last_known",
            "session_state": session.state.value,
            "reason": None if resolved.found else "Symbol was not in the instrument dump",
        }
    freshness = classify(
        now,
        quote.exchange_timestamp,
        session=session,
        kind=kind,
        provider_connected=provider_connected,
        source=quote.source,
        stale_index_seconds=settings.stale_index_seconds,
        stale_equity_seconds=settings.stale_equity_seconds,
        unavailable_seconds=settings.unavailable_seconds,
    )
    delta, pct = change_of(quote.last_price, quote.prev_close)
    return {
        "exchange": quote.exchange,
        "tradingsymbol": quote.tradingsymbol,
        "label": resolved.label,
        "role": resolved.role,
        "instrument_token": quote.instrument_token,
        "last_price": dec_str(quote.last_price),
        "change": dec_str(delta),
        "change_pct": dec_str(pct),
        "open": dec_str(quote.open),
        "high": dec_str(quote.high),
        "low": dec_str(quote.low),
        "prev_close": dec_str(quote.prev_close),
        "volume": dec_str(quote.volume),
        "source": quote.source,
        "exchange_timestamp": _iso(quote.exchange_timestamp),
        "received_at": _iso(quote.received_at),
        "freshness": freshness,
        "value_label": value_label(session, freshness),
        "session_state": session.state.value,
        "reason": None,
    }


def persist_quotes(
    store: MemoryStore,
    quotes: list[QuoteRecord],
    *,
    now: datetime,
    session: SessionSnapshot,
    settings: Settings,
    provider_connected: bool,
    index_keys: set[tuple[str, str]],
) -> None:
    """Persist latest quotes into `last_quotes` so restarts preserve last known values."""
    for quote in quotes:
        row = store.get(quote.exchange, quote.tradingsymbol)
        if row is None:
            continue
        kind = "index" if (quote.exchange, quote.tradingsymbol) in index_keys else "equity"
        freshness = classify(
            now,
            quote.exchange_timestamp,
            session=session,
            kind=kind,
            provider_connected=provider_connected,
            source=quote.source,
            stale_index_seconds=settings.stale_index_seconds,
            stale_equity_seconds=settings.stale_equity_seconds,
            unavailable_seconds=settings.unavailable_seconds,
        )
        delta, pct = change_of(quote.last_price, quote.prev_close)
        store.save_quote(
            row.id,
            last_price=quote.last_price,
            open_=quote.open,
            high=quote.high,
            low=quote.low,
            prev_close=quote.prev_close,
            volume=quote.volume,
            change=delta,
            change_pct=pct,
            source=quote.source,
            exchange_timestamp=quote.exchange_timestamp,
            received_at=quote.received_at,
            freshness=freshness,
        )


def dashboard_rows(
    store: MemoryStore,
    provider,
    settings: Settings,
    calendar: Calendar,
    extra_keys: list[tuple[str, str]] | None = None,
    live_cache: dict[tuple[str, str], QuoteRecord] | None = None,
    now: datetime | None = None,
) -> tuple[SessionSnapshot, list[dict], list[dict]]:
    now = (now or datetime.now(IST)).astimezone(IST)
    session = evaluate_session(now, calendar)
    status = provider.status()
    resolved = resolve(store.symbol_map())
    index_keys = {(item.exchange, item.tradingsymbol) for item in resolved if item.found}
    keys = [key for key in index_keys]
    for watchlist in store.list_watchlists():
        for item in watchlist.items:
            key = (item.exchange, item.tradingsymbol)
            if key not in keys:
                keys.append(key)
    for key in extra_keys or []:
        if key not in keys and store.get(*key) is not None:
            keys.append(key)

    by_key: dict[tuple[str, str], QuoteRecord] = store.load_quotes(keys)
    if live_cache and getattr(status, "session_state", None) != "NOT_CONFIGURED":
        for key, quote in live_cache.items():
            if key in keys:
                by_key[key] = quote

    if status.connected and keys:
        missing_or_rest = [
            key
            for key in keys
            if provider.name == "simulated"
            or (session.allows_live and key not in (live_cache or {}))
            or (not session.allows_live and key not in by_key)
        ]
        if missing_or_rest:
            try:
                fetched = provider.quotes(missing_or_rest)
            except Exception as exc:
                import logging

                logging.getLogger(__name__).warning("Quote fetch failed: %s", type(exc).__name__)
                fetched = []
            for quote in fetched:
                by_key[(quote.exchange, quote.tradingsymbol)] = quote
            if fetched:
                persist_quotes(
                    store,
                    fetched,
                    now=now,
                    session=session,
                    settings=settings,
                    provider_connected=provider.status().connected,
                    index_keys=index_keys,
                )

    provider_ok = provider.status().connected
    cards = [
        public_quote(
            by_key.get((item.exchange, item.tradingsymbol)),
            item,
            now=now,
            session=session,
            settings=settings,
            provider_connected=provider_ok,
            kind="index",
        )
        for item in resolved
    ]
    watch_rows: list[dict] = []
    for watchlist in store.list_watchlists():
        for item in watchlist.items:
            quote = by_key.get((item.exchange, item.tradingsymbol))
            fake = ResolvedSymbol(
                item.exchange,
                item.tradingsymbol,
                item.tradingsymbol,
                "watch",
                None,
                True,
            )
            row = public_quote(
                quote,
                fake,
                now=now,
                session=session,
                settings=settings,
                provider_connected=provider_ok,
                kind="equity",
            )
            row["instrument_id"] = item.instrument_id
            row["watchlist_id"] = watchlist.id
            watch_rows.append(row)
    return session, cards, watch_rows


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.isoformat()
