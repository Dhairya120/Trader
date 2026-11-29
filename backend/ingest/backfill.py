"""Descriptor-aware incremental history store and gap/holiday-aware backfill planner."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from market.session import IST, Calendar, SessionState, evaluate_session
from providers.budget import RequestBudgetManager, RequestPriority
from providers.capabilities import HistoryIntervalLimit, ProviderCapabilityDescriptor

from ingest.candles import Bar

_STEP_MINUTES: dict[str, int] = {
    "1m": 1,
    "3m": 3,
    "5m": 5,
    "10m": 10,
    "15m": 15,
    "30m": 30,
    "1h": 60,
    "4h": 240,
    "1d": 1440,
}


@dataclass(frozen=True)
class BackfillChunk:
    interval: str
    canonical_interval: str
    start: datetime
    end: datetime


@dataclass(frozen=True)
class GapRecord:
    instrument_id: int
    timeframe: str
    gap_start: datetime
    gap_end: datetime
    # CLOSED_WEEKEND | CLOSED_HOLIDAY | no_bars_returned | provider_history_window_exceeded
    reason: str


@dataclass(frozen=True)
class BackfillProgress:
    instrument_id: int
    interval: str
    total_chunks: int
    completed_chunks: int
    skipped_ranges: int
    candles_saved: int
    gaps_recorded: int
    status: str  # COMPLETE | PARTIAL_BUDGET | UNSUPPORTED | UNAVAILABLE
    stopped_reason: str | None = None
    chunks_planned: tuple[BackfillChunk, ...] = ()
    gaps: tuple[GapRecord, ...] = ()


def _coalesce_missing_windows(
    start: datetime,
    end: datetime,
    existing_bars: Sequence[Bar],
    interval: str,
) -> tuple[list[tuple[datetime, datetime]], int]:
    """Return contiguous (start, end) ranges NOT already stored cleanly in `existing_bars`."""
    cur_bars = sorted(
        (b for b in existing_bars if not b.is_gap and b.open is not None),
        key=lambda b: b.open_time,
    )
    step = timedelta(minutes=_STEP_MINUTES.get(interval, 1440))
    if interval == "1d":
        covered_dates = {b.open_time.astimezone(IST).date() for b in cur_bars}
        missing_dates: list[datetime] = []
        skipped = 0
        day = start.astimezone(IST).replace(hour=9, minute=15, second=0, microsecond=0)
        end_ist = end.astimezone(IST)
        while day.date() <= end_ist.date():
            if day.date() in covered_dates:
                skipped += 1
            else:
                missing_dates.append(day)
            day += timedelta(days=1)
        if not missing_dates:
            return [], skipped
        windows: list[tuple[datetime, datetime]] = []
        w_start = missing_dates[0]
        prev = missing_dates[0]
        for dt in missing_dates[1:]:
            if (dt.date() - prev.date()).days > 1:
                windows.append((w_start, prev.replace(hour=15, minute=30)))
                w_start = dt
            prev = dt
        windows.append((w_start, prev.replace(hour=15, minute=30)))
        return windows, skipped

    # Intraday intervals: compare contiguous existing spans with tolerance of 1 step
    if not cur_bars:
        return [(start, end)], 0

    existing_spans: list[tuple[datetime, datetime]] = []
    span_start = cur_bars[0].open_time.astimezone(IST)
    span_end = span_start
    for bar in cur_bars[1:]:
        t = bar.open_time.astimezone(IST)
        if t - span_end <= step * 2:
            span_end = t
        else:
            existing_spans.append((span_start, span_end + step))
            span_start = t
            span_end = t
    existing_spans.append((span_start, span_end + step))

    missing: list[tuple[datetime, datetime]] = []
    cursor = start.astimezone(IST)
    end_ist = end.astimezone(IST)
    skipped_ranges = 0
    for cov_start, cov_end in existing_spans:
        if cov_end <= cursor:
            continue
        if cov_start >= end_ist:
            break
        if cursor < cov_start:
            missing.append((cursor, min(cov_start, end_ist)))
        skipped_ranges += 1
        cursor = max(cursor, cov_end)
    if cursor < end_ist:
        missing.append((cursor, end_ist))
    return [(a, b) for a, b in missing if a < b], skipped_ranges


class BackfillPlanner:
    """Plans and runs chunked, budget-gated, gap-aware candle backfills."""

    @staticmethod
    def plan_chunks(
        instrument_id: int,
        interval: str,
        start: datetime,
        end: datetime,
        existing_bars: Sequence[Bar],
        descriptor: ProviderCapabilityDescriptor,
    ) -> tuple[list[BackfillChunk], list[GapRecord], int]:
        limit: HistoryIntervalLimit | None = descriptor.history_limits.get(interval)
        if limit is None:
            return [], [], 0

        start_ist = start.astimezone(IST)
        end_ist = end.astimezone(IST)
        gaps: list[GapRecord] = []

        if limit.max_total_days is not None:
            floor_dt = end_ist - timedelta(days=limit.max_total_days)
            if start_ist < floor_dt:
                gaps.append(
                    GapRecord(
                        instrument_id=instrument_id,
                        timeframe=interval,
                        gap_start=start_ist,
                        gap_end=floor_dt,
                        reason="provider_history_window_exceeded",
                    )
                )
                start_ist = floor_dt

        if start_ist >= end_ist:
            return [], gaps, 0

        missing_windows, skipped = _coalesce_missing_windows(
            start_ist, end_ist, existing_bars, interval
        )
        max_span = timedelta(days=max(1, limit.max_days_per_request))
        chunks: list[BackfillChunk] = []
        for win_start, win_end in missing_windows:
            cur = win_start
            while cur < win_end:
                nxt = min(cur + max_span, win_end)
                chunks.append(
                    BackfillChunk(
                        interval=interval,
                        canonical_interval=limit.canonical_interval,
                        start=cur,
                        end=nxt,
                    )
                )
                cur = nxt
        return chunks, gaps, skipped

    @staticmethod
    def run_backfill(
        *,
        store: Any,
        provider: Any,
        instrument_id: int,
        instrument_token: int,
        interval: str,
        start: datetime,
        end: datetime,
        descriptor: ProviderCapabilityDescriptor,
        budget: RequestBudgetManager,
        calendar: Calendar | None = None,
        now: datetime | None = None,
    ) -> BackfillProgress:
        if interval not in descriptor.history_limits:
            return BackfillProgress(
                instrument_id=instrument_id,
                interval=interval,
                total_chunks=0,
                completed_chunks=0,
                skipped_ranges=0,
                candles_saved=0,
                gaps_recorded=0,
                status="UNSUPPORTED",
                stopped_reason=f"interval {interval} unsupported by {descriptor.provider_name}",
            )

        existing = store.load_candles(instrument_id, interval, start, end)
        chunks, initial_gaps, skipped = BackfillPlanner.plan_chunks(
            instrument_id, interval, start, end, existing, descriptor
        )
        if initial_gaps and hasattr(store, "save_history_gaps"):
            store.save_history_gaps(initial_gaps)

        if not chunks:
            return BackfillProgress(
                instrument_id=instrument_id,
                interval=interval,
                total_chunks=0,
                completed_chunks=0,
                skipped_ranges=skipped,
                candles_saved=0,
                gaps_recorded=len(initial_gaps),
                status="COMPLETE",
                chunks_planned=(),
                gaps=tuple(initial_gaps),
            )

        stamp = (now or datetime.now(IST)).astimezone(IST)
        completed = 0
        saved_count = 0
        recorded_gaps = list(initial_gaps)
        vol_fresh = "LIVE" if descriptor.history_limits[interval].includes_volume else "UNAVAILABLE"

        for chunk in chunks:
            decision = budget.acquire(RequestPriority.BACKFILL, units=1)
            if not decision.allowed:
                return BackfillProgress(
                    instrument_id=instrument_id,
                    interval=interval,
                    total_chunks=len(chunks),
                    completed_chunks=completed,
                    skipped_ranges=skipped,
                    candles_saved=saved_count,
                    gaps_recorded=len(recorded_gaps),
                    status="PARTIAL_BUDGET",
                    stopped_reason=decision.reason,
                    chunks_planned=tuple(chunks),
                    gaps=tuple(recorded_gaps),
                )

            try:
                raw_bars = provider.historical(
                    instrument_token,
                    chunk.start,
                    chunk.end,
                    chunk.canonical_interval,
                )
                budget.record_success()
            except Exception as exc:
                budget.record_rate_limit()
                return BackfillProgress(
                    instrument_id=instrument_id,
                    interval=interval,
                    total_chunks=len(chunks),
                    completed_chunks=completed,
                    skipped_ranges=skipped,
                    candles_saved=saved_count,
                    gaps_recorded=len(recorded_gaps),
                    status="UNAVAILABLE",
                    stopped_reason=type(exc).__name__,
                    chunks_planned=tuple(chunks),
                    gaps=tuple(recorded_gaps),
                )

            bars_to_save = [
                Bar(
                    open_time=item.open_time,
                    open=item.open,
                    high=item.high,
                    low=item.low,
                    close=item.close,
                    volume=item.volume,
                    is_gap=item.open is None,
                    source=item.source,
                    volume_freshness=vol_fresh if item.volume is not None else "UNAVAILABLE",
                )
                for item in raw_bars
            ]
            if bars_to_save:
                store.save_candles(instrument_id, interval, bars_to_save, reconciled_at=stamp)
                saved_count += len(bars_to_save)
            else:
                reason = _classify_empty_chunk(chunk.start, calendar)
                gap = GapRecord(
                    instrument_id=instrument_id,
                    timeframe=interval,
                    gap_start=chunk.start,
                    gap_end=chunk.end,
                    reason=reason,
                )
                recorded_gaps.append(gap)
                if hasattr(store, "save_history_gaps"):
                    store.save_history_gaps([gap])

            completed += 1

        return BackfillProgress(
            instrument_id=instrument_id,
            interval=interval,
            total_chunks=len(chunks),
            completed_chunks=completed,
            skipped_ranges=skipped,
            candles_saved=saved_count,
            gaps_recorded=len(recorded_gaps),
            status="COMPLETE",
            chunks_planned=tuple(chunks),
            gaps=tuple(recorded_gaps),
        )


def _classify_empty_chunk(dt: datetime, calendar: Calendar | None) -> str:
    if calendar is not None:
        state = evaluate_session(dt.astimezone(IST).replace(hour=12, minute=0), calendar).state
        if state in {SessionState.CLOSED_WEEKEND, SessionState.CLOSED_HOLIDAY}:
            return state.value
    elif dt.astimezone(IST).weekday() >= 5:
        return SessionState.CLOSED_WEEKEND.value
    return "no_bars_returned"
