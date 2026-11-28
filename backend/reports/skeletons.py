"""Pre-market and closing report skeletons built strictly from stored rows."""

from __future__ import annotations

from datetime import datetime

from market.session import IST


def build_pre_market_skeleton(
    *,
    session: dict,
    indices: list[dict],
    sectors: list[dict],
    breadth: dict,
    news_items: list[dict],
) -> dict:
    return _skeleton(
        kind="pre_market",
        title="Pre-Market Brief",
        session=session,
        indices=indices,
        sectors=sectors,
        breadth=breadth,
        news_items=news_items,
    )


def build_closing_skeleton(
    *,
    session: dict,
    indices: list[dict],
    sectors: list[dict],
    breadth: dict,
    news_items: list[dict],
) -> dict:
    return _skeleton(
        kind="closing",
        title="Closing Market Report",
        session=session,
        indices=indices,
        sectors=sectors,
        breadth=breadth,
        news_items=news_items,
    )


def _skeleton(
    *,
    kind: str,
    title: str,
    session: dict,
    indices: list[dict],
    sectors: list[dict],
    breadth: dict,
    news_items: list[dict],
) -> dict:
    priced_sectors = [s for s in sectors if s.get("change_pct") is not None]
    leading = priced_sectors[0] if priced_sectors else None
    lagging = priced_sectors[-1] if priced_sectors else None
    fresh_news = [n for n in news_items if not n.get("is_stale")][:5]
    return {
        "kind": kind,
        "title": title,
        "generated_at": datetime.now(IST).isoformat(),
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

