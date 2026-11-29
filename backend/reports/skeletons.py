"""Pre-market, closing, and next-day prep report builders built strictly from stored rows."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from market.session import IST


def build_pre_market_skeleton(
    *,
    session: dict,
    indices: list[dict],
    sectors: list[dict],
    breadth: dict,
    news_items: list[dict],
    as_of: datetime | None = None,
) -> dict:
    return _skeleton(
        kind="pre_market",
        title="Pre-Market Brief",
        session=session,
        indices=indices,
        sectors=sectors,
        breadth=breadth,
        news_items=news_items,
        as_of=as_of,
    )


def build_closing_skeleton(
    *,
    session: dict,
    indices: list[dict],
    sectors: list[dict],
    breadth: dict,
    news_items: list[dict],
    as_of: datetime | None = None,
) -> dict:
    return _skeleton(
        kind="closing",
        title="Closing Market Report",
        session=session,
        indices=indices,
        sectors=sectors,
        breadth=breadth,
        news_items=news_items,
        as_of=as_of,
    )


def build_next_day_prep_skeleton(
    *,
    session: dict,
    indices: list[dict],
    sectors: list[dict],
    breadth: dict,
    news_items: list[dict],
    outlook_context: dict[str, Any] | None = None,
    pending_outcomes_count: int = 0,
    as_of: datetime | None = None,
) -> dict:
    base = _skeleton(
        kind="next_day_prep",
        title="Next-Day Preparation Brief",
        session=session,
        indices=indices,
        sectors=sectors,
        breadth=breadth,
        news_items=news_items,
        as_of=as_of,
    )
    checklist = [
        "Verify holiday calendar coverage before next 08:30 IST run (UNKNOWN blocks live jobs).",
        "Confirm daily risk lockout resets to TRADING prior to market open.",
        f"Monitor {pending_outcomes_count} unresolved Market Outlook forecast(s).",
    ]
    if outlook_context:
        checklist.append(
            f"Outlook context status: {outlook_context.get('status', 'NO_CALL')} "
            f"(edge: {outlook_context.get('edge_status', 'NO_PROVEN_EDGE')})."
        )
    base["outlook_context"] = outlook_context
    base["pending_outcomes_count"] = pending_outcomes_count
    base["checklist"] = checklist
    return base


def _skeleton(
    *,
    kind: str,
    title: str,
    session: dict,
    indices: list[dict],
    sectors: list[dict],
    breadth: dict,
    news_items: list[dict],
    as_of: datetime | None = None,
) -> dict:
    stamp = (as_of or datetime.now(IST)).astimezone(IST)
    priced_sectors = [s for s in sectors if s.get("change_pct") is not None]
    leading = priced_sectors[0] if priced_sectors else None
    lagging = priced_sectors[-1] if priced_sectors else None
    fresh_news = [n for n in news_items if not n.get("is_stale")][:5]
    return {
        "kind": kind,
        "title": title,
        "generated_at": stamp.isoformat(),
        "session_state": session.get("state", "UNKNOWN"),
        "session_label": session.get("label", "Unknown"),
        "indices_summary": [
            {
                "symbol": row.get("label") or row.get("tradingsymbol"),
                "last_price": row.get("last_price"),
                "change_pct": row.get("change_pct"),
                "freshness": row.get("freshness", "UNAVAILABLE"),
                "value_label": row.get("value_label", "last_known"),
            }
            for row in indices
        ],
        "sector_leaders": {
            "top": leading,
            "bottom": lagging,
        },
        "breadth_status": breadth.get("status", "UNAVAILABLE"),
        "breadth_summary": (
            f"Advances {breadth['advances']} / Declines {breadth['declines']}"
            if breadth.get("status") == "OK"
            else breadth.get("reason", "UNAVAILABLE")
        ),
        "fii_dii": "UNAVAILABLE",
        "global_cues": "UNAVAILABLE",
        "recent_official_news": [
            {
                "title": item["title"],
                "source": item["source"],
                "classification": item["classification"],
                "age_hours": item.get("age_hours"),
            }
            for item in fresh_news
        ],
    }

