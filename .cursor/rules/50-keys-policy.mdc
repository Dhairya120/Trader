---
description: Keys and offline fixture policy until Groww market data provider credentials are configured
alwaysApply: true
---

Scope: apply to all work in this repo until the market data provider key (Groww) is configured.

# Keys policy

- The market data provider key (Groww) is NOT available yet. Build everything provider-agnostic and test it against clearly labelled fixtures. Do not build a provider-specific integration yet. Mark every live-data check NOT VERIFIED, never VERIFIED.
- Free LLM keys (Google Gemini free tier as primary, Groq as fallback) may be added by the user in .env at any time. Use them only when present in the environment. When a key is missing, the UI shows "LLM not configured": no errors, no fake output.
- Never ask the user for secrets. Never open, print, echo or quote .env, tokens or keys, not in logs, tests, task artifacts or summaries.
- Send LLMs only public news text and precomputed market facts. Never send paper trades, journal entries, account details or anything personal. Enforce this with an allowlist payload builder and a test.
- Fixture results are plumbing tests, never market evidence. Never report fixture numbers as accuracy, edge or profitability.
- Record every key-dependent item still open in docs/DEFERRED.md.
- Finish one stage at a time, stop at each gate, and report VERIFIED / NOT VERIFIED / FAILED with evidence.

