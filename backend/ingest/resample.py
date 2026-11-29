"""Resample 1-minute bars (and daily bars to 1w/1mo). Buckets anchor at 09:15 IST.

4-hour bars are the session split 09:15–13:15 and 13:15–15:30, not a
clock-aligned 4-hour bucket. A minute with no print stays a gap and is not
filled with the previous close.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal

from market.session import IST

from ingest.candles import Bar

STEPS = {"3m": 3, "5m": 5, "15m": 15, "30m": 30, "1h": 60}


def bucket_start(open_time: datetime, timeframe: str) -> datetime:
    ist = open_time.astimezone(IST)
    if timeframe == "1w":
        monday = ist.date() - timedelta(days=ist.weekday())
        return datetime(monday.year, monday.month, monday.day, tzinfo=IST)
    if timeframe == "1mo":
        return datetime(ist.year, ist.month, 1, tzinfo=IST)
    anchor = ist.replace(hour=9, minute=15, second=0, microsecond=0)
    if timeframe == "4h":
        second = anchor.replace(hour=13, minute=15)
        return second if ist >= second else anchor
    step = STEPS[timeframe]
    elapsed = int((ist - anchor).total_seconds() // 60)
    if elapsed < 0:
        return anchor
    return anchor + timedelta(minutes=(elapsed // step) * step)


def resample(bars: list[Bar], timeframe: str) -> list[Bar]:
    if timeframe in {"1m", "1d"}:
        return list(bars)
    if timeframe not in STEPS and timeframe not in {"4h", "1w", "1mo"}:
        raise ValueError(f"unsupported timeframe {timeframe}")
    groups: list[tuple[datetime, list[Bar]]] = []
    current_key: datetime | None = None
    bucket: list[Bar] = []
    for bar in sorted(bars, key=lambda item: item.open_time):
        key = bucket_start(bar.open_time, timeframe)
        if current_key is None:
            current_key = key
        if key != current_key:
            groups.append((current_key, bucket))
            bucket = []
            current_key = key
        bucket.append(bar)
    if bucket and current_key is not None:
        groups.append((current_key, bucket))
    return [_collapse(key, group) for key, group in groups]


def _collapse(open_time: datetime, group: list[Bar]) -> Bar:
    present = [bar for bar in group if not bar.is_gap and bar.open is not None]
    has_gap = any(bar.is_gap for bar in group)
    if not present:
        return Bar(
            open_time,
            None,
            None,
            None,
            None,
            None,
            True,
            True,
            group[0].source,
            "UNAVAILABLE",
        )
    volumes = [bar.volume for bar in present if bar.volume is not None]
    if not volumes:
        vol_fresh = "UNAVAILABLE"
    elif any(
        (bar.volume_freshness or "LIVE") == "POLLED"
        for bar in present
        if bar.volume is not None
    ):
        vol_fresh = "POLLED"
    else:
        vol_fresh = next(
            (bar.volume_freshness or "LIVE" for bar in present if bar.volume is not None),
            "LIVE",
        )
    return Bar(
        open_time=open_time,
        open=present[0].open,
        high=max((bar.high for bar in present if bar.high is not None), default=present[0].open),
        low=min((bar.low for bar in present if bar.low is not None), default=present[0].open),
        close=present[-1].close,
        volume=sum(volumes, Decimal("0")) if volumes else None,
        is_gap=False,
        has_gap=has_gap,
        source=present[0].source,
        volume_freshness=vol_fresh,
    )
