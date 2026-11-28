# News Feeds & LLM Client Integration Notes (Phase 3)

**Date read:** 2026-11-28  
**Scope:** Phase 3 news ingestion (`backend/news/`) and grounded AI summary (`backend/ai/`).

## Official RSS / XML Feeds

Official Indian regulatory, government, and exchange feeds are configured in `config/news_feeds.yaml` (`source_tier = official`, `classification = FACT`):

| Source | URL | Date read |
|---|---|---|
| RBI Press Releases | https://rbi.org.in/pressreleases_rss.xml | 2026-11-28 |
| RBI Notifications | https://rbi.org.in/notifications_rss.xml | 2026-11-28 |
| SEBI RSS | https://www.sebi.gov.in/sebirss.xml | 2026-11-28 |
| PIB India (English) | https://pib.gov.in/RssMain.aspx?ModId=6&Lang=1&Regid=3 | 2026-11-28 |
| NSE Corporate Announcements | https://nsearchives.nseindia.com/content/RSS/Online_announcements.xml | 2026-11-28 |
| BSE Corporate Announcements | https://www.bseindia.com/data/xml/announcements.aspx | 2026-11-28 |

### Operational & Safety Rules
- **Terms & Best-Effort Handling:** Some exchange endpoints (e.g. `nsearchives.nseindia.com` or `bseindia.com`) may throttle or require browser-like headers/cookies and reject automated HTTP clients. A failing feed logs the error and is skipped; no news item is ever fabricated.
- **Original Time & Age:** Store `published_at` (UTC) and `fetched_at` (UTC). Compute age dynamically; articles older than `NEWS_STALE_HOURS` (default `24`) are flagged `is_stale = true` and must never be labelled breaking.
- **Deduplication:** Enforce `UNIQUE (source, url)` in `news_items` and deduplicate across feeds using normalized `content_hash`.
- **Untrusted Text:** Strip HTML, control characters, and prompt-injection markers from article titles and summaries before passing them inside structured JSON to `LLMClient`.

## LLMClient Providers (Env-Selected)

Selected at runtime strictly via `.env` (`LLM_PROVIDER`, `LLM_MODEL`, `LLM_API_KEY`, optional `LLM_BASE_URL`). When unset, AI summary endpoints return `UNAVAILABLE` without inventing commentary.

| `LLM_PROVIDER` | Endpoint | Auth Header | Official Docs (Date read) |
|---|---|---|---|
| `openai` / `openai_compatible` | `https://api.openai.com/v1/chat/completions` (or `LLM_BASE_URL`) | `Authorization: Bearer <key>` | https://platform.openai.com/docs/api-reference/chat (2026-11-28) |
| `anthropic` | `https://api.anthropic.com/v1/messages` | `x-api-key: <key>`, `anthropic-version: 2023-06-01` | https://docs.anthropic.com/en/api/messages (2026-11-28) |
| `gemini` | `https://generativelanguage.googleapis.com/v1beta/models/<model>:generateContent` | `x-goog-api-key: <key>` | https://ai.google.dev/api/all-methods (2026-11-28) |

### Numeric Guard & Schema Rules
- Input: precomputed **Facts JSON** (`as_of`, `session_state`, `facts[]`, `missing_inputs[]`, `stale_inputs[]`, sanitized `news[]`).
- Output: strict JSON matching `summary`, `reasons[]` (`fact_id` + `text`), `risks[]`, `what_would_change_the_view[]`, `missing_or_stale_notice`.
- Guard: reject any output whose `fact_id` is absent from input facts or whose prose contains any numeric token not present in the input Facts JSON. Retry at most once; if still invalid, surface an error and withhold the unverified text.

