"""Load news feed definitions from config/news_feeds.yaml."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import yaml


@dataclass(frozen=True)
class FeedConfig:
    name: str
    url: str
    source_tier: str  # official | reputable_publisher | social_unverified
    classification: str  # FACT | RUMOUR
    enabled: bool = True


@dataclass(frozen=True)
class NewsConfig:
    stale_after_hours: int
    breaking_max_hours: int
    feeds: tuple[FeedConfig, ...]


def load_news_config(path: Path) -> NewsConfig:
    if not path.exists():
        return NewsConfig(stale_after_hours=24, breaking_max_hours=2, feeds=())
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    stale_after = int(raw.get("stale_after_hours") or 24)
    breaking_max = int(raw.get("breaking_max_hours") or 2)
    feeds: list[FeedConfig] = []
    for entry in raw.get("feeds") or []:
        if not entry.get("url"):
            continue
        feeds.append(
            FeedConfig(
                name=str(entry.get("name") or entry["url"]),
                url=str(entry["url"]),
                source_tier=str(entry.get("source_tier") or "reputable_publisher"),
                classification=str(entry.get("classification") or "FACT"),
                enabled=bool(entry.get("enabled", True)),
            )
        )
    return NewsConfig(
        stale_after_hours=stale_after,
        breaking_max_hours=breaking_max,
        feeds=tuple(feeds),
    )

