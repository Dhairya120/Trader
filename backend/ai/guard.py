"""Numeric guard: reject any number in LLM output that is absent from input facts."""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation

from ai.schema import MarketSummaryOut

_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
_FACT_ID_RE = re.compile(r"\bf_[a-z0-9_]+\b", re.IGNORECASE)
_NUMBER_RE = re.compile(
    r"(?<![A-Za-z0-9_.])[-+]?(?:\d{1,3}(?:,\d{2,3})+|\d+)(?:\.\d+)?(?![A-Za-z0-9_])"
)


class NumericGuardError(ValueError):
    """Raised when LLM output contains numbers not grounded in the input Facts JSON."""

    def __init__(self, offending_numbers: list[str]) -> None:
        self.offending_numbers = offending_numbers
        super().__init__(
            f"Numeric guard rejected ungrounded numbers: {', '.join(offending_numbers)}"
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
    """Collect all grounded numbers from input facts, news titles/ages, and year."""
    allowed: set[Decimal] = set()
    as_of = str(facts_doc.get("as_of") or "")
    if len(as_of) >= 4 and as_of[:4].isdigit():
        allowed.add(Decimal(as_of[:4]))

    for fact in facts_doc.get("facts") or []:
        for key, val in fact.items():
            if key in {"id", "timestamp", "url"} or val is None:
                continue
            _add_values(allowed, val)

    for item in facts_doc.get("news") or []:
        for key in ("title", "age_hours"):
            if item.get(key) is not None:
                _add_values(allowed, item[key])

    return allowed


def verify_numeric_guard(summary: MarketSummaryOut, facts_doc: dict) -> None:
    allowed = collect_allowed_numbers(facts_doc)
    texts = [
        summary.summary,
        *(r.text for r in summary.reasons),
        *summary.risks,
        *summary.what_would_change_the_view,
    ]
    if summary.missing_or_stale_notice:
        texts.append(summary.missing_or_stale_notice)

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

