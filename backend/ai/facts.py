"""Build precomputed Facts JSON strictly from stored quotes, indicators, breadth, and news."""

from __future__ import annotations

from datetime import datetime

from market.session import IST


def build_facts_document(
    *,
    session: dict,
    indices: list[dict],
    sectors: list[dict],
    breadth: dict,
    analysis: dict | None,
    news_items: list[dict],
    risk_summary: dict | None = None,
    now: datetime | None = None,
) -> dict:
    stamp = (now or datetime.now(IST)).astimezone(IST)
    facts: list[dict] = []
    missing_inputs: list[str] = []
    stale_inputs: list[str] = []

    def _add_fact(
        fact_id: str,
        kind: str,
        label: str,
        value: str,
        *,
        source: str | None = None,
        freshness: str | None = None,
        timestamp: str | None = None,
        extra: dict | None = None,
    ) -> None:
        item = {
            "id": fact_id,
            "kind": kind,
            "label": label,
            "value": value,
            "source": source,
            "freshness": freshness,
            "timestamp": timestamp,
        }
        if extra:
            item.update(extra)
        facts.append(item)

    _add_fact(
        "f_session_state",
        "session",
        "Market session",
        session.get("state", "UNKNOWN"),
        source=session.get("calendar"),
    )

    for row in indices + sectors[:4]:
        sym = row.get("tradingsymbol") or row.get("label") or "unknown"
        slug = _slug(sym)
        freshness = row.get("freshness", "UNAVAILABLE")
        if row.get("last_price") is None:
            missing_inputs.append(f"quote:{sym}")
            continue
        if freshness in {"STALE", "UNAVAILABLE"}:
            stale_inputs.append(f"quote:{sym} ({freshness})")
        _add_fact(
            f"f_quote_{slug}",
            "quote",
            row.get("label") or sym,
            str(row["last_price"]),
            source=row.get("source"),
            freshness=freshness,
            timestamp=row.get("exchange_timestamp"),
            extra={
                "change": row.get("change"),
                "change_pct": row.get("change_pct"),
                "value_label": row.get("value_label"),
            },
        )

    if breadth.get("status") == "OK":
        _add_fact(
            "f_breadth_adv_dec",
            "breadth",
            "Market breadth (subscribed universe)",
            f"{breadth['advances']} advances / {breadth['declines']} declines",
            extra={
                "advances": str(breadth["advances"]),
                "declines": str(breadth["declines"]),
                "unchanged": str(breadth["unchanged"]),
                "ad_ratio": str(breadth["ad_ratio"]),
                "universe_size": str(breadth["universe_size"]),
            },
        )
    else:
        missing_inputs.append("breadth:unavailable")

    if analysis is not None:
        sym = analysis.get("tradingsymbol", "selected")
        slug = _slug(sym)
        ind = analysis.get("indicators", {})
        for key in ("rsi_14", "ema_20", "ema_50", "ema_200", "atr_14", "adx_14", "vwap"):
            entry = ind.get(key)
            if not entry:
                continue
            if entry.get("status") != "ok" or entry.get("value") is None:
                missing_inputs.append(f"{sym}:{key} ({entry.get('status', 'insufficient data')})")
                continue
            _add_fact(
                f"f_{slug}_{key}",
                "indicator",
                f"{sym} {entry['name']}",
                str(entry["value"]),
                source=analysis.get("source"),
                freshness=analysis.get("freshness"),
                timestamp=entry.get("as_of"),
            )
        struct = analysis.get("structure", {})
        if struct.get("trend") and struct["trend"] != "insufficient data":
            _add_fact(
                f"f_{slug}_trend",
                "structure",
                f"{sym} trend structure",
                f"{struct['trend']} ({struct.get('structure_label', '')})",
                extra={
                    "supports": [z["level"] for z in struct.get("support_zones", [])],
                    "resistances": [z["level"] for z in struct.get("resistance_zones", [])],
                },
            )
        else:
            missing_inputs.append(f"{sym}:structure (insufficient data)")

    if risk_summary is not None:
        _add_fact(
            "f_risk_state",
            "risk",
            "Daily risk lockout state",
            str(risk_summary.get("state", "TRADING")),
            extra={
                "realized_loss_inr": str(risk_summary.get("realized_loss_inr", "0")),
                "max_daily_loss_inr": str(risk_summary.get("max_daily_loss_inr", "0")),
            },
        )

    news_payload: list[dict] = []
    for idx, item in enumerate(news_items[:8]):
        fact_id = f"f_news_{idx}"
        if item.get("is_stale"):
            stale_inputs.append(f"news:{item['source']} ({item['age_hours']}h old)")
        _add_fact(
            fact_id,
            "news",
            item["source"],
            item["title"],
            source=item["source"],
            freshness="STALE" if item.get("is_stale") else "LIVE",
            timestamp=item.get("published_at"),
            extra={
                "classification": item["classification"],
                "source_tier": item["source_tier"],
                "age_hours": str(item.get("age_hours", 0)),
                "url": item["url"],
            },
        )
        news_payload.append(
            {
                "fact_id": fact_id,
                "source": item["source"],
                "source_tier": item["source_tier"],
                "classification": item["classification"],
                "title": item["title"],
                "published_at": item["published_at"],
                "age_hours": str(item.get("age_hours", 0)),
                "is_stale": bool(item.get("is_stale")),
                "url": item["url"],
            }
        )

    return {
        "as_of": stamp.isoformat(),
        "session_state": session.get("state", "UNKNOWN"),
        "facts": facts,
        "missing_inputs": missing_inputs,
        "stale_inputs": stale_inputs,
        "news": news_payload,
    }


def _slug(text: str) -> str:
    return "".join(ch.lower() if ch.isalnum() else "_" for ch in text).strip("_")

