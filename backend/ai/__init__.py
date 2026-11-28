"""Grounded AI explanation layer (facts JSON in, schema + numeric-guarded JSON out)."""

from ai.client import LLMClient, build_llm_client, summarize_market
from ai.facts import build_facts_document
from ai.guard import NumericGuardError, verify_numeric_guard
from ai.schema import FactReason, MarketSummaryOut, parse_summary_json

__all__ = [
    "FactReason",
    "LLMClient",
    "MarketSummaryOut",
    "NumericGuardError",
    "build_facts_document",
    "build_llm_client",
    "parse_summary_json",
    "summarize_market",
    "verify_numeric_guard",
]

