"""Build 1-minute session bars from ticks. Missing minutes stay gaps."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal

from market.session import IST

SESSION_START = time(9, 15)
SESSION_END = time(15, 30)


@dataclass(frozen=True)
class TickEvent:
    price: Decimal
    exchange_timestamp: datetime
    volume: Decimal | None = None


@dataclass(frozen=True)
class Bar:
    open_time: datetime
    open: Decimal | None
    high: Decimal | None
    low: Decimal | None
    close: Decimal | None
    volume: Decimal | None
    is_gap: bool
    has_gap: bool = False
    source: str = "ticks"


def session_minute_starts(session_date: date) -> list[datetime]:
    """09:15 through 15:29 IST. The 15:30 print is the close, not a new minute."""
    start = datetime.combine(session_date, SESSION_START, tzinfo=IST)
    end = datetime.combine(session_date, SESSION_END, tzinfo=IST)
    out: list[datetime] = []
    cursor = start
    while cursor < end:
        out.append(cursor)
        cursor += timedelta(minutes=1)
    return out


def build_minute_bars(
    session_date: date,
    ticks: list[TickEvent],
    *,
    source: str = "ticks",
) -> list[Bar]:
    starts = session_minute_starts(session_date)
    grouped: dict[datetime, list[TickEvent]] = {start: [] for start in starts}
    for tick in sorted(ticks, key=lambda item: item.exchange_timestamp):
        stamp = tick.exchange_timestamp.astimezone(IST).replace(second=0, microsecond=0)
        if stamp in grouped:
            grouped[stamp].append(tick)
    bars: list[Bar] = []
    for start, group in grouped.items():
        if not group:
            bars.append(
                Bar(start, None, None, None, None, None, True, False, source)
            )
            continue
        prices = [item.price for item in group]
        volumes = [item.volume for item in group if item.volume is not None]
        bars.append(
            Bar(
                open_time=start,
                open=prices[0],
                high=max(prices),
                low=min(prices),
                close=prices[-1],
                volume=sum(volumes, Decimal("0")) if volumes else None,
                is_gap=False,
                has_gap=False,
                source=source,
            )
        )
    return bars


class LiveCandleBuilder:
    """Incrementally aggregates live ticks into 1-minute session bars."""

    def __init__(self) -> None:
        self._bars: dict[tuple[int, datetime], Bar] = {}
        self._last_minute: dict[int, datetime] = {}

    def ingest(
        self,
        instrument_id: int,
        tick: TickEvent,
        *,
        source: str = "ticks",
    ) -> list[Bar]:
        """Update the current minute bar and emit any newly closed/gap bars."""
        ist_stamp = tick.exchange_timestamp.astimezone(IST)
        clock = ist_stamp.time()
        if clock < SESSION_START or clock >= SESSION_END:
            return []
        minute = ist_stamp.replace(second=0, microsecond=0)
        completed: list[Bar] = []
        prev_minute = self._last_minute.get(instrument_id)
        if prev_minute is not None and prev_minute < minute:
            prev_bar = self._bars.get((instrument_id, prev_minute))
            if prev_bar is not None:
                completed.append(prev_bar)
            if prev_minute.date() == minute.date():
                cursor = prev_minute + timedelta(minutes=1)
                while cursor < minute:
                    gap = Bar(cursor, None, None, None, None, None, True, False, source)
                    self._bars[(instrument_id, cursor)] = gap
                    completed.append(gap)
                    cursor += timedelta(minutes=1)
        key = (instrument_id, minute)
        existing = self._bars.get(key)
        if existing is None or existing.is_gap:
            bar = Bar(
                open_time=minute,
                open=tick.price,
                high=tick.price,
                low=tick.price,
                close=tick.price,
                volume=tick.volume,
                is_gap=False,
                has_gap=False,
                source=source,
            )
        else:
            vol = existing.volume
            if tick.volume is not None:
                vol = (vol or Decimal("0")) + tick.volume
            bar = Bar(
                open_time=minute,
                open=existing.open,
                high=max(existing.high or tick.price, tick.price),
                low=min(existing.low or tick.price, tick.price),
                close=tick.price,
                volume=vol,
                is_gap=False,
                has_gap=False,
                source=source,
            )
        self._bars[key] = bar
        if prev_minute is None or minute > prev_minute:
            self._last_minute[instrument_id] = minute
        return completed

    def session_bars(self, instrument_id: int, session_date: date) -> list[Bar]:
        out = [
            bar
            for (inst_id, open_time), bar in self._bars.items()
            if inst_id == instrument_id and open_time.astimezone(IST).date() == session_date
        ]
        return sorted(out, key=lambda bar: bar.open_time)
