"""Strict JSON output schemas for LLM market summaries, news labels, and outlook explain."""

from __future__ import annotations

import json
import re
from typing import Literal

from pydantic import BaseModel, Field, ValidationError

_CODE_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)

NEWS_CATEGORIES = (
    "monetary_policy",
    "inflation",
    "gdp",
    "fiscal_budget",
    "earnings",
    "fii_dii",
    "crude",
    "usdinr",
    "geopolitics",
    "global_markets",
    "sector",
    "company",
    "regulation",
    "macro",
    "other",
)


class FactReason(BaseModel):
    fact_id: str = Field(min_length=1)
    text: str = Field(min_length=1)


class MarketSummaryOut(BaseModel):
    summary: str = Field(min_length=1)
    reasons: list[FactReason] = Field(min_length=1)
    risks: list[str] = Field(default_factory=list)
    what_would_change_the_view: list[str] = Field(default_factory=list)
    missing_or_stale_notice: str | None = None
    edge_status: str = "NO_PROVEN_EDGE"
    direction_mode: str = "CONTEXT_ONLY"


class NewsIntelligenceOut(BaseModel):
    category: Literal[
        "monetary_policy",
        "inflation",
        "gdp",
        "fiscal_budget",
        "earnings",
        "fii_dii",
        "crude",
        "usdinr",
        "geopolitics",
        "global_markets",
        "sector",
        "company",
        "regulation",
        "macro",
        "other",
    ]
    affected_assets: list[str] = Field(min_length=1)
    impact_direction: Literal[-1, 0, 1]
    sentiment: Literal["positive", "negative", "neutral"]
    potential_impact: Literal["high", "medium", "low"]
    short_term_impact: str = Field(min_length=1)
    long_term_impact: str = Field(min_length=1)
    explanation: str = Field(min_length=1)
    surprise: Literal["expected", "unexpected", "unknown"]
    horizon: Literal["intraday", "days", "weeks"]
    supporting_fact_ids: list[str] = Field(min_length=1)


class OutlookExplanationOut(BaseModel):
    summary: str = Field(min_length=1)
    drivers: list[FactReason] = Field(min_length=1)
    risks: list[str] = Field(default_factory=list)
    what_would_change_the_view: list[str] = Field(default_factory=list)
    missing_or_stale_notice: str | None = None
    edge_status: str = "NO_PROVEN_EDGE"
    direction_mode: str = "CONTEXT_ONLY"


class SummarySchemaError(ValueError):
    """Raised when LLM output fails JSON schema or fact-id verification."""


def parse_summary_json(raw_text: str, valid_fact_ids: set[str]) -> MarketSummaryOut:
    payload = _load_json_object(raw_text)
    try:
        parsed = MarketSummaryOut.model_validate(payload)
    except ValidationError as exc:
        raise SummarySchemaError(f"LLM output failed schema check: {exc}") from exc

    unknown_ids = [r.fact_id for r in parsed.reasons if r.fact_id not in valid_fact_ids]
    if unknown_ids:
        raise SummarySchemaError(f"Unknown fact_id citations: {unknown_ids}")
    return parsed


def parse_news_intelligence_json(
    raw_text: str,
    valid_fact_ids: set[str],
) -> NewsIntelligenceOut:
    payload = _load_json_object(raw_text)
    try:
        parsed = NewsIntelligenceOut.model_validate(payload)
    except ValidationError as exc:
        raise SummarySchemaError(f"LLM news output failed schema check: {exc}") from exc

    unknown_ids = [fid for fid in parsed.supporting_fact_ids if fid not in valid_fact_ids]
    if unknown_ids:
        raise SummarySchemaError(f"Unknown supporting_fact_ids: {unknown_ids}")
    return parsed


def parse_outlook_explanation_json(
    raw_text: str,
    valid_fact_ids: set[str],
    *,
    expected_edge_status: str = "NO_PROVEN_EDGE",
) -> OutlookExplanationOut:
    payload = _load_json_object(raw_text)
    try:
        parsed = OutlookExplanationOut.model_validate(payload)
    except ValidationError as exc:
        raise SummarySchemaError(f"LLM outlook output failed schema check: {exc}") from exc

    unknown_ids = [r.fact_id for r in parsed.drivers if r.fact_id not in valid_fact_ids]
    if unknown_ids:
        raise SummarySchemaError(f"Unknown driver fact_id citations: {unknown_ids}")

    if parsed.edge_status != expected_edge_status:
        raise SummarySchemaError(
            f"edge_status must match {expected_edge_status}, got {parsed.edge_status}"
        )
    if expected_edge_status != "EDGE" and parsed.direction_mode != "CONTEXT_ONLY":
        raise SummarySchemaError(
            f"direction_mode must be CONTEXT_ONLY while edge_status={expected_edge_status}"
        )
    return parsed


def _load_json_object(raw_text: str) -> dict:
    cleaned = _CODE_FENCE_RE.sub("", raw_text.strip()).strip()
    try:
        payload = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        raise SummarySchemaError(f"LLM output is not valid JSON: {exc}") from exc
    if not isinstance(payload, dict):
        raise SummarySchemaError("LLM output must be a JSON object.")
    return payload

