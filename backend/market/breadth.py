"""Sector performance, subscribed-universe breadth, and top movers.

Breadth and movers are computed strictly from subscribed equities; when no
constituent universe has real quotes, they return UNAVAILABLE rather than guesses.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from market.session import IST


def compute_sector_performance(sector_rows: list[dict]) -> list[dict]:
    ranked = [
        {
            "exchange": row["exchange"],
            "tradingsymbol": row["tradingsymbol"],
            "label": row.get("label") or row["tradingsymbol"],
            "last_price": row.get("last_price"),
            "change": row.get("change"),
            "change_pct": row.get("change_pct"),
            "freshness": row.get("freshness", "UNAVAILABLE"),
            "value_label": row.get("value_label", "last_known"),
            "exchange_timestamp": row.get("exchange_timestamp"),
            "source": row.get("source"),
        }
        for row in sector_rows
    ]
    ranked.sort(
        key=lambda item: (
            item["change_pct"] is not None,
            Decimal(item["change_pct"]) if item["change_pct"] is not None else Decimal("-999999"),
        ),
        reverse=True,
    )
    return ranked


def compute_breadth_and_movers(
    equity_rows: list[dict],
    *,
    min_universe: int = 2,
    universe_name: str | None = None,
    refreshed_at: datetime | None = None,
    now: datetime | None = None,
) -> dict:
    refreshed_iso = refreshed_at.astimezone(IST).isoformat() if refreshed_at is not None else None
    age_seconds: int | None = None
    if refreshed_at is not None:
        cur = (now or datetime.now(IST)).astimezone(IST)
        age_seconds = max(0, int((cur - refreshed_at.astimezone(IST)).total_seconds()))

    priced = [
        row
        for row in equity_rows
        if row.get("last_price") is not None and row.get("change_pct") is not None
    ]
    if len(priced) < min_universe:
        return {
            "status": "UNAVAILABLE",
            "reason": (
                "No constituent universe subscribed with quotes "
                "(add at least 2 equities to the watchlist or sync a constituent list)"
            ),
            "universe_size": len(priced),
            "universe_name": universe_name,
            "refreshed_at": refreshed_iso,
            "refresh_age_seconds": age_seconds,
            "advances": None,
            "declines": None,
            "unchanged": None,
            "ad_ratio": None,
            "top_gainers": [],
            "top_losers": [],
            "most_active": [],
        }

    advances = sum(1 for r in priced if Decimal(r["change_pct"]) > 0)
    declines = sum(1 for r in priced if Decimal(r["change_pct"]) < 0)
    unchanged = len(priced) - advances - declines
    ad_ratio = f"{(advances / declines):.2f}" if declines > 0 else ("inf" if advances > 0 else "0")

    by_pct = sorted(priced, key=lambda r: Decimal(r["change_pct"]), reverse=True)
    gainers = [_mover_row(r) for r in by_pct if Decimal(r["change_pct"]) > 0][:5]
    losers = [_mover_row(r) for r in reversed(by_pct) if Decimal(r["change_pct"]) < 0][:5]
    with_vol = [r for r in priced if r.get("volume") is not None]
    most_active = [
        _mover_row(r)
        for r in sorted(with_vol, key=lambda r: Decimal(r["volume"]), reverse=True)[:5]
    ]

    return {
        "status": "OK",
        "reason": None,
        "universe_size": len(priced),
        "universe_name": universe_name,
        "refreshed_at": refreshed_iso,
        "refresh_age_seconds": age_seconds,
        "advances": advances,
        "declines": declines,
        "unchanged": unchanged,
        "ad_ratio": ad_ratio,
        "top_gainers": gainers,
        "top_losers": losers,
        "most_active": most_active,
    }


def external_unavailable_panels() -> dict[str, dict]:
    """PRD §4: show UNAVAILABLE rather than guess when no licensed source exists."""
    return {
        "fii_dii": {
            "status": "UNAVAILABLE",
            "reason": "No trustworthy official FII/DII API integrated",
        },
        "global_markets": {
            "status": "UNAVAILABLE",
            "reason": "No licensed global/crude/gold/USD-INR feed integrated",
        },
    }


def _mover_row(row: dict) -> dict:
    return {
        "exchange": row["exchange"],
        "tradingsymbol": row["tradingsymbol"],
        "last_price": row.get("last_price"),
        "change_pct": row.get("change_pct"),
        "volume": row.get("volume"),
        "freshness": row.get("freshness", "UNAVAILABLE"),
        "value_label": row.get("value_label", "last_known"),
        "source": row.get("source"),
    }

