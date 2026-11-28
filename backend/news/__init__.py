"""News ingestion, sanitization, deduplication, and age/classification tracking."""

from news.feeds import FeedConfig, NewsConfig, load_news_config
from news.ingest import (
    NewsItemRecord,
    enrich_news_item,
    fetch_news_feeds,
    parse_feed_xml,
    sanitize_text,
)

__all__ = [
    "FeedConfig",
    "NewsConfig",
    "NewsItemRecord",
    "enrich_news_item",
    "fetch_news_feeds",
    "load_news_config",
    "parse_feed_xml",
    "sanitize_text",
]
