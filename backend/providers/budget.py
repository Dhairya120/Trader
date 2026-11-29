"""Descriptor-driven request budget manager with token buckets, daily persistence & backoff."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from enum import IntEnum
from typing import Any

from market.session import IST

from providers.capabilities import ProviderCapabilityDescriptor


class RequestPriority(IntEnum):
    LIVE_CRITICAL = 1
    WATCHLIST = 2
    BREADTH_POLL = 3
    BACKFILL = 4


@dataclass(frozen=True)
class BudgetDecision:
    allowed: bool
    reason: str
    wait_seconds: float = 0.0
    daily_remaining: int = 0


class _TokenBucket:
    def __init__(
        self,
        rate_per_sec: float,
        capacity: float,
        now_monotonic: Callable[[], float],
    ) -> None:
        self._rate = max(0.0, rate_per_sec)
        self._capacity = max(0.0, capacity)
        self._tokens = self._capacity
        self._now = now_monotonic
        self._last = now_monotonic()

    def _refill(self) -> None:
        now = self._now()
        elapsed = max(0.0, now - self._last)
        self._last = now
        if self._rate > 0 and self._capacity > 0:
            self._tokens = min(self._capacity, self._tokens + elapsed * self._rate)

    def try_consume(self, tokens: float = 1.0) -> float:
        """Consume `tokens` if available, else return wait seconds required."""
        self._refill()
        if self._capacity <= 0 or self._rate <= 0:
            return float("inf")
        if self._tokens >= tokens:
            self._tokens -= tokens
            return 0.0
        deficit = tokens - self._tokens
        return deficit / self._rate

    def available(self) -> float:
        self._refill()
        return self._tokens


class RequestBudgetManager:
    """Rate-limit and daily-quota gate driven by `ProviderCapabilityDescriptor`."""

    def __init__(
        self,
        descriptor: ProviderCapabilityDescriptor,
        *,
        store: Any = None,
        reserve_for_critical_pct: float = 0.10,
        base_backoff_seconds: float = 2.0,
        max_backoff_seconds: float = 120.0,
        now_fn: Callable[[], datetime] | None = None,
        monotonic_fn: Callable[[], float] | None = None,
    ) -> None:
        self._desc = descriptor
        self._store = store
        self._reserve_pct = max(0.0, min(0.5, reserve_for_critical_pct))
        self._base_backoff = base_backoff_seconds
        self._max_backoff = max_backoff_seconds
        self._now_fn = now_fn or (lambda: datetime.now(IST))
        self._mono_fn = monotonic_fn or time.monotonic
        self._lock = threading.Lock()

        per_sec = descriptor.rate_limits.per_second
        per_min = float(descriptor.rate_limits.per_minute)
        sec_cap = max(1.0, per_sec) if per_sec > 0 else 0.0
        self._sec_bucket = _TokenBucket(per_sec, sec_cap, self._mono_fn)
        self._min_bucket = _TokenBucket(
            per_min / 60.0 if per_min > 0 else 0.0,
            per_min if per_min > 0 else 0.0,
            self._mono_fn,
        )
        self._backoff_strikes = 0
        self._backoff_until: datetime | None = None
        self._local_daily: dict[date, dict[str, int]] = {}

    def _today_ist(self) -> date:
        return self._now_fn().astimezone(IST).date()

    def _daily_counts(self, day: date) -> dict[str, int]:
        if self._store is not None and hasattr(self._store, "load_budget_usage"):
            return self._store.load_budget_usage(self._desc.provider_name, day)
        return dict(self._local_daily.get(day, {}))

    def _increment_daily(self, day: date, priority: RequestPriority, units: int) -> None:
        if self._store is not None and hasattr(self._store, "increment_budget_usage"):
            self._store.increment_budget_usage(self._desc.provider_name, day, priority.name, units)
        bucket = self._local_daily.setdefault(day, {})
        bucket[priority.name] = bucket.get(priority.name, 0) + units
        bucket["TOTAL"] = bucket.get("TOTAL", 0) + units

    def acquire(
        self,
        priority: RequestPriority = RequestPriority.WATCHLIST,
        *,
        units: int = 1,
    ) -> BudgetDecision:
        if units <= 0:
            return BudgetDecision(True, "zero_units")
        with self._lock:
            now = self._now_fn().astimezone(IST)
            day = now.date()
            if self._backoff_until is not None and now < self._backoff_until:
                wait_s = (self._backoff_until - now).total_seconds()
                return BudgetDecision(False, "rate_limit_backoff", wait_seconds=round(wait_s, 3))

            daily_limit = self._desc.rate_limits.per_day
            if daily_limit <= 0:
                return BudgetDecision(False, "provider_daily_limit_zero", daily_remaining=0)

            counts = self._daily_counts(day)
            used = int(counts.get("TOTAL", 0))
            remaining = max(0, daily_limit - used)
            if used + units > daily_limit:
                return BudgetDecision(False, "daily_quota_exhausted", daily_remaining=remaining)

            if priority >= RequestPriority.BREADTH_POLL:
                reserved = int(daily_limit * self._reserve_pct)
                if remaining - units < reserved:
                    return BudgetDecision(
                        False,
                        "reserved_for_high_priority",
                        daily_remaining=remaining,
                    )

            sec_wait = self._sec_bucket.try_consume(float(units))
            if sec_wait > 0:
                return BudgetDecision(
                    False,
                    "per_second_rate_limit",
                    wait_seconds=round(sec_wait, 4) if sec_wait < float("inf") else 0.0,
                    daily_remaining=remaining,
                )

            min_wait = self._min_bucket.try_consume(float(units))
            if min_wait > 0:
                return BudgetDecision(
                    False,
                    "per_minute_rate_limit",
                    wait_seconds=round(min_wait, 4) if min_wait < float("inf") else 0.0,
                    daily_remaining=remaining,
                )

            self._increment_daily(day, priority, units)
            return BudgetDecision(True, "ok", daily_remaining=max(0, remaining - units))

    def record_rate_limit(self, *, retry_after_seconds: float | None = None) -> float:
        with self._lock:
            now = self._now_fn().astimezone(IST)
            self._backoff_strikes += 1
            computed = self._base_backoff * (2 ** (self._backoff_strikes - 1))
            delay = min(self._max_backoff, max(computed, float(retry_after_seconds or 0.0)))
            self._backoff_until = now + timedelta(seconds=delay)
            return delay

    def record_success(self) -> None:
        with self._lock:
            self._backoff_strikes = 0
            self._backoff_until = None

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            now = self._now_fn().astimezone(IST)
            day = now.date()
            counts = self._daily_counts(day)
            used = int(counts.get("TOTAL", 0))
            daily_limit = self._desc.rate_limits.per_day
            remaining = max(0, daily_limit - used)
            pct = round((used / daily_limit) * 100.0, 2) if daily_limit > 0 else 100.0
            backoff_rem = 0.0
            if self._backoff_until is not None and now < self._backoff_until:
                backoff_rem = round((self._backoff_until - now).total_seconds(), 2)
            reserved = int(daily_limit * self._reserve_pct)
            throttled = []
            if backoff_rem > 0:
                throttled = [p.name for p in RequestPriority]
            elif daily_limit <= 0 or remaining == 0:
                throttled = [p.name for p in RequestPriority]
            elif remaining <= reserved:
                throttled = [RequestPriority.BREADTH_POLL.name, RequestPriority.BACKFILL.name]
            return {
                "provider": self._desc.provider_name,
                "date_ist": day.isoformat(),
                "daily_used": used,
                "daily_limit": daily_limit,
                "daily_remaining": remaining,
                "pct_used": pct,
                "per_minute_limit": self._desc.rate_limits.per_minute,
                "per_minute_available": round(self._min_bucket.available(), 1),
                "per_second_limit": self._desc.rate_limits.per_second,
                "backoff_seconds": backoff_rem,
                "backoff_until": (
                    self._backoff_until.isoformat()
                    if backoff_rem > 0 and self._backoff_until
                    else None
                ),
                "throttled_priorities": throttled,
                "by_priority": {
                    p.name: int(counts.get(p.name, 0)) for p in RequestPriority
                },
            }
