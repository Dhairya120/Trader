# Market Outlook — Research, Architecture & Stage 1–6 Report

**Generated:** 2026-11-29  
**Branch:** `feature/pending-work`  
**Status Badge:** **`NO_PROVEN_EDGE` — Research Context Only (`outlook_filter_enabled: false`, `news_in_probability: false`)**

---

## 1. Executive Verdict

1. **Daily Direction (`MultinomialLogisticModel`):** Walk-forward evaluation over 5 years of unofficial research daily candles (`NIFTY 50`, `NIFTY BANK`, `SENSEX`) failed to beat simple historical `climatology` or `smoothed_persistence`. Per non-negotiable policy, the model is **not** tuned or forced to pass; `edge_status` remains `NO_PROVEN_EDGE`, directional probabilities are hidden from the main UI (`direction_mode: CONTEXT_ONLY`), and `setups/engine.py` stays completely decoupled (`outlook_filter_enabled: false`).
2. **Expected Move Range (`Stage 2b`):** Under autocorrelation-robust Diebold-Mariano HAC testing, `har_log_ridge` does not outperform trailing ATR (`p >= 0.19`) and remains shadow-only. Uncalibrated raw `ATR(14)` (`expected_range_source: raw_trailing_atr`, `apply_atr_calibration: false`) achieved the lowest holdout QLIKE across all three indices and serves as the active range reference. India VIX implied move appears strictly when a live VIX quote is present (`UNAVAILABLE` otherwise).
3. **Intraday & Longer Groww Daily Validation:** Deferred pending paid Groww market data key (`docs/DEFERRED.md`).

---

## 2. Architecture by Stage (1–6)

| Stage | Scope | Key Modules / Files | Verification State |
|---|---|---|---|
| **Stage 1** | Point-in-time feature extraction, scheduled-event calendar (`config/events.yaml`), anti-lookahead slicing | `backend/outlook/features.py`, `backend/outlook/events.py` | Verified in unit tests |
| **Stage 2a** | Walk-forward multinomial logistic regression with purge/embargo, temperature scaling, `climatology` & `smoothed_persistence` baselines, paired bootstrap CI | `backend/outlook/model.py`, `backend/outlook/validation.py` | Verified (`NO_PROVEN_EDGE`) |
| **Stage 2b** | Volatility walk-forward (`har_log_ridge` shadow vs `raw_trailing_atr` active, VIX live reference, DM-HAC CIs) | `backend/outlook/volatility.py` | Verified (`raw_trailing_atr` active) |
| **Stage 3** | Append-only PostgreSQL ledger (`outlook_forecasts`, `outlook_outcomes`, immutable triggers/rules, restricted `outlook_writer` role), NO_CALL gating (`NOT_LIVE`, `INSUFFICIENT_HISTORY`, `MISSING_FEATURES`, `UNCALIBRATED`, `EVENT_RISK`, `CONFLICTING`), Diagnostics UI | `backend/outlook/ledger.py`, `backend/outlook/gating.py`, `backend/outlook/resolver.py`, `backend/outlook/scorecard.py`, `scripts/verify_outlook_postgres.py` | Verified on PostgreSQL 19.0 |
| **Stage 4** | News intelligence labelling, event cluster dedupe, strict `RUMOUR`/stale exclusions, deterministic `news_tilt` in `[-1, 1]` (`context only`), pre-registered paired incremental log-loss test (`evaluate_news_incremental_value`) | `backend/news/intelligence.py`, `backend/outlook/news_layer.py`, `backend/outlook/service.py` | Offline unit/API verified; live RSS golden labels pending user annotation |
| **Stage 5** | Free-tier LLM abstraction (`Gemini` primary + `Groq` fallback via OpenAI-compatible API, `mock` tests), RPM limiter, persistent daily budgets (`llm_budget_usage`), per-run caps, hash cache (`llm_response_cache`), 429 exponential backoff, automatic fallback, privacy allowlist (`backend/ai/privacy.py`), raw output audit (`llm_audit_logs`) | `config/llm.yaml`, `docs/integrations/llm.md`, `backend/ai/config.py`, `backend/ai/privacy.py`, `backend/ai/client.py` | Mock/offline verified; **Live Gemini/Groq calls NOT VERIFIED until user runs `scripts/llm_smoke_test.py`** |
| **Stage 6** | Guarded explanation layer for Market Outlook (`POST /api/outlook/explain`), numeric guard + banned-phrase guard (`"will go up"`/`"will go down"` rejected) + `NO_PROVEN_EDGE` enforcement + fallback to precomputed `RULE_BASED` context | `backend/outlook/explain.py`, `backend/ai/guard.py`, `backend/ai/schema.py`, `frontend/components/MarketOutlookPanel.tsx` | Verified in offline tests |

---

## 3. Non-Negotiable Safeguards

- **Privacy Allowlist (`backend/ai/privacy.py`):** Only public news text and precomputed market/outlook facts reach any LLM. Journal entries, paper-trade fills, account capital, daily loss figures, credentials, and personal fields are stripped by construction and actively rejected by `assert_allowlist_payload`.
- **Untrusted Input & Prompt Injection Defense (`backend/news/ingest.py`, `backend/news/intelligence.py`):** HTML stripping, control-char filtering, extended prompt-injection regex scrubbing, and `<<<UNTRUSTED_ARTICLE_TEXT>>>` delimiters isolate untrusted RSS headlines/descriptions.
- **No Historical Backfill:** Stale articles (`age_hours > news_stale_hours`) and `RUMOUR` items are **never** sent to an LLM (`process_news_intelligence` skips them cleanly).
- **Rule-Based Labelling Integrity:** When no LLM key is present, budget/RPM caps are hit, or an LLM output is rejected, news intelligence uses keyword rules explicitly tagged `explanation_source = "RULE_BASED"` — never disguised as `"AI"`.
- **Append-Only Forward Test:** `outlook_forecasts` and `outlook_outcomes` enforce DB immutability rules and restricted runtime role `outlook_writer` (`SELECT, INSERT` only). Simulated rows (`is_simulated = true`) are permanently excluded from real edge scorecards.

