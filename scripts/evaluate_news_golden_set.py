"""Evaluate news intelligence agreement against user-labeled data/golden/news_golden_set.csv.

Usage:
    python scripts/evaluate_news_golden_set.py --csv data/golden/news_golden_set.csv --mode rule_based
    python scripts/evaluate_news_golden_set.py --csv data/golden/news_golden_set.csv --mode llm
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from ai.client import RunCapTracker, build_llm_router
from app.config import Settings
from app.store import MemoryStore
from news.ingest import NewsItemRecord, compute_content_hash, sanitize_text
from news.intelligence import (
    _label_item_with_llm,
    compute_event_cluster_id,
    rule_based_label,
)


def evaluate_golden_csv(
    csv_path: Path,
    *,
    mode: str = "rule_based",
    max_rows: int = 100,
) -> dict:
    """Compute field-wise agreement metrics for every human-labeled row in csv_path."""
    if not csv_path.exists():
        raise FileNotFoundError(f"Golden set CSV not found: {csv_path}")

    with csv_path.open("r", newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))

    labeled_rows = [
        r
        for r in rows
        if any(
            str(r.get(col) or "").strip()
            for col in (
                "human_category",
                "human_sentiment",
                "human_impact_direction",
                "human_potential_impact",
                "human_surprise",
                "human_horizon",
            )
        )
    ]

    if not labeled_rows:
        return {
            "status": "NO_HUMAN_LABELS",
            "csv_path": str(csv_path),
            "total_rows": len(rows),
            "human_labeled_rows": 0,
            "mode_requested": mode,
            "message": (
                f"0 human-labeled rows found in {csv_path} (total_rows={len(rows)}). "
                "Fill human_* columns and re-run to measure model agreement."
            ),
        }

    router = None
    effective_mode = mode
    if mode in {"llm", "auto", "mock"}:
        settings = Settings(_env_file=None) if mode == "mock" else Settings()
        if mode == "mock":
            settings = Settings(llm_provider="mock", _env_file=None)
        router = build_llm_router(settings, store=MemoryStore())
        if not router.is_configured:
            if mode == "llm":
                return {
                    "status": "UNCONFIGURED",
                    "message": "LLM not configured; pass --mode rule_based or set API keys.",
                }
            effective_mode = "rule_based"
        else:
            effective_mode = router.provider

    run_tracker = RunCapTracker(max_calls=max_rows)
    field_pairs = (
        ("category", "human_category"),
        ("sentiment", "human_sentiment"),
        ("impact_direction", "human_impact_direction"),
        ("potential_impact", "human_potential_impact"),
        ("surprise", "human_surprise"),
        ("horizon", "human_horizon"),
    )
    matches = {pred_k: 0 for pred_k, _ in field_pairs}
    totals = {pred_k: 0 for pred_k, _ in field_pairs}
    per_row_results: list[dict] = []

    now = datetime.now(UTC)
    for row in labeled_rows[:max_rows]:
        headline = sanitize_text(row.get("headline") or "", max_len=280)
        body = sanitize_text(row.get("body_excerpt") or "", max_len=300) or None
        pub = _parse_dt(row.get("published_at")) or now
        record = NewsItemRecord(
            source=str(row.get("source") or "official"),
            source_tier=str(row.get("source_tier") or "official"),
            classification=str(row.get("classification") or "FACT"),
            url=str(row.get("url") or f"https://example.com/{row.get('item_id', '0')}"),
            title=headline,
            body=body,
            published_at=pub,
            fetched_at=now,
            content_hash=compute_content_hash(headline, body),
        )
        cluster_id = compute_event_cluster_id(headline, body)
        pred = None
        if router is not None and router.is_configured and mode != "rule_based":
            pred = _label_item_with_llm(
                item=record,
                cluster_id=cluster_id,
                age_hours=0.5,
                router=router,
                run_tracker=run_tracker,
            )
        if pred is None:
            pred = rule_based_label(record, cluster_id=cluster_id)

        row_eval = {"item_id": row.get("item_id"), "source": pred.get("explanation_source")}
        for pred_k, human_k in field_pairs:
            human_val = str(row.get(human_k) or "").strip().lower()
            if not human_val:
                continue
            pred_val = str(pred.get(pred_k, "")).strip().lower()
            totals[pred_k] += 1
            if pred_val == human_val:
                matches[pred_k] += 1
            row_eval[pred_k] = {"human": human_val, "pred": pred_val, "match": pred_val == human_val}
        per_row_results.append(row_eval)

    agreement = {
        k: (round(matches[k] / totals[k], 4) if totals[k] > 0 else None)
        for k, _ in field_pairs
    }
    return {
        "status": "OK",
        "csv_path": str(csv_path),
        "mode_used": effective_mode,
        "total_rows": len(rows),
        "evaluated_rows": len(per_row_results),
        "field_totals": totals,
        "field_matches": matches,
        "agreement": agreement,
    }


def _parse_dt(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw.strip())
        return dt.astimezone(UTC) if dt.tzinfo else dt.replace(tzinfo=UTC)
    except ValueError:
        return None


def main() -> int:
    parser = argparse.ArgumentParser(description="Evaluate news labelling vs human golden set CSV.")
    parser.add_argument(
        "--csv",
        type=Path,
        default=ROOT / "data" / "golden" / "news_golden_set.csv",
        help="Path to news golden set CSV.",
    )
    parser.add_argument(
        "--mode",
        choices=("auto", "rule_based", "llm", "mock"),
        default="auto",
        help="Labelling backend to evaluate against filled human labels.",
    )
    parser.add_argument("--max-rows", type=int, default=100)
    args = parser.parse_args()
    report = evaluate_golden_csv(args.csv, mode=args.mode, max_rows=args.max_rows)
    print(json.dumps(report, indent=2))
    return 0 if report.get("status") in {"OK", "NO_HUMAN_LABELS"} else 1


if __name__ == "__main__":
    raise SystemExit(main())

