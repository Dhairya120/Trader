"""Harmless single-headline smoke test for the configured free-tier LLM router.

Usage:
    backend\\.venv\\Scripts\\python.exe scripts\\llm_smoke_test.py  (or .venv\\Scripts\\python.exe)

Never prints API keys, environment variables, auth headers, or full prompts/payloads.
Prints strictly status, provider, model, latency, and token counts when available.
"""

from __future__ import annotations

import json
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from ai.client import RunCapTracker, build_llm_router
from ai.privacy import build_llm_allowlist_payload
from ai.schema import parse_news_intelligence_json
from app.config import Settings
from app.store import MemoryStore
from news.intelligence import _NEWS_LABEL_SYSTEM_PROMPT


def main() -> int:
    settings = Settings()
    store = MemoryStore()
    router = build_llm_router(settings, store=store)
    if not router.is_configured:
        print("status=UNCONFIGURED provider=none model=none message=\"LLM not configured\"")
        return 1

    now = datetime.now(UTC)
    sample_headline = (
        "Reserve Bank of India Monetary Policy Committee keeps policy repo rate "
        "unchanged at 6.50 percent with neutral stance."
    )
    facts_doc = {
        "as_of": now.isoformat(),
        "session_state": "PUBLIC_SMOKE_TEST",
        "facts": [
            {
                "id": "f_news_0",
                "kind": "news",
                "label": "RBI Press Releases",
                "value": sample_headline,
                "source": "RBI Press Releases",
                "source_tier": "official",
                "classification": "FACT",
                "age_hours": "0.1",
            }
        ],
        "missing_inputs": [],
        "stale_inputs": [],
        "news": [
            {
                "fact_id": "f_news_0",
                "source": "RBI Press Releases",
                "source_tier": "official",
                "classification": "FACT",
                "title": f"<<<UNTRUSTED_ARTICLE_TEXT>>> {sample_headline} <<<END_UNTRUSTED_ARTICLE_TEXT>>>",
                "body": None,
                "published_at": now.isoformat(),
                "age_hours": "0.1",
                "is_stale": False,
                "url": "https://rbi.org.in/smoke-test-public-headline",
                "content_hash": "smoke_test_public_rbi_headline_v1",
            }
        ],
    }
    allowlisted = build_llm_allowlist_payload(task_type="news_label", market_facts=facts_doc)

    t0 = time.monotonic()
    res = router.run_structured_task(
        task_type="news_label",
        content_hash="smoke_test_public_rbi_headline_v1",
        allowlist_payload=allowlisted,
        facts_doc=allowlisted,
        system_prompt=_NEWS_LABEL_SYSTEM_PROMPT,
        parser_fn=lambda raw: parse_news_intelligence_json(raw, {"f_news_0"}),
        run_tracker=RunCapTracker(max_calls=1),
    )
    elapsed_ms = round((time.monotonic() - t0) * 1000.0, 2)
    audit = store.list_llm_audit_logs(limit=1)
    latest = audit[0] if audit else {}

    summary = {
        "status": res.get("status"),
        "provider": res.get("provider"),
        "model": res.get("model"),
        "latency_ms": latest.get("latency_ms") or elapsed_ms,
        "prompt_tokens": latest.get("prompt_tokens"),
        "completion_tokens": latest.get("completion_tokens"),
        "total_tokens": latest.get("total_tokens"),
        "fallback_used": bool(res.get("fallback_used")),
        "schema_valid": res.get("status") == "OK",
    }
    print(json.dumps(summary))
    return 0 if res.get("status") == "OK" else 2


if __name__ == "__main__":
    raise SystemExit(main())

