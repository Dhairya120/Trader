"""Development-only prices. They are a labelled walk, not a market feed."""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal

from ingest.candles import SESSION_END, SESSION_START
from market.session import IST
from market.universe import simulated_catalog

from providers.base import (
    CandleRecord,
    InstrumentRecord,
    ProviderStatus,
    QuoteCallback,
    QuoteRecord,
)
from providers.capabilities import ProviderCapabilityDescriptor, get_capability_descriptor
from providers.session_state import ProviderSessionState

# Round anchors so a glance cannot confuse them with a broker terminal.
_BASES: dict[str, Decimal] = {
    "NIFTY 50": Decimal("24000"),
    "NIFTY BANK": Decimal("52000"),
    "SENSEX": Decimal("79000"),
    "NIFTY IT": Decimal("38000"),
    "NIFTY FIN SERVICE": Decimal("25000"),
    "NIFTY AUTO": Decimal("22000"),
    "NIFTY PHARMA": Decimal("21000"),
    "NIFTY FMCG": Decimal("56000"),
    "NIFTY METAL": Decimal("9500"),
    "NIFTY ENERGY": Decimal("36000"),
    "NIFTY MIDCAP 100": Decimal("55000"),
    "NIFTY SMLCAP 100": Decimal("17000"),
}


class SimulatedProvider:
    name = "simulated"

    def volatility_index_symbol(self) -> tuple[str, str] | None:
        """Simulated development provider has no live volatility index."""
        return None

    def __init__(self) -> None:
        self._subscriptions: dict[int, tuple[str, str]] = {}

    def capabilities(self) -> ProviderCapabilityDescriptor:
        return get_capability_descriptor("simulated")

    def status(self) -> ProviderStatus:
        return ProviderStatus(
            provider=self.name,
            connected=True,
            message="SIMULATED data. Not exchange prices.",
            expires_at=None,
            session_state=ProviderSessionState.ACTIVE.value,
        )

    def instruments(self) -> list[InstrumentRecord]:
        rows: list[InstrumentRecord] = []
        for index, (exchange, symbol) in enumerate(simulated_catalog(), start=1):
            rows.append(
                InstrumentRecord(
                    exchange=exchange,
                    tradingsymbol=symbol,
                    name=symbol,
                    instrument_token=9_000_000_000 + index,
                    exchange_token=None,
                    instrument_type="INDEX",
                    segment="SIMULATED",
                    tick_size=Decimal("0.05"),
                    lot_size=1,
                )
            )
        return rows

    def quotes(self, keys: list[tuple[str, str]]) -> list[QuoteRecord]:
        now = datetime.now(IST)
        return [self._quote(exchange, symbol, now) for exchange, symbol in keys]

    def historical(
        self,
        instrument_token: int,
        start: datetime,
        end: datetime,
        interval: str,
    ) -> list[CandleRecord]:
        if interval not in {"minute", "5minute", "15minute", "60minute", "day"}:
            return []
        symbol = self._symbol_for_token(instrument_token) or f"SIM{instrument_token}"
        step = {
            "minute": 1,
            "5minute": 5,
            "15minute": 15,
            "60minute": 60,
            "day": 1440,
        }[interval]
        cursor = start.astimezone(IST)
        stop = end.astimezone(IST)
        bars: list[CandleRecord] = []
        while cursor <= stop and len(bars) < 2000:
            if interval == "day" or _in_session(cursor):
                price = _price(symbol, cursor)
                bars.append(
                    CandleRecord(
                        open_time=cursor,
                        open=price,
                        high=price + Decimal("0.5"),
                        low=price - Decimal("0.5"),
                        close=price,
                        volume=None,
                        source="simulated",
                    )
                )
            cursor += timedelta(minutes=step)
        return bars

    def can_stream(self) -> bool:
        return True

    def start_stream(
        self,
        subscriptions: dict[int, tuple[str, str]],
        on_quotes: QuoteCallback,
    ) -> None:
        self._subscriptions = dict(subscriptions)
        del on_quotes

    def subscribe(self, subscriptions: dict[int, tuple[str, str]]) -> None:
        self._subscriptions.update(subscriptions)

    def unsubscribe(self, tokens: list[int]) -> None:
        for token in tokens:
            self._subscriptions.pop(token, None)

    def stop_stream(self) -> None:
        self._subscriptions.clear()

    def _quote(self, exchange: str, symbol: str, now: datetime) -> QuoteRecord:
        price = _price(symbol, now)
        base = _BASES.get(symbol, Decimal("1000"))
        return QuoteRecord(
            exchange=exchange,
            tradingsymbol=symbol,
            instrument_token=self._token_for(symbol),
            last_price=price,
            open=base,
            high=base + Decimal("2.5"),
            low=base - Decimal("2.5"),
            prev_close=base,
            volume=None,
            source="simulated",
            exchange_timestamp=now,
            received_at=now,
        )

    def _token_for(self, symbol: str) -> int | None:
        for index, (_exchange, name) in enumerate(simulated_catalog(), start=1):
            if name == symbol:
                return 9_000_000_000 + index
        return None

    def _symbol_for_token(self, token: int) -> str | None:
        for index, (_exchange, name) in enumerate(simulated_catalog(), start=1):
            if 9_000_000_000 + index == token:
                return name
        return None


def _in_session(moment: datetime) -> bool:
    clock = moment.astimezone(IST).time()
    return SESSION_START <= clock < SESSION_END


def _price(symbol: str, moment: datetime) -> Decimal:
    base = _BASES.get(symbol)
    if base is None:
        base = Decimal(1000 + (sum(ord(char) for char in symbol) % 500))
    step = int(moment.timestamp() // 60) % 11 - 5
    return base + Decimal(step) * Decimal("0.5")
