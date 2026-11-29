"""Strict privacy allowlist for outbound LLM payloads.

Only public news text and precomputed market/outlook facts may leave the process.
Journal entries, paper trades, account balances, credentials, and personal fields
are stripped by construction and actively rejected by assert_allowlist_payload().
"""

from __future__ import annotations

from typing import Any

ALLOWED_TASK_TYPES = frozenset({"market_summary", "news_label", "outlook_explain"})
ALLOWED_TOP_LEVEL_KEYS = frozenset(
    {
        "task_type",
        "as_of",
        "session_state",
        "exchange",
        "tradingsymbol",
        "horizon",
        "facts",
        "missing_inputs",
        "stale_inputs",
        "news",
        "outlook",
    }
)
ALLOWED_FACT_KINDS = frozenset(
    {
        "session",
        "quote",
        "breadth",
        "indicator",
        "structure",
        "volatility",
        "event",
        "news",
        "outlook",
        "scorecard",
    }
)
ALLOWED_FACT_KEYS = frozenset(
    {
        "id",
        "kind",
        "label",
        "value",
        "source",
        "freshness",
        "timestamp",
        "change",
        "change_pct",
        "value_label",
        "advances",
        "declines",
        "unchanged",
        "ad_ratio",
        "universe_size",
        "supports",
        "resistances",
        "classification",
        "source_tier",
        "age_hours",
        "url",
    }
)
ALLOWED_NEWS_KEYS = frozenset(
    {
        "fact_id",
        "source",
        "source_tier",
        "classification",
        "title",
        "body",
        "published_at",
        "age_hours",
        "is_stale",
        "url",
        "content_hash",
    }
)
ALLOWED_OUTLOOK_KEYS = frozenset(
    {
        "exchange",
        "tradingsymbol",
        "horizon",
        "decision_time",
        "target_time",
        "direction_mode",
        "edge_status",
        "status",
        "no_call_reason",
        "data_freshness",
        "structure",
        "events",
        "news_tilt",
        "volatility_context",
        "scorecard_summary",
    }
)

FORBIDDEN_PRIVACY_SUBSTRINGS = (
    "journal",
    "emotional_note",
    "paper_trade",
    "realized_pnl",
    "unrealized_pnl",
    "realized_loss",
    "max_daily_loss",
    "risk_per_trade",
    "capital",
    "account",
    "user_id",
    "email",
    "phone",
    "pan_number",
    "aadhaar",
    "password",
    "secret",
    "api_key",
    "access_token",
    "database_url",
    "personal",
    "broker_id",
    "order_id",
    "fill_price",
)


class PrivacyViolationError(ValueError):
    """Raised if private, account, journal, paper-trade, or secret fields enter LLM input."""


def assert_allowlist_payload(payload: Any, *, path: str = "root") -> None:
    """Recursively reject any non-public or sensitive keys inside an LLM payload."""
    if not isinstance(payload, dict):
        raise PrivacyViolationError("LLM payload must be a JSON object dictionary.")

    unknown_top = set(payload.keys()) - ALLOWED_TOP_LEVEL_KEYS
    if unknown_top:
        raise PrivacyViolationError(
            f"Disallowed top-level LLM payload keys: {sorted(unknown_top)}"
        )

    _scan_forbidden(payload, path=path)


def _scan_forbidden(node: Any, *, path: str) -> None:
    if isinstance(node, dict):
        for raw_key, value in node.items():
            key_lower = str(raw_key).strip().lower()
            if _is_forbidden_key(key_lower):
                raise PrivacyViolationError(
                    f"Forbidden private/account/secret key at {path}.{raw_key}"
                )
            _scan_forbidden(value, path=f"{path}.{raw_key}")
    elif isinstance(node, (list, tuple)):
        for idx, item in enumerate(node):
            _scan_forbidden(item, path=f"{path}[{idx}]")


def _is_forbidden_key(key_lower: str) -> bool:
    if key_lower in {"notes", "note_private", "trader_notes"}:
        return True
    return any(tok in key_lower for tok in FORBIDDEN_PRIVACY_SUBSTRINGS)


def build_llm_allowlist_payload(
    *,
    task_type: str,
    market_facts: dict[str, Any] | None = None,
    news_items: list[dict[str, Any]] | None = None,
    outlook_context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Construct a strict public-only LLM payload using explicit key allowlists."""
    if task_type not in ALLOWED_TASK_TYPES:
        raise ValueError(f"Unsupported task_type: {task_type}")

    out: dict[str, Any] = {"task_type": task_type}

    if market_facts is not None:
        if "as_of" in market_facts:
            out["as_of"] = str(market_facts["as_of"])
        if "session_state" in market_facts:
            out["session_state"] = str(market_facts["session_state"])
        if "exchange" in market_facts:
            out["exchange"] = str(market_facts["exchange"])
        if "tradingsymbol" in market_facts:
            out["tradingsymbol"] = str(market_facts["tradingsymbol"])
        if "horizon" in market_facts:
            out["horizon"] = str(market_facts["horizon"])

        clean_facts: list[dict[str, Any]] = []
        for fact in market_facts.get("facts") or []:
            if not isinstance(fact, dict):
                continue
            if str(fact.get("kind") or "") not in ALLOWED_FACT_KINDS:
                continue
            item = {k: v for k, v in fact.items() if k in ALLOWED_FACT_KEYS}
            clean_facts.append(item)
        out["facts"] = clean_facts
        out["missing_inputs"] = [str(x) for x in (market_facts.get("missing_inputs") or [])]
        out["stale_inputs"] = [str(x) for x in (market_facts.get("stale_inputs") or [])]

        src_news = news_items if news_items is not None else (market_facts.get("news") or [])
        out["news"] = [_sanitize_news_dict(n) for n in src_news if isinstance(n, dict)]
    elif news_items is not None:
        out["news"] = [_sanitize_news_dict(n) for n in news_items if isinstance(n, dict)]

    if outlook_context is not None:
        clean_outlook = {k: v for k, v in outlook_context.items() if k in ALLOWED_OUTLOOK_KEYS}
        if "exchange" in clean_outlook:
            out["exchange"] = str(clean_outlook["exchange"])
        if "tradingsymbol" in clean_outlook:
            out["tradingsymbol"] = str(clean_outlook["tradingsymbol"])
        if "horizon" in clean_outlook:
            out["horizon"] = str(clean_outlook["horizon"])
        out["outlook"] = clean_outlook

    assert_allowlist_payload(out)
    return out


def _sanitize_news_dict(item: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in item.items() if k in ALLOWED_NEWS_KEYS}

