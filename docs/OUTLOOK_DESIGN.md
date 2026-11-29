# Market Outlook Module — Technical Design (`docs/OUTLOOK_DESIGN.md`)

**Status:** Stage 1 design deliverable (pre-implementation; awaiting approval).  
**Scope:** Probabilistic bias engine for `NIFTY 50`, `SENSEX`, and `NIFTY BANK` (exchange tradingsymbols resolved via `backend/market/universe.py`) across `pre_market`, `intraday`, and `next_session` horizons.  
**Core Principle:** Probabilistic bias with explicit uncertainty, zero look-ahead, append-only accountability, and strict `NO_CALL` gating. **Not investment advice and not a trade signal.**

---

## 1. Existing Modules Reused (No Behavior Changes Without Approval)

| Concern | Reused Module / Symbol | Role in Market Outlook |
|---|---|---|
| Instrument universe | `backend/market/universe.py` (`HEADLINE`, `SECTORS`, `resolve`) | Resolve `NIFTY 50`, `NIFTY BANK`, `SENSEX`, and sector indices from synced dump |
| Session & IST timing | `backend/market/session.py` (`IST`, `SessionState`, `evaluate_session`), `market/holidays.py` | IST horizon scheduling (`08:30–09:10`, `09:15–15:30`, `>15:30`), trading-day advancement, `UNKNOWN` safety |
| Candles & freshness | `backend/ingest/candles.py`, `resample.py`, `freshness.py` | Point-in-time `1m` / `15m` / `1h` / `1d` bars (`valid_bars`), freshness check (`LIVE` vs closed/stale/simulated) |
| Indicators & structure | `backend/indicators/ta.py`, `backend/indicators/structure.py` (`analyze_structure`) | Trend state, distance from VWAP/EMAs, RSI, ADX, ATR regime, S/R distance, gap, opening range |
| Breadth & sectors | `backend/market/breadth.py` (`compute_sector_performance`, `compute_breadth_and_movers`, `external_unavailable_panels`) | Sector ranking, subscribed A/D breadth, Bank Nifty vs Nifty relative strength, explicit `UNAVAILABLE` external cues |
| News & safety | `backend/news/feeds.py`, `backend/news/ingest.py` (`sanitize_text`, `compute_content_hash`, `classify_item`) | Tier-1/2 `FACT` filtering, `RUMOUR` & stale exclusion, prompt-injection sanitization |
| LLM & numeric guard | `backend/ai/client.py` (`LLMClient`, `build_llm_client`), `backend/ai/guard.py` (`verify_numeric_guard`) | Structured JSON news labelling & outlook explanation, schema validation, numeric grounding |
| Scenarios & risk ref | `backend/backtest/scenarios.py`, `backend/setups/engine.py` | Expected return/ATR range reference; optional `outlook_filter_enabled` integration (default `false`) |
| Persistence & jobs | `backend/app/store.py`, `backend/app/schema.py`, `backend/worker.py` | Append-only forecast ledger, outcomes resolution, scorecard queries, IST scheduler jobs |

---

## 2. Horizons & Class Definitions

Configurable in `config/outlook.yaml` (validated via schema loader in `backend/outlook/config.py`):

| Horizon Key | Schedule / Generation (IST) | Prediction Target | Purge / Embargo | Class Threshold ("FLAT") |
|---|---|---|---|---|
| `pre_market` | `08:30–09:10 IST` on trading days | Today's official close vs previous close | 1 trading session | `\|ret\| < flat_atr_multiple * daily_atr_pct` (`default = 0.2`) |
| `intraday` | Every 15 min while `SessionState.OPEN` | Price `+60 minutes` (`+4` 15m bars or `+60` 1m bars) vs decision bar close | 60 minutes (horizon length) | `\|ret\| < flat_intraday_atr_multiple * atr_60m_pct` (scaled cleanly from `0.2 * daily_atr` config) |
| `next_session` | After `15:30 IST` on trading days | Next trading day's close vs today's close | 1 trading session | `\|ret\| < flat_atr_multiple * daily_atr_pct` (`default = 0.2`) |

Class labels: `UP`, `FLAT`, `DOWN`.  
Notice: Expected move range (low/median/high `%` and price band) is computed **deterministically** from current ATR multiples + empirical conditional quantiles of historical returns in the active regime—never LLM-generated.

---

## 3. Architecture & Data Flow

```mermaid
flowchart LR
  Data["Candles + Quotes + Breadth + Events + News"] --> Feat["A. Point-in-Time Feature Builder"]
  Feat -->|"as_of <= decision_ts"| Model["B. Regularized Multinomial Logistic + Calibration"]
  NewsIn["Tier-1/2 FACT News (No RUMOUR/Stale)"] -->|"Untrusted input hardening"| Label["C. LLM News Labeller (JSON Schema Only)"]
  Label --> Tilt["Deterministic News Tilt [-1, +1] (Context Only)"]
  Model --> Gate["E. Gating Engine (LIVE, History, EVENT_RISK, CONFLICTING)"]
  Tilt --> Gate
  Events["config/events.yaml"] --> Gate
  Gate --> Ledger["D. Append-Only outlook_forecasts"]
  Ledger --> Outcomes["Resolved vs Official Candles -> outlook_outcomes"]
  Outcomes --> Score["Scorecard + Edge Status (NO_PROVEN_EDGE / PROVISIONAL / EDGE)"]
  Score --> PairedTest["Pre-Registered Paired Test (Log-Loss + Bootstrap CI, N>=100)"]
  PairedTest -.->|"Only if significant AND news_in_probability=true"| Model
  Gate --> LLMExplain["F. Guarded Facts-Only Explanation"]
  Ledger --> API["G. REST API + Worker IST Jobs + UI Panel"]
```

---

## 4. Component Design (Sections A–G)

### A. Point-in-Time Feature Layer (`backend/outlook/features.py`, `backend/outlook/events.py`)
Every feature builder takes an explicit `as_of: datetime` (UTC/IST-aware) and slices all series strictly with `bar.open_time <= as_of` (for closed bars: `bar_close_time <= as_of`) so altering data after `as_of` produces byte-for-byte identical features and snapshot hashes:

1. **Technicals & Structure (via `ta.py` and `structure.py`):**
   - `trend_num`: `+1` (`bullish`), `0` (`sideways`), `-1` (`bearish`), `None` (`insufficient data`)
   - `dist_vwap_atr`, `dist_ema20_atr`, `dist_ema50_atr`, `dist_ema200_atr`
   - `rsi_14`, `adx_14`, `atr_pct`, `atr_regime_ratio` (current ATR / rolling 20-bar ATR median)
   - `dist_support_atr`, `dist_resistance_atr` (from `analyze_structure` clustered S/R zones)
   - `gap_pct` (session open vs prior close), `opening_range_state` (`above_or` `+1`, `inside_or` `0`, `below_or` `-1`, or unavailable)
2. **Breadth & Relative Strength (via `breadth.py`):**
   - `breadth_ad_ratio`, `sector_rank_pct` (using `compute_sector_performance`)
   - `bank_vs_nifty_rs` (NIFTY BANK % change minus NIFTY 50 % change over horizon lookback)
   - Recorded as `None` / marked unavailable when constituent universe is unsubscribed.
3. **Volatility & External Cues:**
   - `india_vix`: populated **only** if provider supplies `NSE:INDIA VIX` quote; otherwise marked `UNAVAILABLE` and excluded from the active feature vector rather than zero-filled blindly.
   - `fii_dii`, `global_markets` (`crude`, `usdinr`, `global_indices`): default `UNAVAILABLE` via `external_unavailable_panels()`. Model records a deterministic `feature_availability` map (`present[]`, `unavailable[]`, `missing_ratio`) on every forecast and trains using available columns (missingness-safe feature schema versioned in `model_version`).
4. **Scheduled-Event Calendar (`config/events.yaml`):**
   - YAML entries for RBI MPC policy dates, US FOMC dates, Union Budget, India/US CPI releases, and major Nifty heavyweight earnings windows.
   - Each entry requires `name`, `category`, `impact` (`high | medium`), `event_time_ist` (or `UNKNOWN`), `affects[]`, `source_url`, and `verified_on` date. Unknown timings are flagged explicitly as `UNKNOWN` and **never** guessed.
   - Computes deterministic flags: `minutes_to_next_high_event`, `event_in_horizon_window`, and `has_unknown_major_event`.

### B. Quant Baseline Model & Walk-Forward Validation (`backend/outlook/model.py`, `backend/outlook/validation.py`)
- **Interpretable First (`scikit-learn` + `numpy`):** L2-regularized multinomial logistic regression (`sklearn.linear_model.LogisticRegression` inside a `Pipeline` with `SimpleImputer(strategy="mean")` and `StandardScaler`, penalty `C = 1 / l2_reg`). All preprocessing fits strictly inside each training fold.
- **Calibration:** Out-of-fold temperature scaling (`T` fitted via NLL minimization on the chronological trailing 20% validation slice inside each training fold) so predicted class probabilities + Wilson interval estimates reflect empirical frequencies.
- **Walk-Forward with Strict Purge/Embargo:**
  - Expanding training window starting after minimum warmup bars; step forward fold-by-fold.
  - Drop/purge any training sample whose target resolution window `[t_decision, t_target]` overlaps the evaluation fold start, plus explicit embargo buffer equal to the horizon length (`purge = embargo = horizon`). No random shuffling or K-fold leakage.
- **Baselines & Metrics Reported:**
  - `climatology`: exact empirical class frequencies $\pi_{\text{train}}$ computed strictly from that fold's training labels (floored at $10^{-6}$).
  - `persistence` (**smoothed probability baseline**): at decision time $t$, take the most recent realized outcome $y_{\text{last}}(t)$ whose target window closed strictly at or before $t$, and output $p_{\text{pers}}(k \mid t) = (1 - \alpha)\,\mathbf{1}[k = y_{\text{last}}(t)] + \alpha\,\pi_{\text{train}}(k)$ with configurable smoothing weight $\alpha = \text{persistence\_smoothing\_alpha} = 0.35$ (falling back to $\pi_{\text{train}}$ before the first resolved outcome). Shrinking $35\%$ toward training climatology prevents infinite log-loss penalties on repeated reversals while testing whether simple momentum persists.
  - Primary metrics: **Multi-class Log Loss**, **Multi-class Brier Score**, **paired bootstrap 95% CI on `(model_log_loss - climatology_log_loss)`**, and **10-bin Reliability / Calibration Table**. Accuracy is secondary.
- **Insufficient History Safety:** If available historical bars for `(instrument, horizon)` are below minimum sample threshold (`min_train_bars`, e.g., too short on intraday free plans), that horizon is **disabled** (`status = DISABLED_INSUFFICIENT_HISTORY`) with exact counts shown.

### C. News Layer & Forward Test (`backend/outlook/news_layer.py`, `backend/outlook/paired_test.py`)
- **Strict Source & Age Filtering:** Pulls from existing `store.load_news_items()`, keeps **only** `classification == "FACT"` and `source_tier in {"official", "reputable_publisher"}` within horizon recency window (default `<= 24h` for daily, `<= 4h` for intraday). `RUMOUR` and stale items are excluded from scoring and listed separately for transparency.
- **Event Cluster Deduplication:** Clusters near-duplicate stories across feeds using normalized title n-grams / `content_hash` similarity so one RBI/policy announcement published by 3 outlets counts once.
- **Untrusted Input + Labelling-Only LLM Step (`ai/client.py`):**
  - Sanitized text wrapped in explicit untrusted-data delimiters; instructions inside articles stripped/ignored.
  - Strict Pydantic schema output per article cluster:
    - `category`: `monetary_policy | inflation | gdp | fiscal_budget | earnings | fii_dii | crude | usdinr | geopolitics | global_markets | sector | company | other`
    - `affected_instruments`: list of index/sector keys
    - `impact_direction`: `-1 | 0 | 1`
    - `surprise`: `expected | unexpected | unknown`
    - `horizon`: `intraday | days | weeks`
    - `fact_ids`: grounded reference IDs
  - No prices, targets, or probabilities allowed in LLM labels; fails closed to unlabelled/neutral if invalid or LLM unavailable.
- **Deterministic Tilt Aggregation (`[-1.0, +1.0]`):** Weighted sum of `impact_direction * tier_weight * recency_decay * surprise_multiplier` clamped/squashed to `[-1, 1]`, storing `item_count`, `stale_excluded_count`, `rumour_excluded_count`, and `top_3_items` (`title`, `source`, `published_at`, `url`).
- **Hindsight Prevention & Pre-Registered Paired Test:**
  - `news_in_probability` defaults to `false`. News tilt is logged with every forecast as **"News tilt (context only)"**.
  - `evaluate_news_incremental_value()` runs only when resolved non-simulated forecast count `N >= min_paired_test_n` (default `100`): computes paired log-loss difference (`baseline_logloss - news_augmented_logloss`) across identical resolved timestamps with a 2,000-resample paired bootstrap 95% CI.
  - News can only enter probabilities when BOTH the CI strictly excludes `0` (positive log-loss improvement) **AND** the user manually sets `news_in_probability: true` in config.

### D. Append-Only Ledger, Outcomes & Scorecard (`backend/outlook/ledger.py`, `backend/outlook/scorecard.py`, `backend/app/schema.py`)
- **Database Schema (`backend/app/schema.py` + mirrored enforcement in `MemoryStore`):**
  - `outlook_forecasts` (append-only): `id`, `created_at_utc`, `instrument_id` (or exchange+symbol), `horizon`, `decision_time`, `target_time`, `model_version`, `feature_snapshot` (`jsonb`), `feature_hash` (`sha256` hex), `feature_availability` (`jsonb`), `prob_up`, `prob_flat`, `prob_down`, `prob_intervals` (`jsonb`), `expected_range_pct` (`jsonb`), `news_tilt_snapshot` (`jsonb`), `gating_flags` (`jsonb`), `bias_label` (`UP | FLAT | DOWN | NO_CALL`), `no_call_reason`, `data_freshness`, `is_simulated` (`boolean`).
    - PostgreSQL immutability: `CREATE RULE outlook_forecasts_no_update AS ON UPDATE TO outlook_forecasts DO INSTEAD NOTHING` + trigger raising exception on `UPDATE` or `DELETE` so both Postgres and `MemoryStore` reject mutations (`PermissionError` / DB exception in tests).
  - `outlook_outcomes`: `forecast_id PRIMARY KEY REFERENCES outlook_forecasts(id)`, `resolved_at`, `entry_price`, `exit_price`, `realised_return_pct`, `realised_class` (`UP | FLAT | DOWN`), `source`, `is_simulated`.
- **Outcome Resolution Job:** Scheduled / on-demand resolver waits until `target_time` has passed and an official candle bar covering `target_time` exists (never resolves simulated/partial gaps as real outcomes).
- **Scorecard Computation (`scorecard.py`):**
  - Excludes all rows with `is_simulated = true` from the real scorecard (`simulated_count` reported separately).
  - Returns `resolved_n`, `model_log_loss`, `climatology_log_loss`, `persistence_log_loss`, `brier_score`, `calibration_bins`, `hit_rate_by_confidence_bucket`, and `edge_status`:
    - `PROVISIONAL`: `resolved_n < min_edge_n` (e.g. `< 100`)
    - `EDGE`: `resolved_n >= min_edge_n` AND bootstrap upper CI of `(model_log_loss - min(climatology, persistence)) < 0`
    - `NO_PROVEN_EDGE`: otherwise.

### E. Gating Engine (`backend/outlook/gating.py`)
Evaluates deterministic gates in order and returns `NO_CALL` with explicit reasons if any fire:
1. `NOT_LIVE`: Intraday outlook requires `data_freshness == "LIVE"`; pre-market/next-session refuse `UNAVAILABLE` quotes/candles and clearly tag `SIMULATED` if dev provider.
2. `INSUFFICIENT_HISTORY`: Model horizon disabled or `< min_train_bars`.
3. `MISSING_FEATURES`: Missing ratio above configured cap (`max_missing_feature_ratio`) or core technicals/ATR missing.
4. `UNCALIBRATED`: Validation calibration ECE above ceiling or validation gate failed.
5. `EVENT_RISK`: High-impact scheduled event falls inside `[decision_time, target_time + buffer]`.
6. `CONFLICTING`: Model directional probability, price structure (`analyze_structure`), and non-stale news tilt strongly disagree (configurable thresholds).
- When `edge_status == "NO_PROVEN_EDGE"`, forecasts are still displayed (unless gated to `NO_CALL`) with explicit badge/label: **`context only, no proven edge`**.

### F. Grounded LLM Explanation Layer (`backend/outlook/explain.py`)
- Builds Facts JSON strictly from precomputed features, model probabilities + intervals, expected range, S/R levels, top 3 news items, scorecard `resolved_n`, and `edge_status`.
- Reuses `LLMClient` + schema validation + `verify_numeric_guard()` (`ai/guard.py`):
  - Output schema (`OutlookExplanationOut`): `{summary, drivers[{fact_id, text}], risks[], what_would_change_the_view[], edge_status_statement}`.
  - Prompt rules + validator explicitly block directional guarantee phrases (`"will go up"`, `"will go down"`, `"guaranteed"`) and ungrounded numbers; falls back cleanly to precomputed facts when LLM is absent or rejected.

### G. API, Worker Scheduler & Frontend Panel
- **Backend Endpoints (`backend/app/main.py`):**
  - `GET /api/outlook/latest?exchange=NSE&tradingsymbol=NIFTY+50&horizon=intraday` (or all horizons for the 3 headline indices)
  - `POST /api/outlook/refresh` (manual/test trigger respecting gates & `is_simulated`)
  - `GET /api/outlook/history?exchange=...&horizon=...&limit=50`
  - `GET /api/outlook/scorecard?horizon=...&include_simulated=false`
  - `POST /api/outlook/explain`
- **Scheduler Jobs (`backend/worker.py`):** IST-scheduled triggers (`08:30–09:10` pre-market, every `15m` during `OPEN` session, `15:35+` post-close next-session, and periodic `outlook_outcomes` resolution).
- **Config Flag (`config/outlook.yaml` / `Settings`):** `outlook_filter_enabled: false` default — `setups/engine.py` remains completely untouched/unaffected unless user explicitly sets `outlook_filter_enabled: true`.
- **Frontend UI (`frontend/components/MarketOutlookPanel.tsx` + `Dashboard.tsx`):**
  - Dedicated **"Market Outlook"** panel cleanly placed in the terminal layout (`tabular-nums`, dark theme, restrained colors):
    - Index & horizon selector (`NIFTY 50`, `SENSEX`, `NIFTY BANK` × `Pre-Market`, `Intraday 60m`, `Next Session`)
    - Prominent `NO_CALL` banner with exact gate reason(s) (`EVENT_RISK`, `CONFLICTING`, `NOT_LIVE`, `INSUFFICIENT_HISTORY`, etc.)
    - Bias chip + `"context only, no proven edge"` / edge status badge
    - Up / Flat / Down probability bars with confidence intervals + deterministic expected move range
    - Top feature drivers, key S/R levels, "What would change the view"
    - `"News tilt (context only)"` with score, top 3 linked headlines (source, age, tier badge) + separated stale/rumour notice
    - Mini scorecard (`Resolved N`, `Log Loss vs Baseline`, `Edge Status`, simulated exclusion note)
    - Permanent disclaimer (`Probabilistic research context, not investment advice or a trade signal`).

---

## 5. Research Data Notice, Shadow Mode Policy & Volatility Branch (Gate 2 / Stage 2b / Stage 3)

- **Gate 2 Verdict (`NO_PROVEN_EDGE`):** Daily walk-forward on 5-year offline data showed `multinomial_logistic` failed to beat historical `climatology` across `NIFTY 50`, `NIFTY BANK`, and `SENSEX`. Per policy, the model is **not** tuned to beat climatology.
- **Stage 2b (`backend/outlook/volatility.py`):** Expanding-window Ridge log-volatility walk-forward forecasting next-day `abs_ret` and `hl_range` vs `india_vix_implied`, `trailing_atr`, and `ewma` (evaluated with MAE, QLIKE, stationary block bootstrap, and Diebold-Mariano Newey-West HAC CIs).
  - **Pre-registration caveat (audit record):** The Stage 2b primary comparison (`hl_range` QLIKE vs calibrated `trailing_atr`) was selected **after** seeing earlier Stage 2b walk-forward results rather than before data inspection, so it is **not** a clean prospective pre-registration; all remaining cells are explicitly exploratory (unadjusted for multiple comparisons), and **the forward append-only PostgreSQL ledger is the real prospective out-of-sample test**.
  - **Closed Stage 2b verdict (`NO_PROVEN_EDGE` — uncalibrated ATR(14) active):** Under autocorrelation-robust DM-HAC inference, `har_log_ridge` fails to beat `trailing_atr` (`p >= 0.19` across all three indices) and stays shadow-only. Furthermore, out-of-sample training-window ATR scaling adds finite-sample estimation noise and degrades `hl_range` QLIKE across all three indices relative to uncalibrated raw `ATR(14)` (`scale = 1.0`):
    - **NIFTY 50 (`N=1147`):** raw `ATR(14)` QLIKE **`0.3928`** (MAE `0.3657%`) vs mean-calibrated **`0.4384`** (`+0.0456`, MAE `0.3274%`) and QLIKE-calibrated **`0.3992`** (`+0.0064`).
    - **NIFTY BANK (`N=1144`):** raw `ATR(14)` QLIKE **`0.3810`** (MAE `0.4435%`) vs mean-calibrated **`0.4198`** (`+0.0388`, MAE `0.4081%`) and QLIKE-calibrated **`0.3847`** (`+0.0037`).
    - **SENSEX (`N=1144`):** raw `ATR(14)` QLIKE **`0.3838`** (MAE `0.3667%`) vs mean-calibrated **`0.4275`** (`+0.0437`, MAE `0.3296%`) and QLIKE-calibrated **`0.3896`** (`+0.0058`).
    - Why: mean-matching shrinks `ATR(14)` (`~0.89x`), which inflates quadratic QLIKE penalties on right-skewed high-range days, while fold-wise QLIKE RMS estimation (`~0.98-1.02x`) adds parameter-estimation noise around `1.0`. Accordingly, `config/outlook.yaml` sets `expected_range_source: "raw_trailing_atr"` and `apply_atr_calibration: false` (uncalibrated `ATR(14)` with no fitted scaling by default), `har_log_ridge` remains shadow-only, and calibrated India VIX-implied move is surfaced purely as a secondary reference **only** when the active provider supplies its volatility index `LIVE` (`UNAVAILABLE` otherwise).
- **UI & Shadow Mode Rules while `NO_PROVEN_EDGE`:**
  - Main UI displays direction strictly as **"context only"** (`structure`, `events`, `news tilt`, gating `NO_CALL` reasons) with **no directional probabilities shown**.
  - `multinomial_logistic` runs in **shadow mode**, logging paired forecasts alongside `climatology` and `smoothed_persistence` baselines under one `forecast_group_id` to real PostgreSQL (PostgreSQL 16 or newer, tested on 19; `outlook_forecasts` / `outlook_outcomes`; **no `MemoryStore`**), surfaced only in a hidden Diagnostics view.
  - **Runtime vs Migration Role Boundary:** App runtime Outlook ledger access (`append_forecast_bundle`, `append_outcome`, scorecard reads) uses **only** the restricted non-owner `outlook_writer` role (`OUTLOOK_LEDGER_DATABASE_URL`, enforced at startup without `SUPERUSER`/`CREATEDB`/`CREATEROLE` or mutation privileges). Owner credentials (`DATABASE_URL` / `postgres`) are strictly for schema migrations (`python -m app.schema`) and isolated throwaway verification (`scripts/verify_outlook_postgres.py` -> `market_verify`).
- **Unofficial Research CSVs:** `data/research/*.csv` are Yahoo Finance v8 archives marked **research-only and unofficial** (see `data/research/metadata.yaml` and `docs/DATA_SETUP.md`). Before any live/paper-gated use, all backtests, walk-forwards (`1d` and `15m`), calendar checks, and ledger resolution must be re-run exclusively on authenticated Kite Connect or official NSE exchange candles.

## 6. Verification Plan

1. Unit & integration tests in `backend/tests/test_outlook.py` covering:
   - Point-in-time isolation (mutating data after `as_of` never changes features at `as_of`).
   - Walk-forward purge/embargo (no target window overlaps between train and validation folds).
   - Held-out probability calibration & log-loss/Brier/reliability calculations.
   - Ledger append-only enforcement (`UPDATE` and `DELETE` rejected in `MemoryStore` + Postgres trigger/rule DDL verified).
   - Gating conditions: `EVENT_RISK`, `CONFLICTING`, stale/closed `NOT_LIVE`, missing core features, and `is_simulated` flagging + real scorecard exclusion.
   - News: `RUMOUR` & stale exclusion, event-cluster deduplication, prompt-injection fixtures, numeric guard + banned-phrase check (`"will go up"`/`"will go down"`).
2. Frontend TypeScript/ESLint (`tsc --noEmit && next lint && next build`) + backend `ruff` and full `pytest`.
3. Every stage gate produces explicit `VERIFIED | NOT VERIFIED | FAILED` evidence (explicitly noting offline/Postgres/live-market limits where applicable).

