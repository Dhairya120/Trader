"""Resolve due Market Outlook forecasts against official candle data."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime
from typing import Any

from indicators.ta import atr, valid_bars
from ingest.candles import Bar
from market.session import IST

from outlook.ledger import (
    ForecastRecord,
    OutcomeCreate,
    append_outcome,
    list_unresolved_forecasts,
    require_postgres_store,
)
from outlook.model import classify_return


def _ist_date(dt: datetime) -> date:
    return (dt.replace(tzinfo=IST) if dt.tzinfo is None else dt.astimezone(IST)).date()


def resolve_forecast_against_bars(
    forecast: ForecastRecord,
    bars: Sequence[Bar],
    *,
    as_of: datetime,
    flat_atr_multiple: float = 0.2,
) -> OutcomeCreate | None:
    """Resolve one forecast from clean candle bars strictly at or after target_time.

    Never resolves before target_time, never fills missing gap bars, and never mixes
    simulated bars into a non-simulated forecast outcome.
    """
    if as_of < forecast.target_time:
        return None

    clean = sorted(valid_bars(bars), key=lambda b: b.open_time)
    if not clean:
        return None

    if not forecast.is_simulated:
        clean = [b for b in clean if "simulated" not in (b.source or "").lower()]
        if not clean:
            return None

    if forecast.horizon in {"pre_market", "next_session"}:
        # Entry reference close = last official daily bar closed on/before decision_time
        dec_day = _ist_date(forecast.decision_time)
        tgt_day = _ist_date(forecast.target_time)

        if forecast.horizon == "pre_market":
            entry_candidates = [b for b in clean if _ist_date(b.open_time) < tgt_day]
        else:
            entry_candidates = [b for b in clean if _ist_date(b.open_time) <= dec_day]

        target_candidates = [b for b in clean if _ist_date(b.open_time) == tgt_day]
        if not entry_candidates or not target_candidates:
            return None
        entry_bar = entry_candidates[-1]
        exit_bar = target_candidates[-1]
        entry_prefix = [b for b in clean if b.open_time <= entry_bar.open_time]
        hi_price = float(exit_bar.high) if exit_bar.high is not None else None
        lo_price = float(exit_bar.low) if exit_bar.low is not None else None
    else:
        entry_candidates = [b for b in clean if b.open_time <= forecast.decision_time]
        target_candidates = [b for b in clean if b.open_time >= forecast.target_time]
        if not entry_candidates or not target_candidates:
            return None
        entry_bar = entry_candidates[-1]
        exit_bar = target_candidates[0]
        if exit_bar.open_time <= entry_bar.open_time:
            return None
        entry_prefix = [b for b in clean if b.open_time <= entry_bar.open_time]
        window_bars = [
            b
            for b in clean
            if entry_bar.open_time < b.open_time <= exit_bar.open_time
        ]
        hi_price = (
            max(float(b.high) for b in window_bars if b.high is not None)
            if any(b.high is not None for b in window_bars)
            else None
        )
        lo_price = (
            min(float(b.low) for b in window_bars if b.low is not None)
            if any(b.low is not None for b in window_bars)
            else None
        )

    entry_price = float(entry_bar.close or 0)
    exit_price = float(exit_bar.close or 0)
    if entry_price <= 0 or exit_price <= 0:
        return None

    ret_pct = (exit_price - entry_price) / entry_price * 100.0
    abs_ret_pct = abs(ret_pct)
    hl_range_pct = (
        max(0.0, hi_price - lo_price) / entry_price * 100.0
        if hi_price is not None and lo_price is not None
        else None
    )

    atr_vals = atr(entry_prefix, 14) if len(entry_prefix) >= 15 else []
    atr_last = atr_vals[-1] if atr_vals else None
    atr_pct = (float(atr_last) / entry_price * 100.0) if atr_last is not None else 1.0
    realised_class = classify_return(ret_pct, atr_pct, flat_atr_multiple)

    return OutcomeCreate(
        forecast_id=forecast.id,
        entry_price=round(entry_price, 4),
        exit_price=round(exit_price, 4),
        high_price=round(hi_price, 4) if hi_price is not None else None,
        low_price=round(lo_price, 4) if lo_price is not None else None,
        realised_return_pct=round(ret_pct, 6),
        realised_class=realised_class,
        realised_abs_return_pct=round(abs_ret_pct, 6),
        realised_hl_range_pct=round(hl_range_pct, 6) if hl_range_pct is not None else None,
        source=exit_bar.source,
        is_simulated=forecast.is_simulated or ("simulated" in (exit_bar.source or "").lower()),
    )


def resolve_due_forecasts(
    store: Any,
    *,
    now: datetime,
    flat_atr_multiple: float = 0.2,
    limit: int = 200,
) -> dict[str, int]:
    """Resolve all matured PostgreSQL ledger forecasts against saved official candles."""
    require_postgres_store(store)
    due = list_unresolved_forecasts(store, as_of=now, limit=limit)
    resolved_count = 0
    skipped_count = 0

    candle_cache: dict[tuple[str, str, str], Sequence[Bar]] = {}
    for fc in due:
        tf = "15m" if fc.horizon == "intraday" else "1d"
        key = (fc.exchange, fc.tradingsymbol, tf)
        if key not in candle_cache:
            inst_row = store.get(fc.exchange, fc.tradingsymbol)
            if inst_row is None:
                candle_cache[key] = ()
            else:
                candle_cache[key] = store.load_candles(inst_row.id, tf)
        bars = candle_cache[key]
        outcome = resolve_forecast_against_bars(
            fc,
            bars,
            as_of=now,
            flat_atr_multiple=flat_atr_multiple,
        )
        if outcome is None:
            skipped_count += 1
            continue
        if append_outcome(store, outcome):
            resolved_count += 1
    return {"checked": len(due), "resolved": resolved_count, "pending_bars": skipped_count}

