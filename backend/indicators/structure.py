"""Deterministic trend, swing structure, S/R zones, breakouts, volume & volatility."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from ingest.candles import Bar, series_volume_freshness

from indicators.ta import atr, valid_bars


@dataclass(frozen=True)
class SwingPoint:
    kind: str  # high | low
    price: float
    open_time: str
    index: int


@dataclass(frozen=True)
class SRZone:
    kind: str  # support | resistance
    level: float
    zone_low: float
    zone_high: float
    touches: int


@dataclass(frozen=True)
class StructureReport:
    trend: str  # bullish | bearish | sideways | insufficient data
    structure_label: str  # HH/HL | LH/LL | mixed | insufficient data
    support_zones: list[dict]
    resistance_zones: list[dict]
    signals: list[dict]
    volume_spike: dict
    volatility: dict


def detect_swings(bars: Sequence[Bar], window: int = 2) -> list[SwingPoint]:
    clean = valid_bars(bars)
    swings: list[SwingPoint] = []
    if len(clean) < window * 2 + 1:
        return swings
    for i in range(window, len(clean) - window):
        hi = float(clean[i].high or 0)
        lo = float(clean[i].low or 0)
        left_hi = [float(clean[j].high or 0) for j in range(i - window, i)]
        right_hi = [float(clean[j].high or 0) for j in range(i + 1, i + window + 1)]
        left_lo = [float(clean[j].low or 0) for j in range(i - window, i)]
        right_lo = [float(clean[j].low or 0) for j in range(i + 1, i + window + 1)]
        if hi > max(left_hi) and hi >= max(right_hi):
            swings.append(SwingPoint("high", hi, clean[i].open_time.isoformat(), i))
        if lo < min(left_lo) and lo <= min(right_lo):
            swings.append(SwingPoint("low", lo, clean[i].open_time.isoformat(), i))
    return swings


def classify_trend(swings: Sequence[SwingPoint]) -> tuple[str, str]:
    highs = [s for s in swings if s.kind == "high"]
    lows = [s for s in swings if s.kind == "low"]
    if len(highs) < 2 or len(lows) < 2:
        return "insufficient data", "insufficient data"
    hh = highs[-1].price > highs[-2].price
    hl = lows[-1].price > lows[-2].price
    lh = highs[-1].price < highs[-2].price
    ll = lows[-1].price < lows[-2].price
    if hh and hl:
        return "bullish", "HH/HL"
    if lh and ll:
        return "bearish", "LH/LL"
    return "sideways", "mixed"


def cluster_sr_zones(
    swings: Sequence[SwingPoint],
    last_close: float,
    tolerance_pct: float = 0.004,
) -> tuple[list[SRZone], list[SRZone]]:
    clusters: list[list[float]] = []
    for point in sorted(swings, key=lambda s: s.price):
        placed = False
        for group in clusters:
            anchor = sum(group) / len(group)
            if abs(point.price - anchor) <= anchor * tolerance_pct:
                group.append(point.price)
                placed = True
                break
        if not placed:
            clusters.append([point.price])

    supports: list[SRZone] = []
    resistances: list[SRZone] = []
    for group in clusters:
        mid = sum(group) / len(group)
        lo = min(group)
        hi = max(group)
        if lo == hi:
            pad = mid * (tolerance_pct * 0.5)
            lo -= pad
            hi += pad
        kind = "support" if mid <= last_close else "resistance"
        zone = SRZone(kind=kind, level=mid, zone_low=lo, zone_high=hi, touches=len(group))
        if kind == "support":
            supports.append(zone)
        else:
            resistances.append(zone)
    supports.sort(key=lambda z: (z.touches, z.level), reverse=True)
    resistances.sort(key=lambda z: (-z.touches, z.level))
    return supports[:4], resistances[:4]


def analyze_structure(bars: Sequence[Bar]) -> StructureReport:
    clean = valid_bars(bars)
    if len(clean) < 10:
        return StructureReport(
            trend="insufficient data",
            structure_label="insufficient data",
            support_zones=[],
            resistance_zones=[],
            signals=[],
            volume_spike={"status": "insufficient data", "is_spike": False},
            volatility={"status": "insufficient data", "is_unusual": False},
        )

    swings = detect_swings(clean)
    trend, label = classify_trend(swings)
    last = clean[-1]
    prev = clean[-2]
    last_close = float(last.close or 0)
    prev_close = float(prev.close or 0)
    supports, resistances = cluster_sr_zones(swings[:-1] if swings else swings, last_close)

    signals: list[dict] = []
    for zone in resistances:
        if prev_close <= zone.zone_high < last_close:
            signals.append(
                {
                    "kind": "breakout",
                    "direction": "bullish",
                    "level": f"{zone.level:.2f}",
                    "at": last.open_time.isoformat(),
                }
            )
            break

    for zone in supports:
        if prev_close >= zone.zone_low > last_close:
            signals.append(
                {
                    "kind": "breakdown",
                    "direction": "bearish",
                    "level": f"{zone.level:.2f}",
                    "at": last.open_time.isoformat(),
                }
            )
            break

    # False breakout / breakdown check across recent 3 bars
    if len(clean) >= 4:
        recent = clean[-3:-1]
        for zone in resistances:
            if any(float(b.high or 0) > zone.zone_high for b in recent) and last_close < zone.level:
                signals.append(
                    {
                        "kind": "false_breakout",
                        "direction": "bearish",
                        "level": f"{zone.level:.2f}",
                        "at": last.open_time.isoformat(),
                    }
                )
                break
        for zone in supports:
            if any(float(b.low or 0) < zone.zone_low for b in recent) and last_close > zone.level:
                signals.append(
                    {
                        "kind": "false_breakdown",
                        "direction": "bullish",
                        "level": f"{zone.level:.2f}",
                        "at": last.open_time.isoformat(),
                    }
                )
                break

    # Simple engulfing reversal check
    prev_open = float(prev.open or 0)
    last_open = float(last.open or 0)
    if prev_close < prev_open and last_close > last_open:
        if last_open <= prev_close and last_close >= prev_open:
            signals.append(
                {
                    "kind": "reversal",
                    "direction": "bullish",
                    "pattern": "bullish_engulfing",
                    "at": last.open_time.isoformat(),
                }
            )
    elif prev_close > prev_open and last_close < last_open:
        if last_open >= prev_close and last_close <= prev_open:
            signals.append(
                {
                    "kind": "reversal",
                    "direction": "bearish",
                    "pattern": "bearish_engulfing",
                    "at": last.open_time.isoformat(),
                }
            )

    vol_spike = _volume_spike(clean)
    volatility = _volatility_state(clean)

    return StructureReport(
        trend=trend,
        structure_label=label,
        support_zones=[_zone_dict(z) for z in supports],
        resistance_zones=[_zone_dict(z) for z in resistances],
        signals=signals,
        volume_spike=vol_spike,
        volatility=volatility,
    )


def _volume_spike(clean: Sequence[Bar]) -> dict:
    vol_freshness = series_volume_freshness(clean)
    vols = [float(b.volume) for b in clean if b.volume is not None]
    if len(vols) < 21 or clean[-1].volume is None:
        return {
            "status": "insufficient data",
            "is_spike": False,
            "volume_freshness": vol_freshness,
            "reason": "Volume unavailable or fewer than 21 volume bars",
        }
    avg20 = sum(vols[-21:-1]) / 20.0
    cur = float(clean[-1].volume)
    ratio = cur / avg20 if avg20 > 0 else 0.0
    return {
        "status": "ok",
        "is_spike": ratio >= 2.0,
        "ratio": f"{ratio:.2f}",
        "current_volume": f"{cur:.0f}",
        "avg_20_volume": f"{avg20:.0f}",
        "volume_freshness": vol_freshness,
    }


def _volatility_state(clean: Sequence[Bar]) -> dict:
    atr_vals = [v for v in atr(clean, 14) if v is not None]
    if len(atr_vals) < 21:
        return {"status": "insufficient data", "is_unusual": False}
    avg20 = sum(atr_vals[-21:-1]) / 20.0
    cur = atr_vals[-1]
    ratio = cur / avg20 if avg20 > 0 else 0.0
    return {
        "status": "ok",
        "is_unusual": ratio >= 1.5,
        "ratio": f"{ratio:.2f}",
        "atr_14": f"{cur:.2f}",
        "avg_20_atr": f"{avg20:.2f}",
    }


def _zone_dict(zone: SRZone) -> dict:
    return {
        "kind": zone.kind,
        "level": f"{zone.level:.2f}",
        "zone_low": f"{zone.zone_low:.2f}",
        "zone_high": f"{zone.zone_high:.2f}",
        "touches": zone.touches,
    }

