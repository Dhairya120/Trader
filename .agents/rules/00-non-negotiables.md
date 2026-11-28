---
description: Non-negotiable rules for the Indian market intelligence platform
alwaysApply: true
---

# Non-negotiables

Source of truth: `docs/PRD.md`. If a request conflicts with it, stop and ask.

## Data honesty
- Never fabricate, hard-code, or randomly generate market data, news, or prices in the live system.
- Every displayed market value carries `source`, `exchange_timestamp`, `received_at`, and a freshness state: `LIVE | DELAYED | STALE | UNAVAILABLE | SIMULATED`.
- Simulated data is allowed only when `APP_ENV=development`, only via `SimulatedProvider`, and must show a visible SIMULATED watermark.
- If data is missing or stale, show that. Never fill the gap with an estimate.
- Resolve instrument tokens from the provider's instrument dump. Never hard-code them.

## AI and numbers
- The LLM never produces entry, stop-loss, targets, position size, or probabilities. Those come only from deterministic code in the risk/quant modules.
- The LLM receives precomputed facts as JSON and returns schema-validated JSON. Reject output containing numbers not in the input facts.
- Probabilities must be empirical (historical frequency) with a minimum sample size; otherwise display `INSUFFICIENT DATA`.

## Scope and safety
- No live order placement code anywhere. Paper trading only.
- Single-user, personal use only. Do not add features that redistribute market data.
- No profit guarantees in copy or UI. Keep the "analysis tool, not investment advice" notice visible.
- Never widen a stop-loss, never auto-increase size after a loss, stop actionable setups once the daily loss limit is hit.

## Secrets
- Secrets live only in backend `.env`. Keep `.env.example` current. Never log tokens, never ship secrets to frontend code, never commit `.env` or `.kite_token.json`.

## Time
- Store UTC, display `Asia/Kolkata`. Session logic (pre-open 09:00–09:15, regular 09:15–15:30) uses IST.
- If the holiday calendar is unavailable, state is `UNKNOWN`, never "open".

## How to work
- Build only the phase you were asked to build. Ask before expanding scope.
- Before integrating an external API, read its current official docs (use `@Web`/`@Docs`) and save notes to `docs/integrations/<name>.md`, with source URLs and the date read.
- Write tests with the code (indicators, session logic, risk math). Finish each phase with `docs/PHASE_N_REPORT.md` stating what is verified, what is not, and known gaps.
- Prefer small, reviewable commits. Do not generate the whole project in one pass.
