"""Priority-ordered symbol subscription cap enforcement."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

from providers.budget import RequestPriority


@dataclass(frozen=True)
class SymbolRequest:
    instrument_token: int
    exchange: str
    tradingsymbol: str
    priority: RequestPriority = RequestPriority.WATCHLIST
    reason_tag: str = "watchlist"


@dataclass(frozen=True)
class DroppedSymbol:
    instrument_token: int
    exchange: str
    tradingsymbol: str
    priority: RequestPriority
    reason_tag: str
    drop_reason: str


@dataclass(frozen=True)
class CapAllocation:
    admitted: dict[int, tuple[str, str]]
    dropped: list[DroppedSymbol]
    limit: int

    def summary(self) -> dict:
        return {
            "limit": self.limit,
            "admitted_count": len(self.admitted),
            "dropped_count": len(self.dropped),
            "dropped": [
                {
                    "exchange": d.exchange,
                    "tradingsymbol": d.tradingsymbol,
                    "priority": d.priority.name,
                    "reason_tag": d.reason_tag,
                    "drop_reason": d.drop_reason,
                }
                for d in self.dropped
            ],
        }


def enforce_symbol_cap(
    requests: Iterable[SymbolRequest],
    max_live_symbols: int,
) -> CapAllocation:
    """Deduplicate by (exchange, tradingsymbol) and admit highest-priority items up to limit."""
    dedup: dict[tuple[str, str], tuple[int, SymbolRequest]] = {}
    for seq, req in enumerate(requests):
        key = (req.exchange.strip().upper(), req.tradingsymbol.strip().upper())
        existing = dedup.get(key)
        if existing is None or req.priority < existing[1].priority:
            order = existing[0] if existing is not None else seq
            dedup[key] = (order, req)

    ordered = sorted(dedup.values(), key=lambda item: (int(item[1].priority), item[0]))
    cap = max(0, int(max_live_symbols))
    admitted: dict[int, tuple[str, str]] = {}
    dropped: list[DroppedSymbol] = []
    for _order, req in ordered:
        key = (req.exchange.strip().upper(), req.tradingsymbol.strip().upper())
        if len(admitted) < cap:
            admitted[req.instrument_token] = key
        else:
            dropped.append(
                DroppedSymbol(
                    instrument_token=req.instrument_token,
                    exchange=key[0],
                    tradingsymbol=key[1],
                    priority=req.priority,
                    reason_tag=req.reason_tag,
                    drop_reason="exceeds_max_live_symbols" if cap > 0 else "live_stream_disabled",
                )
            )
    return CapAllocation(admitted=admitted, dropped=dropped, limit=cap)
