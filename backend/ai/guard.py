"""Numeric and banned-phrase guards for LLM outputs."""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation

from pydantic import BaseModel

_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
_FACT_ID_RE = re.compile(r"\bf_[a-z0-9_]+\b", re.IGNORECASE)
_NUMBER_RE = re.compile(
    r"(?<![A-Za-z0-9_.])[-+]?(?:\d{1,3}(?:,\d{2,3})+|\d+)(?:\.\d+)?(?![A-Za-z0-9_])"
)
_BANNED_PHRASES_RE = re.compile(
    r"\b("
    r"will\s+go\s+up|"
    r"will\s+go\s+down|"
    r"will\s+rise|"
    r"will\s+fall|"
    r"guaranteed\s+(?:profit|return|move|upside|downside)?|"
    r"sure\s+shot|"
    r"cannot\s+fail|"
    r"definitely\s+(?:up|down|going\s+up|going\s+down)|"
    r"100%\s+certain"
    r")\b",
    re.IGNORECASE,
)


class NumericGuardError(ValueError):
    """Raised when LLM output contains numbers not grounded in the input Facts JSON."""

    def __init__(self, offending_numbers: list[str]) -> None:
        self.offending_numbers = offending_numbers
        super().__init__(
            f"Numeric guard rejected ungrounded numbers: {', '.join(offending_numbers)}"
        )


class BannedPhraseError(ValueError):
    """Raised when LLM prose makes directional promises or banned claims."""

    def __init__(self, matched: list[str]) -> None:
        self.matched = matched
        super().__init__(
            f"Rejected prohibited directional/guarantee phrases: {', '.join(matched)}"
        )


def extract_numbers(text: str) -> list[Decimal]:
    """Extract numeric values from prose while skipping URLs and fact_id identifiers."""
    scrubbed = _URL_RE.sub(" ", text)
    scrubbed = _FACT_ID_RE.sub(" ", scrubbed)
    out: list[Decimal] = []
    for match in _NUMBER_RE.finditer(scrubbed):
        raw = match.group(0).replace(",", "").lstrip("+")
        try:
            out.append(Decimal(raw))
        except InvalidOperation:
            continue
    return out


def collect_allowed_numbers(facts_doc: dict) -> set[Decimal]:
    """Collect all grounded numbers from input facts, news titles/bodies/ages, outlook, and year."""
    allowed: set[Decimal] = set()
    as_of = str(facts_doc.get("as_of") or "")
    if len(as_of) >= 4 and as_of[:4].isdigit():
        allowed.add(Decimal(as_of[:4]))

    for fact in facts_doc.get("facts") or []:
        if not isinstance(fact, dict):
            continue
        for key, val in fact.items():
            if key in {"id", "timestamp", "url", "content_hash"} or val is None:
                continue
            _add_values(allowed, val)

    for item in facts_doc.get("news") or []:
        if not isinstance(item, dict):
            continue
        for key in ("title", "body", "age_hours", "source"):
            if item.get(key) is not None:
                _add_values(allowed, item[key])

    if isinstance(facts_doc.get("outlook"), dict):
        _add_values(allowed, facts_doc["outlook"])

    return allowed


def _collect_output_texts(output_obj: BaseModel | dict) -> list[str]:
    data = output_obj.model_dump() if isinstance(output_obj, BaseModel) else output_obj
    texts: list[str] = []

    def _walk(node: object) -> None:
        if isinstance(node, str):
            texts.append(node)
        elif isinstance(node, dict):
            for k, v in node.items():
                if k in {
                    "fact_id",
                    "supporting_fact_ids",
                    "edge_status",
                    "direction_mode",
                    "affected_assets",
                }:
                    continue
                if k == "impact_direction":
                    continue
                _walk(v)
        elif isinstance(node, (list, tuple)):
            for item in node:
                _walk(item)

    _walk(data)
    return texts


def verify_no_banned_phrases(output_obj: BaseModel | dict) -> None:
    """Reject outputs predicting guaranteed future direction ('will go up', etc.)."""
    hits: list[str] = []
    for text in _collect_output_texts(output_obj):
        for match in _BANNED_PHRASES_RE.finditer(text):
            hits.append(match.group(0).strip())
    if hits:
        raise BannedPhraseError(sorted(set(hits)))


def verify_numeric_guard(summary: BaseModel | dict, facts_doc: dict) -> None:
    allowed = collect_allowed_numbers(facts_doc)
    texts = _collect_output_texts(summary)

    offending: list[str] = []
    for text in texts:
        for num in extract_numbers(text):
            if not _is_allowed(num, allowed):
                offending.append(format(num, "f"))
    if offending:
        raise NumericGuardError(sorted(set(offending)))


def _add_values(allowed: set[Decimal], val: object) -> None:
    if isinstance(val, (list, tuple)):
        for elem in val:
            _add_values(allowed, elem)
        return
    if isinstance(val, dict):
        for elem in val.values():
            _add_values(allowed, elem)
        return
    for num in extract_numbers(str(val)):
        allowed.add(num.normalize())
        if num < 0:
            allowed.add(abs(num).normalize())


def _is_allowed(num: Decimal, allowed: set[Decimal]) -> bool:
    norm = num.normalize()
    if norm in allowed:
        return True
    if any(norm == candidate for candidate in allowed):
        return True
    return False

