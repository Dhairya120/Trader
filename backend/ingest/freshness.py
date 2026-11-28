"""Freshness from timestamps. Does not invent a price when the feed is quiet."""

from __future__ import annotations

from datetime import datetime

from market.session import SessionSnapshot

LIVE = "LIVE"
DELAYED = "DELAYED"
STALE = "STALE"
UNAVAILABLE = "UNAVAILABLE"
SIMULATED = "SIMULATED"


def classify(
    now: datetime,
    exchange_timestamp: datetime | None,
    *,
    session: SessionSnapshot,
    kind: str,
    provider_connected: bool,
    source: str,
    stale_index_seconds: int,
    stale_equity_seconds: int,
    unavailable_seconds: int,
) -> str:
    if source == "simulated":
        return SIMULATED
    if source == "fixture":
        return STALE
    if exchange_timestamp is None or not provider_connected:
        return UNAVAILABLE
    if not session.allows_live:
        return STALE
    age = (now - exchange_timestamp).total_seconds()
    if age < 0:
        age = 0
    stale_after = stale_index_seconds if kind == "index" else stale_equity_seconds
    if age <= stale_after:
        return LIVE
    if age <= unavailable_seconds:
        return STALE
    return UNAVAILABLE


def value_label(session: SessionSnapshot, freshness: str) -> str:
    if freshness == SIMULATED and session.allows_live:
        return "simulated"
    if session.allows_live and freshness == LIVE:
        return "live"
    return "last_known"
