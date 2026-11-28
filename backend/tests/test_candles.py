"""1-minute gaps, live candle building, and session-anchored resampling."""

from datetime import date, datetime, timedelta
from decimal import Decimal

from ingest.candles import (
    LiveCandleBuilder,
    TickEvent,
    build_minute_bars,
    session_minute_starts,
)
from ingest.resample import bucket_start, resample
from market.session import IST


def test_full_session_has_375_minutes():
    assert len(session_minute_starts(date(2026, 1, 27))) == 375


def test_missing_minute_is_a_gap_not_a_filled_close():
    day = date(2026, 1, 27)
    start = datetime.combine(day, datetime.strptime("09:15", "%H:%M").time(), tzinfo=IST)
    ticks = [
        TickEvent(Decimal("100"), start),
        TickEvent(Decimal("102"), start + timedelta(minutes=2)),
    ]
    bars = build_minute_bars(day, ticks)
    assert bars[0].close == Decimal("100")
    assert bars[1].is_gap is True
    assert bars[1].close is None
    assert bars[2].open == Decimal("102")
    assert bars[2].close == Decimal("102")


def test_tick_at_the_close_does_not_open_a_new_minute():
    day = date(2026, 1, 27)
    close = datetime.combine(day, datetime.strptime("15:30", "%H:%M").time(), tzinfo=IST)
    bars = build_minute_bars(day, [TickEvent(Decimal("5"), close)])
    assert all(bar.is_gap for bar in bars)


def test_five_minute_bucket_starts_at_0915_and_keeps_gaps():
    day = date(2026, 1, 27)
    start = datetime.combine(day, datetime.strptime("09:15", "%H:%M").time(), tzinfo=IST)
    ticks = [
        TickEvent(Decimal(100 + index), start + timedelta(minutes=index))
        for index in (0, 1, 3, 4)
    ]
    bars = resample(build_minute_bars(day, ticks), "5m")
    first = bars[0]
    assert first.open_time == start
    assert first.open == Decimal("100")
    assert first.close == Decimal("104")
    assert first.has_gap is True
    assert first.high == Decimal("104")


def test_four_hour_session_split():
    day = date(2026, 1, 27)
    start = datetime.combine(day, datetime.strptime("09:15", "%H:%M").time(), tzinfo=IST)
    ticks = [
        TickEvent(Decimal("10"), start),
        TickEvent(Decimal("12"), start.replace(hour=13, minute=15)),
        TickEvent(Decimal("11"), start.replace(hour=15, minute=29)),
    ]
    bars = [bar for bar in resample(build_minute_bars(day, ticks), "4h") if not bar.is_gap]
    assert [bar.open_time.astimezone(IST).strftime("%H:%M") for bar in bars] == ["09:15", "13:15"]
    assert bars[0].open == Decimal("10")
    assert bars[1].open == Decimal("12")
    assert bars[1].close == Decimal("11")


def test_bucket_start_does_not_use_midnight():
    moment = datetime(2026, 1, 27, 10, 7, tzinfo=IST)
    assert bucket_start(moment, "1h").astimezone(IST).strftime("%H:%M") == "09:15"
    assert bucket_start(moment.replace(hour=14), "4h").astimezone(IST).strftime("%H:%M") == "13:15"


def test_live_candle_builder_emits_closed_and_gap_bars():
    day = date(2026, 1, 27)
    t0 = datetime.combine(day, datetime.strptime("09:15:10", "%H:%M:%S").time(), tzinfo=IST)
    builder = LiveCandleBuilder()
    assert builder.ingest(1, TickEvent(Decimal("100"), t0), source="kite") == []
    assert (
        builder.ingest(1, TickEvent(Decimal("105"), t0 + timedelta(seconds=20)), source="kite")
        == []
    )
    closed = builder.ingest(
        1, TickEvent(Decimal("103"), t0 + timedelta(minutes=2)), source="kite"
    )
    assert len(closed) == 2
    assert closed[0].open == Decimal("100")
    assert closed[0].high == Decimal("105")
    assert closed[0].close == Decimal("105")
    assert closed[0].is_gap is False
    assert closed[1].is_gap is True
    assert closed[1].close is None
