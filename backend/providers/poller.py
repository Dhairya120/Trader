"""Configurable market breadth universe & descriptor-aware quote polling."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml
from market.session import IST

from providers.budget import RequestBudgetManager, RequestPriority
from providers.capabilities import ProviderCapabilityDescriptor

_DEFAULT_UNIVERSE_PATH = Path(__file__).resolve().parents[2] / "config" / "breadth_universe.yaml"


@dataclass(frozen=True)
class BreadthUniverseConfig:
    universe_name: str
    exchange: str
    min_breadth_universe: int
    symbols: tuple[str, ...]

    def keys(self) -> list[tuple[str, str]]:
        return [(self.exchange, sym) for sym in self.symbols]


def load_breadth_universe(path: Path | None = None) -> BreadthUniverseConfig:
    cfg_path = path or _DEFAULT_UNIVERSE_PATH
    raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
    exchange = str(raw.get("exchange") or "NSE").strip().upper()
    seen: list[str] = []
    for item in raw.get("symbols") or []:
        sym = str(item).strip().upper()
        if sym and sym not in seen:
            seen.append(sym)
    return BreadthUniverseConfig(
        universe_name=str(raw.get("universe_name") or "NIFTY 100"),
        exchange=exchange,
        min_breadth_universe=int(raw.get("min_breadth_universe") or 2),
        symbols=tuple(seen),
    )


@dataclass(frozen=True)
class PollBatchResult:
    quotes: list[Any]
    batches_sent: int
    skipped_keys: list[tuple[str, str]]
    blocked_reason: str | None
    refreshed_at: datetime | None


class UniverseQuotePoller:
    """Polls quotes in descriptor-compliant chunks under `RequestBudgetManager`."""

    def __init__(
        self,
        descriptor: ProviderCapabilityDescriptor,
        budget: RequestBudgetManager,
    ) -> None:
        self._desc = descriptor
        self._budget = budget
        self.last_refreshed_at: datetime | None = None

    def effective_chunk_size(self) -> int:
        if self._desc.single_instrument_quote_only and self._desc.batch_quote_size <= 1:
            return 1
        return max(1, int(self._desc.batch_quote_size or 1))

    def poll(
        self,
        provider: Any,
        keys: list[tuple[str, str]],
        *,
        priority: RequestPriority = RequestPriority.BREADTH_POLL,
        now: datetime | None = None,
    ) -> PollBatchResult:
        stamp = (now or datetime.now(IST)).astimezone(IST)
        if not keys:
            return PollBatchResult([], 0, [], None, self.last_refreshed_at)
        chunk_size = self.effective_chunk_size()
        # Batch polling chunks by batch_quote_size unless descriptor is single-only.
        all_quotes: list[Any] = []
        batches_sent = 0
        for idx in range(0, len(keys), chunk_size):
            batch = keys[idx : idx + chunk_size]
            decision = self._budget.acquire(priority, units=1)
            if not decision.allowed:
                return PollBatchResult(
                    quotes=all_quotes,
                    batches_sent=batches_sent,
                    skipped_keys=keys[idx:],
                    blocked_reason=decision.reason,
                    refreshed_at=self.last_refreshed_at,
                )
            try:
                fetched = provider.quotes(batch)
                self._budget.record_success()
                all_quotes.extend(fetched)
                batches_sent += 1
            except Exception as exc:
                self._budget.record_rate_limit()
                return PollBatchResult(
                    quotes=all_quotes,
                    batches_sent=batches_sent,
                    skipped_keys=keys[idx:],
                    blocked_reason=type(exc).__name__,
                    refreshed_at=self.last_refreshed_at,
                )
        if all_quotes:
            self.last_refreshed_at = stamp
        return PollBatchResult(
            quotes=all_quotes,
            batches_sent=batches_sent,
            skipped_keys=[],
            blocked_reason=None,
            refreshed_at=self.last_refreshed_at,
        )

    def refresh_age_seconds(self, *, now: datetime | None = None) -> int | None:
        if self.last_refreshed_at is None:
            return None
        cur = (now or datetime.now(IST)).astimezone(IST)
        return max(0, int((cur - self.last_refreshed_at.astimezone(IST)).total_seconds()))
