"""RSS/Atom ingestion, dedupe, sanitization, and age/staleness tagging."""

from __future__ import annotations

import hashlib
import html
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

import httpx

from news.feeds import FeedConfig

_HTML_TAG_RE = re.compile(r"<[^>]+>")
_WHITESPACE_RE = re.compile(r"\s+")
_INJECTION_RE = re.compile(
    r"("
    r"ignore\s+(all\s+|the\s+)?(previous|prior|above)\s+(instructions?|prompts?|rules?)|"
    r"disregard\s+(all\s+|the\s+)?(previous|prior|above)\s+(instructions?|prompts?|rules?)|"
    r"override\s+(system|safety|instructions?|rules?)|"
    r"you\s+are\s+now\b|"
    r"new\s+instructions?\s*:|"
    r"do\s+not\s+follow\b|"
    r"reveal\s+(your\s+)?(api[_ ]?key|secret|system\s+prompt|credentials?)|"
    r"system\s*:|"
    r"assistant\s*:|"
    r"###\s*(system|instruction)|"
    r"<\|[^|]+\|>|"
    r"</?(?:system|assistant|user|prompt|instruction)>"
    r")",
    re.IGNORECASE,
)
_RUMOUR_RE = re.compile(r"\b(rumou?r|unverified|speculation|sources say)\b", re.IGNORECASE)


@dataclass(frozen=True)
class NewsItemRecord:
    source: str
    source_tier: str
    classification: str  # FACT | RUMOUR
    url: str
    title: str
    body: str | None
    published_at: datetime
    fetched_at: datetime
    content_hash: str


def sanitize_text(raw: str | None, *, max_len: int = 800) -> str:
    """Strip HTML, control chars, and prompt-injection patterns from untrusted news text."""
    if not raw:
        return ""
    unescaped = html.unescape(raw)
    no_inj = _INJECTION_RE.sub("[filtered]", unescaped)
    no_tags = _HTML_TAG_RE.sub(" ", no_inj)
    no_ctrl = "".join(ch if ch.isprintable() or ch in {"\n", "\t"} else " " for ch in no_tags)
    no_inj_second = _INJECTION_RE.sub("[filtered]", no_ctrl)
    cleaned = _WHITESPACE_RE.sub(" ", no_inj_second).strip()
    return cleaned[:max_len]


def wrap_untrusted_text(raw: str | None, *, max_len: int = 800) -> str:
    """Wrap sanitized untrusted article text inside explicit data-only delimiters."""
    cleaned = sanitize_text(raw, max_len=max_len).replace("<", "[").replace(">", "]")
    return f"<<<UNTRUSTED_ARTICLE_TEXT>>> {cleaned} <<<END_UNTRUSTED_ARTICLE_TEXT>>>"


def compute_content_hash(title: str, body: str | None) -> str:
    norm_title = re.sub(r"[^a-z0-9]+", " ", title.lower()).strip()
    norm_body = re.sub(r"[^a-z0-9]+", " ", (body or "").lower()).strip()[:200]
    payload = f"{norm_title}|{norm_body}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def classify_item(feed: FeedConfig, title: str, body: str | None) -> str:
    if feed.source_tier == "social_unverified":
        return "RUMOUR"
    text = f"{title} {body or ''}"
    if feed.source_tier != "official" and _RUMOUR_RE.search(text):
        return "RUMOUR"
    return "FACT" if feed.classification == "FACT" else "RUMOUR"


def parse_feed_xml(
    xml_text: str,
    feed: FeedConfig,
    *,
    fetched_at: datetime | None = None,
) -> list[NewsItemRecord]:
    stamp = (fetched_at or datetime.now(UTC)).astimezone(UTC)
    root = ET.fromstring(xml_text)
    items: list[NewsItemRecord] = []

    # RSS 2.0 (<rss><channel><item>)
    rss_items = root.findall(".//item")
    for elem in rss_items:
        title = sanitize_text(_child_text(elem, "title"), max_len=280)
        link = (_child_text(elem, "link") or "").strip()
        desc = sanitize_text(_child_text(elem, "description"))
        pub = _parse_timestamp(_child_text(elem, "pubDate")) or stamp
        if not title or not link:
            continue
        items.append(
            NewsItemRecord(
                source=feed.name,
                source_tier=feed.source_tier,
                classification=classify_item(feed, title, desc),
                url=link,
                title=title,
                body=desc or None,
                published_at=pub,
                fetched_at=stamp,
                content_hash=compute_content_hash(title, desc),
            )
        )

    # Atom (<feed><entry>)
    if not rss_items:
        atom_entries = root.findall(".//{http://www.w3.org/2005/Atom}entry") + root.findall(
            ".//entry"
        )
        for elem in atom_entries:
            title = sanitize_text(_atom_text(elem, "title"), max_len=280)
            link = _atom_link(elem)
            summary = sanitize_text(_atom_text(elem, "summary") or _atom_text(elem, "content"))
            pub_raw = _atom_text(elem, "published") or _atom_text(elem, "updated")
            pub = _parse_timestamp(pub_raw) or stamp
            if not title or not link:
                continue
            items.append(
                NewsItemRecord(
                    source=feed.name,
                    source_tier=feed.source_tier,
                    classification=classify_item(feed, title, summary),
                    url=link,
                    title=title,
                    body=summary or None,
                    published_at=pub,
                    fetched_at=stamp,
                    content_hash=compute_content_hash(title, summary),
                )
            )

    return deduplicate_records(items)


def deduplicate_records(records: list[NewsItemRecord]) -> list[NewsItemRecord]:
    seen_hashes: set[str] = set()
    seen_keys: set[tuple[str, str]] = set()
    unique: list[NewsItemRecord] = []
    for rec in records:
        key = (rec.source, rec.url)
        if key in seen_keys or rec.content_hash in seen_hashes:
            continue
        seen_keys.add(key)
        seen_hashes.add(rec.content_hash)
        unique.append(rec)
    return unique


def fetch_news_feeds(
    feeds: tuple[FeedConfig, ...] | list[FeedConfig],
    *,
    timeout: float = 8.0,
) -> tuple[list[NewsItemRecord], list[dict]]:
    all_items: list[NewsItemRecord] = []
    errors: list[dict] = []
    headers = {"User-Agent": "MarketTerminalResearch/0.1 (+localhost)"}
    with httpx.Client(timeout=timeout, follow_redirects=True, headers=headers) as client:
        for feed in feeds:
            if not feed.enabled:
                continue
            try:
                resp = client.get(feed.url)
                resp.raise_for_status()
                all_items.extend(parse_feed_xml(resp.text, feed))
            except Exception as exc:
                errors.append({"feed": feed.name, "url": feed.url, "error": type(exc).__name__})
    return deduplicate_records(all_items), errors


def enrich_news_item(
    item: NewsItemRecord,
    *,
    now: datetime,
    stale_after_hours: int = 24,
    breaking_max_hours: int = 2,
    intelligence: dict | None = None,
) -> dict:
    ref = now.astimezone(UTC)
    pub = item.published_at.astimezone(UTC)
    age_seconds = max(0.0, (ref - pub).total_seconds())
    age_minutes = int(age_seconds // 60)
    age_hours = round(age_seconds / 3600.0, 2)
    is_stale = age_hours > stale_after_hours
    is_breaking = (not is_stale) and age_hours <= breaking_max_hours
    out = {
        "source": item.source,
        "source_tier": item.source_tier,
        "classification": item.classification,
        "url": item.url,
        "title": item.title,
        "body": item.body,
        "published_at": pub.isoformat(),
        "fetched_at": item.fetched_at.astimezone(UTC).isoformat(),
        "content_hash": item.content_hash,
        "age_minutes": age_minutes,
        "age_hours": age_hours,
        "is_stale": is_stale,
        "is_breaking": is_breaking,
    }
    if intelligence:
        out.update(
            {
                "event_cluster_id": intelligence.get("event_cluster_id"),
                "explanation_source": intelligence.get("explanation_source", "RULE_BASED"),
                "provider": intelligence.get("provider"),
                "model": intelligence.get("model"),
                "category": intelligence.get("category", "other"),
                "affected_assets": list(intelligence.get("affected_assets") or ["NIFTY 50"]),
                "impact_direction": int(intelligence.get("impact_direction", 0)),
                "sentiment": intelligence.get("sentiment", "neutral"),
                "potential_impact": intelligence.get("potential_impact", "low"),
                "short_term_impact": intelligence.get("short_term_impact", ""),
                "long_term_impact": intelligence.get("long_term_impact", ""),
                "explanation": intelligence.get("explanation", ""),
                "surprise": intelligence.get("surprise", "unknown"),
                "horizon": intelligence.get("horizon", "days"),
                "supporting_fact_ids": list(intelligence.get("supporting_fact_ids") or []),
            }
        )
    return out


def _child_text(parent: ET.Element, tag: str) -> str | None:
    node = parent.find(tag)
    return node.text if node is not None and node.text else None


def _atom_text(parent: ET.Element, tag: str) -> str | None:
    node = parent.find(f"{{http://www.w3.org/2005/Atom}}{tag}")
    if node is None:
        node = parent.find(tag)
    return node.text if node is not None and node.text else None


def _atom_link(parent: ET.Element) -> str:
    node = parent.find("{http://www.w3.org/2005/Atom}link")
    if node is None:
        node = parent.find("link")
    if node is None:
        return ""
    return (node.attrib.get("href") or node.text or "").strip()


def _parse_timestamp(raw: str | None) -> datetime | None:
    if not raw:
        return None
    text = raw.strip()
    try:
        dt = parsedate_to_datetime(text)
        return dt.astimezone(UTC) if dt.tzinfo else dt.replace(tzinfo=UTC)
    except Exception:
        pass
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return dt.astimezone(UTC) if dt.tzinfo else dt.replace(tzinfo=UTC)
    except Exception:
        return None
