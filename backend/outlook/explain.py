"""Stage 6 Market Outlook grounded explanation layer.

Consumes strictly precomputed Market Outlook facts (plus public top news items),
runs through SafeLLMRouter + schema check + numeric guard + banned-phrase guard,
and falls back cleanly to precomputed facts when LLM is absent or rejected.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from ai.client import SafeLLMRouter
from ai.privacy import build_llm_allowlist_payload
from ai.schema import parse_outlook_explanation_json

_OUTLOOK_EXPLAIN_SYSTEM_PROMPT = (
    "You are a quantitative research explainer. Summarise ONLY the provided Market Outlook "
    "Facts JSON. NEVER invent prices, probabilities, targets, or stops. NEVER say what the "
    "market 'will go up', 'will go down', or is 'guaranteed'. Keep edge_status exactly equal "
    "to input edge_status ('NO_PROVEN_EDGE' unless proven EDGE) and direction_mode 'CONTEXT_ONLY'. "
    "Output ONLY valid JSON: "
    '{"summary": str, "drivers": [{"fact_id": str, "text": str}], '
    '"risks": [str], "what_would_change_the_view": [str], '
    '"missing_or_stale_notice": str|null, '
    '"edge_status": str, "direction_mode": str}.'
)


def build_outlook_facts_doc(context: dict[str, Any]) -> dict[str, Any]:
    """Build strict public Facts JSON from an evaluate_and_log_instrument() context."""
    facts: list[dict[str, Any]] = []
    missing_inputs: list[str] = []
    stale_inputs: list[str] = []

    edge_status = str(context.get("edge_status") or "NO_PROVEN_EDGE")
    facts.append(
        {
            "id": "f_outlook_status",
            "kind": "outlook",
            "label": f"{context['tradingsymbol']} {context['horizon']} gate status",
            "value": str(context.get("status") or "NO_CALL"),
            "freshness": str(context.get("data_freshness") or "UNAVAILABLE"),
        }
    )
    facts.append(
        {
            "id": "f_edge_status",
            "kind": "scorecard",
            "label": "Forward validation edge status",
            "value": edge_status,
        }
    )

    struct = context.get("structure") or {}
    facts.append(
        {
            "id": "f_structure_trend",
            "kind": "structure",
            "label": f"{context['tradingsymbol']} trend structure",
            "value": f"{struct.get('trend', 'sideways')} ({struct.get('structure_label', '')})",
            "supports": [
                z.get("level") for z in (struct.get("support_zones") or []) if z.get("level")
            ],
            "resistances": [
                z.get("level") for z in (struct.get("resistance_zones") or []) if z.get("level")
            ],
        }
    )

    vol = context.get("volatility_context") or {}
    if vol.get("status") == "OK":
        facts.append(
            {
                "id": "f_volatility_range",
                "kind": "volatility",
                "label": f"Expected range ({vol.get('expected_range_source', 'raw_trailing_atr')})",
                "value": (
                    f"HL {vol.get('expected_hl_range_pct')}%, "
                    f"abs_ret {vol.get('expected_abs_ret_pct')}"
                ),
            }
        )
    else:
        missing_inputs.append(f"volatility:{vol.get('status', 'UNAVAILABLE')}")

    news_tilt = context.get("news_tilt") or {}
    if news_tilt.get("tilt") is not None:
        facts.append(
            {
                "id": "f_news_tilt",
                "kind": "news",
                "label": "News tilt (context only)",
                "value": str(news_tilt["tilt"]),
            }
        )

    events = context.get("events") or {}
    facts.append(
        {
            "id": "f_event_risk",
            "kind": "event",
            "label": "Scheduled event window risk",
            "value": "ACTIVE" if events.get("event_in_horizon_window") else "CLEAR",
        }
    )

    if context.get("data_freshness") in {"STALE", "UNAVAILABLE"}:
        stale_inputs.append(f"candles:{context.get('data_freshness')}")

    top_news = news_tilt.get("top_3_items") or []
    news_list: list[dict[str, Any]] = []
    for idx, item in enumerate(top_news[:3]):
        news_list.append(
            {
                "fact_id": f"f_outlook_news_{idx}",
                "source": item.get("source", "rss"),
                "source_tier": item.get("source_tier", "official"),
                "classification": "FACT",
                "title": item.get("title", ""),
                "published_at": item.get("published_at", ""),
                "age_hours": str(item.get("age_hours", 0)),
                "is_stale": False,
                "url": item.get("url", ""),
            }
        )

    return {
        "as_of": str(context.get("decision_time") or ""),
        "session_state": str(context.get("data_freshness") or "UNKNOWN"),
        "exchange": str(context.get("exchange") or "NSE"),
        "tradingsymbol": str(context.get("tradingsymbol") or "NIFTY 50"),
        "horizon": str(context.get("horizon") or "next_session"),
        "facts": facts,
        "missing_inputs": missing_inputs,
        "stale_inputs": stale_inputs,
        "news": news_list,
        "outlook": {
            "exchange": context.get("exchange"),
            "tradingsymbol": context.get("tradingsymbol"),
            "horizon": context.get("horizon"),
            "decision_time": context.get("decision_time"),
            "target_time": context.get("target_time"),
            "direction_mode": context.get("direction_mode", "CONTEXT_ONLY"),
            "edge_status": edge_status,
            "status": context.get("status"),
            "no_call_reason": context.get("no_call_reason"),
            "data_freshness": context.get("data_freshness"),
        },
    }


def explain_market_outlook(
    context: dict[str, Any],
    *,
    router: SafeLLMRouter | None,
) -> dict[str, Any]:
    """Explain a Market Outlook snapshot safely with precomputed fallback when unconfigured."""
    facts_doc = build_outlook_facts_doc(context)
    edge_status = str(context.get("edge_status") or "NO_PROVEN_EDGE")
    direction_mode = "CONTEXT_ONLY" if edge_status != "EDGE" else "ACTIVE"
    fallback = _deterministic_fallback_explanation(context, edge_status, direction_mode)

    if router is None or not router.is_configured:
        return {
            "status": "UNAVAILABLE",
            "reason": "LLM not configured. Showing precomputed structured outlook context only.",
            "explanation_source": "RULE_BASED",
            "provider": None,
            "model": None,
            "edge_status": edge_status,
            "direction_mode": direction_mode,
            "output": fallback,
            "facts": facts_doc,
        }

    allowlisted = build_llm_allowlist_payload(
        task_type="outlook_explain",
        market_facts=facts_doc,
        outlook_context=facts_doc.get("outlook"),
    )
    valid_ids = {f["id"] for f in allowlisted.get("facts") or []}
    content_hash = hashlib.sha256(
        json.dumps(allowlisted, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()

    res = router.run_structured_task(
        task_type="outlook_explain",
        content_hash=content_hash,
        allowlist_payload=allowlisted,
        facts_doc=allowlisted,
        system_prompt=_OUTLOOK_EXPLAIN_SYSTEM_PROMPT,
        parser_fn=lambda raw: parse_outlook_explanation_json(
            raw, valid_ids, expected_edge_status=edge_status
        ),
    )
    if res["status"] != "OK" or not res["output"]:
        return {
            "status": res["status"],
            "reason": res.get("reason") or "LLM unavailable or rejected",
            "explanation_source": "RULE_BASED",
            "provider": res.get("provider"),
            "model": res.get("model"),
            "edge_status": edge_status,
            "direction_mode": direction_mode,
            "output": fallback,
            "facts": facts_doc,
        }

    return {
        "status": "OK",
        "reason": None,
        "explanation_source": "AI",
        "provider": res.get("provider"),
        "model": res.get("model"),
        "cached": res.get("cached", False),
        "edge_status": edge_status,
        "direction_mode": direction_mode,
        "output": res["output"],
        "facts": facts_doc,
    }


def _deterministic_fallback_explanation(
    context: dict[str, Any],
    edge_status: str,
    direction_mode: str,
) -> dict[str, Any]:
    struct = context.get("structure") or {}
    vol = context.get("volatility_context") or {}
    news_tilt = context.get("news_tilt") or {}
    range_note = (
        f"Expected range HL ~{vol.get('expected_hl_range_pct')}% "
        f"({vol.get('expected_range_source')})."
        if vol.get("expected_hl_range_pct") is not None
        else "Expected volatility range unavailable."
    )
    return {
        "summary": (
            f"{context['tradingsymbol']} ({context['horizon']}) is in {direction_mode} mode "
            f"[{edge_status}]. Trend context is {struct.get('trend', 'sideways')}; {range_note}"
        ),
        "drivers": [
            {
                "fact_id": "f_structure_trend",
                "text": (
                    f"Trend structure: {struct.get('trend', 'sideways')} "
                    f"({struct.get('structure_label', '')})."
                ),
            },
            {
                "fact_id": "f_edge_status",
                "text": (
                    f"Edge status remains {edge_status}; daily direction carries no proven edge."
                ),
            },
        ],
        "risks": [
            context["no_call_reason"]
            if context.get("is_no_call") and context.get("no_call_reason")
            else (
                "Market direction forecasts remain unvalidated until forward ledger "
                "resolves >= 100 samples."
            )
        ],
        "what_would_change_the_view": [
            "Fresh live session bar closes, updated volatility regime, or scheduled macro releases."
        ],
        "missing_or_stale_notice": (
            f"News tilt status: {news_tilt.get('status', 'NO_ELIGIBLE_NEWS')}."
        ),
        "edge_status": edge_status,
        "direction_mode": direction_mode,
    }

