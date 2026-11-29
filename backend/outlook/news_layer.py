"""Stage 4 Market Outlook news tilt aggregation and pre-registered paired forward test.

Strictly excludes RUMOUR, unverified social sources, and stale articles from tilt scoring.
Deduplicates syndicated duplicates by event_cluster_id before aggregating into [-1.0, 1.0].
Never feeds news into direction probabilities unless BOTH statistical proof and config gate pass.
"""

from __future__ import annotations

import math
import random
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from news.ingest import NewsItemRecord
from news.intelligence import compute_event_cluster_id, rule_based_label

from outlook.config import NewsOutlookConfig

_BROAD_MARKETS = frozenset({"NIFTY 50", "SENSEX", "ALL", "MARKET", "INDIA", "MACRO"})
_IMPACT_WEIGHTS = {"high": 1.0, "medium": 0.65, "low": 0.30}
_SURPRISE_MULTS = {"unexpected": 1.25, "unknown": 1.0, "expected": 0.75}


def compute_news_tilt_snapshot(
    *,
    news_records: Sequence[NewsItemRecord],
    intelligence_by_hash: dict[str, dict[str, Any]],
    news_config: NewsOutlookConfig,
    horizon: str,
    target_symbol: str,
    now: datetime,
    stale_after_hours: int = 24,
) -> dict[str, Any]:
    """Deterministically compute [-1, 1] news tilt per instrument with strict exclusions."""
    ref = now.astimezone(UTC)
    target_up = target_symbol.strip().upper()
    recency_limit = float(stale_after_hours)
    if horizon == "intraday":
        recency_limit = min(recency_limit, 8.0)

    half_life = float(news_config.recency_half_life_hours.get(horizon, 12.0))
    half_life = max(0.5, half_life)

    eligible_clusters: dict[str, dict[str, Any]] = {}
    excluded_rumour: list[dict[str, Any]] = []
    excluded_stale: list[dict[str, Any]] = []

    for item in news_records:
        pub = item.published_at.astimezone(UTC)
        age_hours = round(max(0.0, (ref - pub).total_seconds() / 3600.0), 2)
        intel = intelligence_by_hash.get(item.content_hash) or rule_based_label(item)
        cluster_id = str(
            intel.get("event_cluster_id")
            or compute_event_cluster_id(item.title, item.body)
        )

        if item.classification == "RUMOUR" or item.source_tier == "social_unverified":
            excluded_rumour.append(
                {
                    "title": item.title,
                    "source": item.source,
                    "source_tier": item.source_tier,
                    "classification": item.classification,
                    "age_hours": age_hours,
                    "url": item.url,
                    "reason": "RUMOUR_OR_UNVERIFIED",
                }
            )
            continue

        if age_hours > recency_limit:
            excluded_stale.append(
                {
                    "title": item.title,
                    "source": item.source,
                    "source_tier": item.source_tier,
                    "classification": item.classification,
                    "age_hours": age_hours,
                    "url": item.url,
                    "reason": f"STALE_GT_{int(recency_limit)}H",
                }
            )
            continue

        tier_w = float(news_config.tier_weights.get(item.source_tier, 0.0))
        if tier_w <= 0.0:
            excluded_rumour.append(
                {
                    "title": item.title,
                    "source": item.source,
                    "source_tier": item.source_tier,
                    "classification": item.classification,
                    "age_hours": age_hours,
                    "url": item.url,
                    "reason": "ZERO_TIER_WEIGHT",
                }
            )
            continue

        affected = [str(a).strip().upper() for a in (intel.get("affected_assets") or ["NIFTY 50"])]
        if not _matches_target(affected, target_up):
            continue

        direction = int(intel.get("impact_direction", 0))
        pot_w = float(_IMPACT_WEIGHTS.get(str(intel.get("potential_impact", "low")), 0.3))
        surp_m = float(_SURPRISE_MULTS.get(str(intel.get("surprise", "unknown")), 1.0))
        decay = math.pow(0.5, age_hours / half_life)
        weight = round(tier_w * decay * pot_w * surp_m, 6)
        contrib = round(direction * weight, 6)

        prev = eligible_clusters.get(cluster_id)
        if prev is None or weight > prev["weight"]:
            eligible_clusters[cluster_id] = {
                "cluster_id": cluster_id,
                "content_hash": item.content_hash,
                "title": item.title,
                "source": item.source,
                "source_tier": item.source_tier,
                "published_at": pub.isoformat(),
                "age_hours": age_hours,
                "url": item.url,
                "category": intel.get("category", "other"),
                "sentiment": intel.get("sentiment", "neutral"),
                "explanation_source": intel.get("explanation_source", "RULE_BASED"),
                "impact_direction": direction,
                "weight": weight,
                "contribution": contrib,
            }

    clusters = sorted(eligible_clusters.values(), key=lambda c: c["weight"], reverse=True)
    if not clusters:
        return {
            "status": "NO_ELIGIBLE_NEWS",
            "tilt": None,
            "in_probability": False,  # Always False while news_in_probability=False
            "item_count": 0,
            "cluster_count": 0,
            "stale_excluded_count": len(excluded_stale),
            "rumour_excluded_count": len(excluded_rumour),
            "top_3_items": [],
            "excluded_rumour": excluded_rumour[:5],
            "excluded_stale": excluded_stale[:5],
            "note": "No active tier-1/2 FACT clusters within horizon recency window.",
        }

    total_abs = sum(c["weight"] for c in clusters)
    raw_sum = sum(c["contribution"] for c in clusters)
    normalized = (raw_sum / total_abs) if total_abs > 0 else 0.0
    # Smoothly bounded in [-1.0, 1.0]
    tilt = round(max(-1.0, min(1.0, normalized)), 4)

    return {
        "status": "CONTEXT_ONLY",
        "tilt": tilt,
        "in_probability": False if not news_config.news_in_probability else False,
        "item_count": len(clusters),
        "cluster_count": len(clusters),
        "stale_excluded_count": len(excluded_stale),
        "rumour_excluded_count": len(excluded_rumour),
        "top_3_items": [
            {
                "title": c["title"],
                "source": c["source"],
                "source_tier": c["source_tier"],
                "published_at": c["published_at"],
                "age_hours": c["age_hours"],
                "url": c["url"],
                "sentiment": c["sentiment"],
                "explanation_source": c["explanation_source"],
            }
            for c in clusters[:3]
        ],
        "excluded_rumour": excluded_rumour[:5],
        "excluded_stale": excluded_stale[:5],
        "note": "News tilt aggregates non-stale tier-1/2 FACT clusters only (context only).",
    }


def evaluate_news_incremental_value(
    *,
    baseline_loglosses: Sequence[float],
    news_augmented_loglosses: Sequence[float],
    min_paired_test_n: int = 100,
    bootstrap_resamples: int = 2000,
    seed: int = 42,
) -> dict[str, Any]:
    """Paired bootstrap test checking whether news_tilt improves resolved forecast log loss."""
    n = min(len(baseline_loglosses), len(news_augmented_loglosses))
    if n < min_paired_test_n or n == 0:
        return {
            "status": "PROVISIONAL",
            "resolved_n": n,
            "min_paired_test_n": min_paired_test_n,
            "mean_logloss_gain": None,
            "ci_95": None,
            "proven_incremental_edge": False,
        }

    diffs = [baseline_loglosses[i] - news_augmented_loglosses[i] for i in range(n)]
    mean_gain = sum(diffs) / n
    rng = random.Random(seed)
    boot_means: list[float] = []
    for _ in range(bootstrap_resamples):
        sample = [diffs[rng.randrange(n)] for _ in range(n)]
        boot_means.append(sum(sample) / n)
    boot_means.sort()
    lo_idx = int(0.025 * bootstrap_resamples)
    hi_idx = min(bootstrap_resamples - 1, int(0.975 * bootstrap_resamples))
    ci_lo = round(boot_means[lo_idx], 6)
    ci_hi = round(boot_means[hi_idx], 6)
    proven = ci_lo > 0.0
    return {
        "status": "EDGE" if proven else "NO_PROVEN_EDGE",
        "resolved_n": n,
        "min_paired_test_n": min_paired_test_n,
        "mean_logloss_gain": round(mean_gain, 6),
        "ci_95": [ci_lo, ci_hi],
        "proven_incremental_edge": proven,
    }


def _matches_target(affected: list[str], target_up: str) -> bool:
    if any(a in _BROAD_MARKETS for a in affected):
        if target_up in {"NIFTY 50", "NIFTY BANK", "SENSEX"}:
            return True
        return True
    if target_up in affected:
        return True
    if target_up == "NIFTY BANK" and any("BANK" in a for a in affected):
        return True
    return False

