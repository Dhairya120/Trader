"""Point-in-time feature extraction reusing existing TA, structure, breadth, and events modules."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from statistics import median

from indicators.structure import analyze_structure
from indicators.ta import adx, atr, ema, rsi, session_vwap, valid_bars
from ingest.candles import Bar
from market.breadth import compute_sector_performance, external_unavailable_panels
from market.session import IST

from outlook.events import EventsCalendar, EventWindowFlags, evaluate_events

NUMERIC_FEATURE_NAMES: tuple[str, ...] = (
    "trend_num",
    "dist_vwap_atr",
    "dist_ema20_atr",
    "dist_ema50_atr",
    "dist_ema200_atr",
    "rsi_14",
    "adx_14",
    "atr_pct",
    "atr_regime_ratio",
    "dist_support_atr",
    "dist_resistance_atr",
    "gap_pct",
    "opening_range_state",
    "breadth_ad_ratio",
    "sector_mean_change_pct",
    "bank_vs_nifty_rs",
    "india_vix",
    "event_window_flag",
)

CORE_REQUIRED_FEATURES: tuple[str, ...] = (
    "trend_num",
    "dist_ema20_atr",
    "rsi_14",
    "atr_pct",
)


@dataclass(frozen=True)
class FeatureSnapshot:
    exchange: str
    tradingsymbol: str
    horizon: str
    as_of: datetime
    last_close: float | None
    atr_pct: float | None
    values: dict[str, float | None]
    available_features: tuple[str, ...]
    unavailable_features: tuple[str, ...]
    missing_ratio: float
    core_missing: tuple[str, ...]
    levels: dict[str, list[float]]
    event_flags: dict
    snapshot_hash: str


def slice_bars_as_of(
    bars: Sequence[Bar],
    *,
    horizon: str,
    as_of: datetime,
) -> list[Bar]:
    """Return valid bars strictly known at or before `as_of` (zero look-ahead)."""
    as_of_ist = as_of.astimezone(IST)
    as_date = as_of_ist.date()
    as_clock = as_of_ist.timetz().replace(tzinfo=None)
    clean = valid_bars(bars)

    out: list[Bar] = []
    for bar in clean:
        bar_ist = bar.open_time.astimezone(IST)
        if bar_ist > as_of_ist:
            continue
        bar_date = bar_ist.date()
        if horizon == "pre_market":
            if bar_date >= as_date:
                continue
        elif horizon == "next_session":
            if bar_date > as_date:
                continue
            if bar_date == as_date and as_clock < time(15, 30):
                continue
        out.append(bar)
    out.sort(key=lambda item: item.open_time)
    return out


def horizon_window(as_of: datetime, horizon: str) -> tuple[datetime, datetime]:
    """Compute target event window bounds in IST for gating & calendar checks."""
    ist = as_of.astimezone(IST)
    if horizon == "pre_market":
        start = ist.replace(hour=9, minute=15, second=0, microsecond=0)
        end = ist.replace(hour=15, minute=30, second=0, microsecond=0)
        return start, end
    if horizon == "next_session":
        next_day = ist + timedelta(days=1)
        while next_day.weekday() >= 5:
            next_day += timedelta(days=1)
        start = next_day.replace(hour=9, minute=15, second=0, microsecond=0)
        end = next_day.replace(hour=15, minute=30, second=0, microsecond=0)
        return start, end
    return ist, ist + timedelta(minutes=60)


def _last_valid(series: Sequence[float | None]) -> float | None:
    for val in reversed(series):
        if val is not None:
            return float(val)
    return None


def _opening_range_state(bars: Sequence[Bar], horizon: str, as_of: datetime) -> float | None:
    if horizon != "intraday" or len(bars) < 2:
        return None
    today = as_of.astimezone(IST).date()
    today_bars = [b for b in bars if b.open_time.astimezone(IST).date() == today]
    if len(today_bars) < 2:
        return None
    # Opening range spans 09:15-09:30 IST (up to 15 1m bars or first 15m bar)
    or_cutoff = datetime.combine(today, time(9, 30), tzinfo=IST)
    or_bars = [b for b in today_bars if b.open_time.astimezone(IST) < or_cutoff]
    if not or_bars:
        or_bars = [today_bars[0]]
    or_hi = max(float(b.high or 0) for b in or_bars)
    or_lo = min(float(b.low or 0) for b in or_bars)
    last_close = float(today_bars[-1].close or 0)
    if last_close > or_hi:
        return 1.0
    if last_close < or_lo:
        return -1.0
    return 0.0


def _gap_pct(bars: Sequence[Bar], horizon: str, as_of: datetime) -> float | None:
    if len(bars) < 2:
        return None
    if horizon == "intraday":
        today = as_of.astimezone(IST).date()
        prior = [b for b in bars if b.open_time.astimezone(IST).date() < today]
        today_bars = [b for b in bars if b.open_time.astimezone(IST).date() == today]
        if not prior or not today_bars:
            return None
        prev_close = float(prior[-1].close or 0)
        today_open = float(today_bars[0].open or 0)
        return (today_open - prev_close) / prev_close * 100.0 if prev_close > 0 else None
    prev_close = float(bars[-2].close or 0)
    cur_open = float(bars[-1].open or 0)
    return (cur_open - prev_close) / prev_close * 100.0 if prev_close > 0 else None


def _bank_vs_nifty_rs(
    nifty_bars: Sequence[Bar] | None,
    bank_bars: Sequence[Bar] | None,
    *,
    horizon: str,
    as_of: datetime,
    lookback: int = 5,
) -> float | None:
    if not nifty_bars or not bank_bars:
        return None
    n_slice = slice_bars_as_of(nifty_bars, horizon=horizon, as_of=as_of)
    b_slice = slice_bars_as_of(bank_bars, horizon=horizon, as_of=as_of)
    if len(n_slice) <= lookback or len(b_slice) <= lookback:
        return None
    n0 = float(n_slice[-1 - lookback].close or 0)
    n1 = float(n_slice[-1].close or 0)
    b0 = float(b_slice[-1 - lookback].close or 0)
    b1 = float(b_slice[-1].close or 0)
    if n0 <= 0 or b0 <= 0:
        return None
    return ((b1 - b0) / b0 - (n1 - n0) / n0) * 100.0


def build_features(
    *,
    exchange: str,
    tradingsymbol: str,
    horizon: str,
    as_of: datetime,
    bars: Sequence[Bar],
    nifty_bars: Sequence[Bar] | None = None,
    bank_bars: Sequence[Bar] | None = None,
    breadth: dict | None = None,
    sector_rows: list[dict] | None = None,
    quote_india_vix: float | None = None,
    calendar: EventsCalendar | None = None,
    event_buffer_minutes: int = 60,
    external: dict | None = None,
) -> FeatureSnapshot:
    """Build deterministic point-in-time feature vector for (instrument, horizon, as_of)."""
    clean = slice_bars_as_of(bars, horizon=horizon, as_of=as_of)
    ext = external or external_unavailable_panels()

    values: dict[str, float | None] = {name: None for name in NUMERIC_FEATURE_NAMES}
    levels: dict[str, list[float]] = {"support": [], "resistance": []}
    last_close: float | None = None
    atr_pct: float | None = None

    if clean:
        closes = [float(b.close or 0) for b in clean]
        last_close = closes[-1] if closes[-1] > 0 else None
        atr_series = atr(clean, 14)
        atr_val = _last_valid(atr_series)
        if atr_val is not None and atr_val > 0 and last_close is not None:
            atr_pct = round(atr_val / last_close * 100.0, 6)
            values["atr_pct"] = atr_pct
            recent_atrs = [float(v) for v in atr_series[-21:-1] if v is not None]
            if recent_atrs:
                med_atr = median(recent_atrs)
                if med_atr > 0:
                    values["atr_regime_ratio"] = round(atr_val / med_atr, 6)

            for period, key in (
                (20, "dist_ema20_atr"),
                (50, "dist_ema50_atr"),
                (200, "dist_ema200_atr"),
            ):
                e_val = _last_valid(ema(closes, period))
                if e_val is not None:
                    values[key] = round((last_close - e_val) / atr_val, 6)

            vwap_val = _last_valid(session_vwap(clean)) if horizon == "intraday" else None
            if vwap_val is not None:
                values["dist_vwap_atr"] = round((last_close - vwap_val) / atr_val, 6)

        rsi_val = _last_valid(rsi(closes, 14))
        if rsi_val is not None:
            values["rsi_14"] = round(rsi_val, 6)

        adx_series = adx(clean, 14)
        last_adx = adx_series[-1] if adx_series else None
        if last_adx is not None and last_adx.adx is not None:
            values["adx_14"] = round(float(last_adx.adx), 6)

        struct = analyze_structure(clean[-120:])
        trend_map = {"bullish": 1.0, "sideways": 0.0, "bearish": -1.0}
        values["trend_num"] = trend_map.get(struct.trend)
        sup_levels = [float(z["level"]) for z in struct.support_zones]
        res_levels = [float(z["level"]) for z in struct.resistance_zones]
        levels["support"] = sup_levels
        levels["resistance"] = res_levels
        if atr_val and atr_val > 0 and last_close is not None:
            if sup_levels:
                nearest_sup = max(
                    (lvl for lvl in sup_levels if lvl <= last_close),
                    default=sup_levels[0],
                )
                values["dist_support_atr"] = round((last_close - nearest_sup) / atr_val, 6)
            if res_levels:
                nearest_res = min(
                    (lvl for lvl in res_levels if lvl >= last_close),
                    default=res_levels[0],
                )
                values["dist_resistance_atr"] = round((nearest_res - last_close) / atr_val, 6)

        values["gap_pct"] = _gap_pct(clean, horizon, as_of)
        values["opening_range_state"] = _opening_range_state(clean, horizon, as_of)

    if breadth and breadth.get("status") == "OK":
        raw_ratio = breadth.get("ad_ratio")
        if raw_ratio == "inf":
            values["breadth_ad_ratio"] = 5.0
        elif raw_ratio is not None:
            values["breadth_ad_ratio"] = min(5.0, float(raw_ratio))

    if sector_rows:
        ranked = compute_sector_performance(sector_rows)
        pcts = [float(r["change_pct"]) for r in ranked if r.get("change_pct") is not None]
        if pcts:
            values["sector_mean_change_pct"] = round(sum(pcts) / len(pcts), 6)

    values["bank_vs_nifty_rs"] = _bank_vs_nifty_rs(
        nifty_bars,
        bank_bars,
        horizon=horizon,
        as_of=as_of,
    )

    if quote_india_vix is not None and quote_india_vix > 0:
        values["india_vix"] = float(quote_india_vix)

    win_start, win_end = horizon_window(as_of, horizon)
    ev_flags: EventWindowFlags | None = None
    if calendar is not None:
        ev_flags = evaluate_events(
            win_start,
            win_end,
            instrument=tradingsymbol,
            calendar=calendar,
            buffer_minutes=event_buffer_minutes,
        )
        values["event_window_flag"] = 1.0 if ev_flags.event_in_horizon_window else 0.0
    else:
        values["event_window_flag"] = 0.0

    available: list[str] = []
    unavailable: list[str] = []
    for name in NUMERIC_FEATURE_NAMES:
        val = values[name]
        if val is not None:
            values[name] = round(val, 6)
            available.append(name)
        else:
            unavailable.append(name)

    for ext_name in ("fii_dii", "global_markets"):
        block = ext.get(ext_name) or {}
        if block.get("status") == "OK":
            available.append(ext_name)
        else:
            unavailable.append(ext_name)

    core_missing = tuple(name for name in CORE_REQUIRED_FEATURES if values.get(name) is None)
    missing_ratio = round(len(unavailable) / (len(NUMERIC_FEATURE_NAMES) + 2), 4)

    hash_payload = {
        "exchange": exchange.upper(),
        "tradingsymbol": tradingsymbol.upper(),
        "horizon": horizon,
        "as_of": as_of.astimezone(IST).isoformat(),
        "values": values,
        "available": available,
        "unavailable": unavailable,
    }
    snap_hash = hashlib.sha256(
        json.dumps(hash_payload, sort_keys=True).encode("utf-8")
    ).hexdigest()

    event_summary = {
        "event_in_horizon_window": ev_flags.event_in_horizon_window if ev_flags else False,
        "has_unknown_major_event": ev_flags.has_unknown_major_event if ev_flags else False,
        "minutes_to_next_high_event": ev_flags.minutes_to_next_high_event if ev_flags else None,
        "active_events": list(ev_flags.active_events) if ev_flags else [],
        "unknown_events": list(ev_flags.unknown_events) if ev_flags else [],
    }

    return FeatureSnapshot(
        exchange=exchange.upper(),
        tradingsymbol=tradingsymbol.upper(),
        horizon=horizon,
        as_of=as_of.astimezone(IST),
        last_close=last_close,
        atr_pct=atr_pct,
        values=values,
        available_features=tuple(available),
        unavailable_features=tuple(unavailable),
        missing_ratio=missing_ratio,
        core_missing=core_missing,
        levels=levels,
        event_flags=event_summary,
        snapshot_hash=snap_hash,
    )

