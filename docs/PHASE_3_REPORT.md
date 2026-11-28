# Phase 3 Completion Report

**Date:** 2026-11-28  
**Scope:** News intelligence ingestion, deduplication, staleness/classification tagging, Facts JSON boundary, `LLMClient`, schema validator, and numeric guard (`docs/PRD.md` §8, `docs/ROADMAP.md` Phase 3).

---

## Verified

- **Integration documentation (`docs/integrations/news_and_llm.md`) & config (`config/news_feeds.yaml`):**
  - Verified official RSS/XML endpoints (RBI Press Releases, RBI Notifications, SEBI, PIB, NSE Corporate Announcements, BSE Corporate Announcements) and OpenAI/Anthropic/Gemini API specs with URLs and date `2026-11-28`.
- **News ingestion & sanitization (`backend/news/ingest.py`, `backend/news/feeds.py`):**
  - RSS 2.0 + Atom parsing, `(source, url)` + `content_hash` deduplication, `FACT | RUMOUR` classification, `published_at` / `fetched_at` UTC storage, dynamic `age_minutes` / `age_hours`, `is_stale` (>24h default) and `is_breaking` (<=2h) flags, and prompt-injection/HTML sanitization (`sanitize_text`).
  - Live `POST /api/news/refresh` probe fetched and inserted **542** deduplicated official items from live feeds; `SEBI RSS` returned `ConnectError` and was cleanly reported in `feed_errors` without fabricating items.
- **Facts JSON, schema check, & numeric guard (`backend/ai/`):**
  - `build_facts_document` constructs `Facts JSON` strictly from stored quotes, breadth, indicators, structure, and news items, explicitly listing `missing_inputs` and `stale_inputs`.
  - `parse_summary_json` validates strict JSON shape and verifies every `fact_id` citation exists in the input facts.
  - `verify_numeric_guard` extracts numbers from LLM prose and rejects any ungrounded number (`NumericGuardError`), allowing at most 1 regeneration before returning `status: "REJECTED"` and withholding unverified text (verified in `test_numeric_guard_rejects_ungrounded_numbers_and_regenerates`).
  - `build_llm_client` selects `openai`, `openai_compatible`, `anthropic`, or `gemini` via `.env`; when unconfigured, `/api/ai/summary` cleanly returns `status: "UNAVAILABLE"` alongside the real `facts` payload (verified in test and live probe).
- **Frontend UI & bundle check:**
  - Added News Feed panel (`FACT`/`RUMOUR` badges, age, stale flags, refresh button) and AI Market Summary panel (`Explain facts`, `Facts JSON` inspector, cited `fact_id` pills, `UNAVAILABLE`/rejection states).
  - `npm run lint` (`tsc --noEmit && next lint`) and `npm run build` passed with zero warnings/errors.

---

## Not Verified / Known Gaps

1. **Live LLM API call:** `LLM_PROVIDER`, `LLM_MODEL`, and `LLM_API_KEY` are blank in `.env` (pending owner selection per `docs/PRD.md` §16.3), so live network calls to OpenAI/Anthropic/Gemini were not executed; end-to-end schema + numeric-guard verification used deterministic stub `LLMClient` tests.
2. **SEBI RSS feed reachability:** `https://www.sebi.gov.in/sebirss.xml` returned `ConnectError` from this host during the live probe; feed failures are surfaced in `feed_errors` without breaking other feeds.
3. **Postgres `news_items` persistence:** Verified against `MemoryStore`; live PostgreSQL persistence awaits Docker/TimescaleDB setup.
4. **Global markets / FII-DII feeds:** Intentionally marked `UNAVAILABLE` per `docs/PRD.md` §4 until licensed sources are chosen.
5. **Phase 4+:** Risk engine, setups, paper trading, and journal are not started yet.

