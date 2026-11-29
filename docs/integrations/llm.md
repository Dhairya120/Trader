# Free-Tier LLM Providers & Safety Configuration

**Date read:** 2026-11-29  
**Scope:** Stage C provider-agnostic LLM layer (`backend/ai/`), news intelligence labelling (`backend/news/`), and Market Outlook grounded explanations (`backend/outlook/explain.py`).

All provider URLs, default model identifiers, structured-output options, and free-tier quotas are loaded from [`config/llm.yaml`](../../config/llm.yaml) rather than hardcoded in Python.

## Provider Matrix

| Role | Provider | OpenAI-Compatible Base URL | Default Model | Structured Output | Official Docs (`date_read: 2026-11-29`) |
|---|---|---|---|---|---|
| Primary | `gemini` | `https://generativelanguage.googleapis.com/v1beta/openai` | `gemini-3.5-flash-lite` | `response_format: {"type": "json_object"}` (and `json_schema` on supported models) | [Gemini OpenAI Compat](https://ai.google.dev/gemini-api/docs/openai), [Structured Outputs](https://ai.google.dev/gemini-api/docs/structured-output), [Rate Limits](https://ai.google.dev/gemini-api/docs/rate-limits) |
| Fallback | `groq` | `https://api.groq.com/openai/v1` | `llama-3.1-8b-instant` | `response_format: {"type": "json_object"}` / `json_schema` (`strict: true` on `openai/gpt-oss-*` models) | [Groq OpenAI Compat](https://console.groq.com/docs/openai), [Structured Outputs](https://console.groq.com/docs/structured-outputs), [Rate Limits](https://console.groq.com/docs/rate-limits) |
| Test | `mock` | Local in-process mock | `mock-deterministic-v1` | Deterministic JSON | Offline contract tests only |

## Documented Free-Tier Quotas & Conservative App Budgets

1. **Google Gemini Free Tier** (`ai.google.dev/gemini-api/docs/rate-limits`, read `2026-11-29`):
   - Quotas are project-scoped across **RPM**, **TPM (input)**, and **RPD** (reset midnight Pacific Time; HTTP `429` `RESOURCE_EXHAUSTED` on limit).
   - Flash variants (`gemini-3.5-flash-lite`, `gemini-3.6-flash`, `gemini-3.8-flash`; deprecated `gemini-2.5-flash` scheduled for shutdown Dec 1, 2026) typically expose up to ~`15 RPM` and ~`1,000–1,500 RPD` depending on project/model. Exact live project limits are visible in Google AI Studio.
   - **App safety caps in `config/llm.yaml`:** `10 RPM`, `250 RPD`, `per_run_cap = 15`.
   - **Free-Tier Privacy Note:** Google's Free Tier permits Google review/improvement usage on submitted prompts and responses. Accordingly, [`backend/ai/privacy.py`](../../backend/ai/privacy.py) enforces a strict allowlist so **only** public news text and precomputed market facts can ever reach an LLM payload; journal, paper-trade, account, and credential fields are stripped/rejected.

2. **Groq Free Tier** (`console.groq.com/docs/rate-limits`, read `2026-11-29`):
   - Quotas are organization-scoped (`HTTP 429` with `retry-after`).
   - Verified Free Tier limits on `console.groq.com`:
     - `llama-3.1-8b-instant`: `30 RPM`, `14,400 RPD`, `6,000 TPM`, `500,000 TPD`.
     - `llama-3.3-70b-versatile`: `30 RPM`, `1,000 RPD`, `12,000 TPM`, `100,000 TPD`.
     - `openai/gpt-oss-20b` / `openai/gpt-oss-120b` (strict `json_schema` structured outputs): `30 RPM`, `1,000 RPD`, `8,000 TPM`, `200,000 TPD`.
   - **App safety caps in `config/llm.yaml`:** `15 RPM`, `400 RPD`, `per_run_cap = 15` (stays well under both `6,000 TPM` and daily RPD limits).

## Environment Keys & Unconfigured Behavior

- Keys are read **only** from environment / `.env`:
  - `GEMINI_API_KEY` (primary) and `GROQ_API_KEY` (fallback).
  - Backwards-compatible legacy overrides remain supported: `LLM_PROVIDER`, `LLM_MODEL`, `LLM_API_KEY`, `LLM_BASE_URL`.
- Never place keys in `.env.example`, config files, logs, or chat.
- When no key is configured:
  - Live LLM calls are completely disabled.
  - UI displays `"LLM not configured"`.
  - News intelligence falls back cleanly to deterministic rule-based tagging tagged `RULE_BASED` (never labelled `"AI"`).

