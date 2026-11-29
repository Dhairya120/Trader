"""Shared provider types. Kite field names do not leave providers/kite."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any, Protocol

from providers.session_state import ProviderSessionState


@dataclass(frozen=True)
class ProviderStatus:
    provider: str
    connected: bool
    message: str
    expires_at: datetime | None = None
    last_error: str | None = None
    session_state: str = ProviderSessionState.NOT_CONFIGURED.value


@dataclass(frozen=True)
class InstrumentRecord:
    exchange: str
    tradingsymbol: str
    name: str | None
    instrument_token: int | None
    exchange_token: str | None
    instrument_type: str | None
    segment: str | None
    tick_size: Decimal | None
    lot_size: int | None


@dataclass(frozen=True)
class QuoteRecord:
    exchange: str
    tradingsymbol: str
    instrument_token: int | None
    last_price: Decimal | None
    open: Decimal | None
    high: Decimal | None
    low: Decimal | None
    prev_close: Decimal | None
    volume: Decimal | None
    source: str
    exchange_timestamp: datetime | None
    received_at: datetime


@dataclass(frozen=True)
class CandleRecord:
    open_time: datetime
    open: Decimal | None
    high: Decimal | None
    low: Decimal | None
    close: Decimal | None
    volume: Decimal | None
    source: str


QuoteCallback = Callable[[list[QuoteRecord]], None]


class MarketDataProvider(Protocol):
    name: str

    def status(self) -> ProviderStatus: ...

    def instruments(self) -> list[InstrumentRecord]: ...

    def quotes(self, keys: list[tuple[str, str]]) -> list[QuoteRecord]: ...

    def historical(
        self,
        instrument_token: int,
        start: datetime,
        end: datetime,
        interval: str,
    ) -> list[CandleRecord]: ...

    def can_stream(self) -> bool: ...

    def start_stream(
        self,
        subscriptions: dict[int, tuple[str, str]],
        on_quotes: QuoteCallback,
    ) -> None: ...

    def subscribe(self, subscriptions: dict[int, tuple[str, str]]) -> None: ...

    def unsubscribe(self, tokens: list[int]) -> None: ...

    def stop_stream(self) -> None: ...

    def volatility_index_symbol(self) -> tuple[str, str] | None: ...


def resolve_volatility_index_symbol(provider: Any) -> tuple[str, str] | None:
    """Return the provider-specific (exchange, tradingsymbol) volatility index, or None."""
    fn = getattr(provider, "volatility_index_symbol", None)
    return fn() if callable(fn) else None
