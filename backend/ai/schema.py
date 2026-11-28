"""Strict JSON output schema for LLM market summaries."""

from __future__ import annotations

import json
import re

from pydantic import BaseModel, Field, ValidationError

_CODE_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)


class FactReason(BaseModel):
    fact_id: str = Field(min_length=1)
    text: str = Field(min_length=1)


class MarketSummaryOut(BaseModel):
    summary: str = Field(min_length=1)
    reasons: list[FactReason] = Field(min_length=1)
    risks: list[str] = Field(default_factory=list)
    what_would_change_the_view: list[str] = Field(default_factory=list)
    missing_or_stale_notice: str | None = None


class SummarySchemaError(ValueError):
    """Raised when LLM output fails JSON schema or fact-id verification."""


def parse_summary_json(raw_text: str, valid_fact_ids: set[str]) -> MarketSummaryOut:
    cleaned = _CODE_FENCE_RE.sub("", raw_text.strip()).strip()
    try:
        payload = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        raise SummarySchemaError(f"LLM output is not valid JSON: {exc}") from exc

    try:
        parsed = MarketSummaryOut.model_validate(payload)
    except ValidationError as exc:
        raise SummarySchemaError(f"LLM output failed schema check: {exc}") from exc

    unknown_ids = [r.fact_id for r in parsed.reasons if r.fact_id not in valid_fact_ids]
    if unknown_ids:
        raise SummarySchemaError(f"Unknown fact_id citations: {unknown_ids}")

    return parsed

