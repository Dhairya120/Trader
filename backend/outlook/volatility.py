"""Stage 2b: Next-day volatility and high-low expected-range forecasting + walk-forward.

Targets evaluated over t -> t+1:
  - `abs_ret`: |Close_{t+1} - Close_t| / Close_t * 100 (%)
  - `hl_range`: (High_{t+1} - Low_{t+1}) / Close_t * 100 (%)

Baselines (zero future leakage):
  - `india_vix_implied`: VIX_t / sqrt(252) scale-calibrated strictly inside each training fold
    for both `abs_ret` and `hl_range` (falling back to sqrt(2/pi) / sqrt(4*ln 2) if VIX absent).
  - `trailing_atr`: 14-day Wilder ATR / Close_t * 100 scale-calibrated strictly inside each
    training fold for both `abs_ret` and `hl_range`.
  - `ewma`: RiskMetrics daily EWMA (lambda=0.94) sigma scaled by sqrt(2/pi) and sqrt(4*ln 2).

Pre-registered primary comparison (per instrument):
  - `hl_range` QLIKE vs training-window calibrated `trailing_atr` using autocorrelation-robust
    inference (Politis-Romano stationary block bootstrap + Diebold-Mariano Newey-West HAC).
  - All other target/metric/baseline pairs are labelled EXPLORATORY (multiple comparisons apply).
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time
from typing import Any

import numpy as np
from indicators.ta import atr, valid_bars
from ingest.candles import Bar
from market.session import IST
from sklearn.impute import SimpleImputer
from sklearn.linear_model import Ridge
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler

from outlook.events import EventsCalendar, evaluate_events

SQRT_2_OVER_PI = math.sqrt(2.0 / math.pi)  # ~0.797885: E[|Z|] for N(0, 1)
SQRT_4_LN_2 = math.sqrt(4.0 * math.log(2.0))  # ~1.665109: Parkinson HL / sigma ratio
SQRT_252 = math.sqrt(252.0)
EPS_PCT = 0.05  # 5 bps variance floor to keep QLIKE bounded on flat closes
EPS_VAR = EPS_PCT * EPS_PCT
DEFAULT_EXPECTED_RANGE_SOURCE = "raw_trailing_atr"


@dataclass(frozen=True)
class VolatilityMetrics:
    name: str
    sample_size: int
    mae: float
    qlike: float


@dataclass(frozen=True)
class BaselineComparison:
    baseline_name: str
    matched_n: int
    model_mae: float
    baseline_mae: float
    mae_diff: float  # model - baseline (negative = model better)
    mae_ordinary_ci_95: tuple[float, float]
    mae_block_ci_95: tuple[float, float]
    mae_dm_hac_ci_95: tuple[float, float]
    mae_role: str  # exploratory
    model_qlike: float
    baseline_qlike: float
    qlike_diff: float  # model - baseline (negative = model better)
    qlike_ordinary_ci_95: tuple[float, float]
    qlike_block_ci_95: tuple[float, float]
    qlike_dm_hac_ci_95: tuple[float, float]
    qlike_dm_stat: float
    qlike_dm_p_value: float
    qlike_role: str  # PRIMARY | exploratory
    beats_primary_or_qlike_robust: bool


@dataclass(frozen=True)
class VolatilityTargetReport:
    target: str  # abs_ret | hl_range
    sample_size: int
    fold_count: int
    model_metrics: VolatilityMetrics
    comparisons: tuple[BaselineComparison, ...]
    beats_all_baselines: bool
    verdict: str  # beats baselines | does not beat baselines


@dataclass(frozen=True)
class VolatilityWalkForwardReport:
    exchange: str
    tradingsymbol: str
    status: str  # OK | DISABLED_INSUFFICIENT_HISTORY
    reason: str | None
    primary_comparison_name: str
    beats_primary: bool
    primary_verdict: str  # beats calibrated ATR | does not beat calibrated ATR
    recommended_expected_range_source: str  # har_log_ridge | raw_trailing_atr
    multiple_comparisons_note: str
    calibration_scales: dict[str, float]
    abs_ret_report: VolatilityTargetReport | None
    hl_range_report: VolatilityTargetReport | None


def ordinary_bootstrap_ci(
    diffs: np.ndarray,
    *,
    n_resamples: int = 2000,
    seed: int = 42,
) -> tuple[float, tuple[float, float]]:
    """Ordinary i.i.d. paired bootstrap 95% CI (retained for old vs new comparison)."""
    n = len(diffs)
    if n == 0:
        return 0.0, (0.0, 0.0)
    mean_diff = float(np.mean(diffs))
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, n, size=(max(100, n_resamples), n))
    boots = np.mean(diffs[idx], axis=1)
    lo, hi = np.quantile(boots, [0.025, 0.975])
    return round(mean_diff, 6), (round(float(lo), 6), round(float(hi), 6))


def stationary_block_bootstrap_ci(
    diffs: np.ndarray,
    *,
    avg_block_len: int | None = None,
    n_resamples: int = 2000,
    seed: int = 42,
) -> tuple[float, tuple[float, float]]:
    """Politis-Romano (1994) stationary block bootstrap 95% CI for autocorrelated loss diffs."""
    n = len(diffs)
    if n == 0:
        return 0.0, (0.0, 0.0)
    b_len = max(5, int(round(n ** (1.0 / 3.0)))) if avg_block_len is None else max(1, avg_block_len)
    p_jump = min(1.0, 1.0 / b_len)
    num_rep = max(100, n_resamples)

    rng = np.random.default_rng(seed)
    starts = rng.integers(0, n, size=(num_rep, n))
    jumps = rng.random(size=(num_rep, n)) < p_jump
    jumps[:, 0] = True

    indices = np.empty((num_rep, n), dtype=np.int64)
    indices[:, 0] = starts[:, 0]
    for t in range(1, n):
        indices[:, t] = np.where(jumps[:, t], starts[:, t], (indices[:, t - 1] + 1) % n)

    boots = np.mean(diffs[indices], axis=1)
    lo, hi = np.quantile(boots, [0.025, 0.975])
    return round(float(np.mean(diffs)), 6), (round(float(lo), 6), round(float(hi), 6))


def diebold_mariano_hac_ci(
    diffs: np.ndarray,
    *,
    max_lag: int | None = None,
) -> tuple[float, float, tuple[float, float]]:
    """Diebold-Mariano statistic, p-value, and Newey-West Bartlett HAC 95% CI."""
    n = len(diffs)
    if n < 2:
        return 0.0, 1.0, (0.0, 0.0)
    mean_d = float(np.mean(diffs))
    centered = diffs - mean_d
    lag = max(1, int(4.0 * ((n / 100.0) ** (2.0 / 9.0)))) if max_lag is None else max(0, max_lag)

    gamma0 = float(np.dot(centered, centered) / n)
    long_run_var = gamma0
    for k in range(1, min(lag, n - 1) + 1):
        weight = 1.0 - (k / (lag + 1.0))
        cov_k = float(np.dot(centered[k:], centered[:-k]) / n)
        long_run_var += 2.0 * weight * cov_k

    # Guard against negative finite-sample HAC estimate by flooring at sample variance
    se = math.sqrt(max(1e-12, max(long_run_var, gamma0 * 0.25) / n))
    dm_stat = mean_d / se
    p_val = math.erfc(abs(dm_stat) / math.sqrt(2.0))
    half = 1.96 * se
    return (
        round(dm_stat, 4),
        round(p_val, 6),
        (round(mean_d - half, 6), round(mean_d + half, 6)),
    )


def _qlike_array(realized_var: np.ndarray, pred_var: np.ndarray) -> np.ndarray:
    rv = np.maximum(realized_var, EPS_VAR)
    pv = np.maximum(pred_var, EPS_VAR)
    ratio = rv / pv
    return ratio - np.log(ratio) - 1.0


def _causal_ewma_series(returns_pct: Sequence[float], lam: float = 0.94) -> list[float | None]:
    out: list[float | None] = [None] * len(returns_pct)
    if len(returns_pct) < 20:
        return out
    var = float(np.mean([r * r for r in returns_pct[:20]]))
    out[19] = math.sqrt(max(EPS_VAR, var))
    for idx in range(20, len(returns_pct)):
        r = returns_pct[idx]
        var = lam * var + (1.0 - lam) * (r * r)
        out[idx] = math.sqrt(max(EPS_VAR, var))
    return out


class LogVolatilityRidgeModel:
    """Strictly positive log-space Ridge forecaster with training Duan smearing factor."""

    def __init__(self, alpha: float = 25.0) -> None:
        self.alpha = alpha
        self.pipe: Pipeline | None = None
        self.keep_mask: np.ndarray | None = None
        self.smearing: float = 1.0
        self.fallback_mean: float = 0.8

    def fit(self, x_mat: np.ndarray, y: np.ndarray) -> None:
        y_clean = np.maximum(y.astype(float), EPS_PCT)
        self.fallback_mean = float(np.mean(y_clean)) if len(y_clean) else 0.8
        if len(y_clean) < 15 or x_mat.shape[1] == 0:
            self.pipe = None
            return
        keep_mask = np.any(~np.isnan(x_mat), axis=0)
        if not np.any(keep_mask):
            self.pipe = None
            return
        x_sub = x_mat[:, keep_mask]
        log_y = np.log(y_clean)
        pipe = Pipeline(
            [
                ("imputer", SimpleImputer(strategy="median")),
                ("scaler", StandardScaler()),
                ("ridge", Ridge(alpha=self.alpha)),
            ]
        )
        pipe.fit(x_sub, log_y)
        pred_log = np.clip(pipe.predict(x_sub), -4.0, 3.0)
        ratio = float(np.mean(y_clean / np.exp(pred_log)))
        self.smearing = max(0.5, min(2.0, ratio))
        self.keep_mask = keep_mask
        self.pipe = pipe

    def predict(self, x_mat: np.ndarray) -> np.ndarray:
        if self.pipe is None or self.keep_mask is None:
            return np.full(x_mat.shape[0], self.fallback_mean, dtype=float)
        pred_log = np.clip(self.pipe.predict(x_mat[:, self.keep_mask]), -4.0, 3.0)
        return np.maximum(EPS_PCT, self.smearing * np.exp(pred_log))


@dataclass
class _VolSample:
    idx: int
    target_dt: datetime
    features: list[float]
    y_abs: float
    y_hl: float
    vix_sigma: float | None
    atr_hl: float
    ewma_abs: float
    ewma_hl: float


def _build_vol_samples(
    *,
    exchange: str,
    tradingsymbol: str,
    bars: Sequence[Bar],
    india_vix_by_date: Mapping[date, float] | None,
    calendar: EventsCalendar | None,
    warmup: int = 25,
) -> list[_VolSample]:
    del exchange
    ordered = sorted(valid_bars(bars), key=lambda b: b.open_time)
    n = len(ordered)
    if n <= warmup + 1:
        return []

    closes = [float(b.close or 0) for b in ordered]
    opens = [float(b.open or 0) for b in ordered]
    highs = [float(b.high or 0) for b in ordered]
    lows = [float(b.low or 0) for b in ordered]

    ret_pcts: list[float] = [0.0]
    abs_rets: list[float] = [0.0]
    hl_pcts: list[float] = [
        (highs[0] - lows[0]) / closes[0] * 100.0 if closes[0] > 0 else 0.0
    ]
    gaps: list[float] = [0.0]

    for i in range(1, n):
        c_prev = closes[i - 1]
        if c_prev > 0 and closes[i] > 0:
            r = (closes[i] - c_prev) / c_prev * 100.0
            hl = max(0.0, highs[i] - lows[i]) / c_prev * 100.0
            g = abs(opens[i] - c_prev) / c_prev * 100.0
        else:
            r, hl, g = 0.0, 0.0, 0.0
        ret_pcts.append(r)
        abs_rets.append(abs(r))
        hl_pcts.append(hl)
        gaps.append(g)

    atr_series = atr(ordered, 14)
    ewma_series = _causal_ewma_series(ret_pcts, lam=0.94)

    samples: list[_VolSample] = []
    for i in range(warmup, n - 1):
        c0 = closes[i]
        c1 = closes[i + 1]
        h1 = highs[i + 1]
        l1 = lows[i + 1]
        if c0 <= 0 or c1 <= 0:
            continue

        atr_val = atr_series[i]
        ewma_val = ewma_series[i]
        if atr_val is None or ewma_val is None:
            continue
        atr_pct = float(atr_val) / c0 * 100.0

        day_t = ordered[i].open_time.astimezone(IST).date()
        day_next = ordered[i + 1].open_time.astimezone(IST).date()
        decision_dt = datetime.combine(day_t, time(15, 35), tzinfo=IST)
        target_dt = datetime.combine(day_next, time(15, 30), tzinfo=IST)

        vix_val = india_vix_by_date.get(day_t) if india_vix_by_date else None
        vix_sigma = float(vix_val) / SQRT_252 if vix_val is not None else None
        ewma_abs = SQRT_2_OVER_PI * ewma_val
        ewma_hl = SQRT_4_LN_2 * ewma_val
        atr_hl = max(EPS_PCT, atr_pct)

        evt_flag = 0.0
        if calendar is not None:
            evt = evaluate_events(
                decision_dt,
                target_dt,
                instrument=tradingsymbol,
                calendar=calendar,
                buffer_minutes=60,
            )
            if evt.event_in_horizon_window:
                evt_flag = 1.0

        abs_5 = float(np.mean(abs_rets[max(0, i - 4) : i + 1]))
        abs_21 = float(np.mean(abs_rets[max(0, i - 20) : i + 1]))
        hl_5 = float(np.mean(hl_pcts[max(0, i - 4) : i + 1]))
        hl_21 = float(np.mean(hl_pcts[max(0, i - 20) : i + 1]))

        feat_vec = [
            math.log(max(EPS_PCT, abs_rets[i])),
            math.log(max(EPS_PCT, abs_5)),
            math.log(max(EPS_PCT, abs_21)),
            math.log(max(EPS_PCT, hl_pcts[i])),
            math.log(max(EPS_PCT, hl_5)),
            math.log(max(EPS_PCT, hl_21)),
            math.log(max(EPS_PCT, ewma_val)),
            math.log(max(EPS_PCT, atr_pct)),
            gaps[i],
            math.log(max(1.0, vix_val)) if vix_val is not None else math.nan,
            evt_flag,
        ]

        y_abs = abs(c1 - c0) / c0 * 100.0
        y_hl = max(0.0, h1 - l1) / c0 * 100.0
        samples.append(
            _VolSample(
                idx=i,
                target_dt=target_dt,
                features=feat_vec,
                y_abs=y_abs,
                y_hl=y_hl,
                vix_sigma=vix_sigma,
                atr_hl=atr_hl,
                ewma_abs=ewma_abs,
                ewma_hl=ewma_hl,
            )
        )
    return samples


def _calibrate_positive_ratio(
    targets: Sequence[float],
    predictors: Sequence[float],
    *,
    fallback: float,
    min_obs: int = 5,
) -> float:
    """Training-window mean-matching multiplier sum(y) / sum(x) (zero look-ahead)."""
    if len(targets) < min_obs or len(targets) != len(predictors):
        return fallback
    denom = sum(predictors)
    if denom <= 1e-9:
        return fallback
    raw = sum(targets) / denom
    return max(0.1, min(3.0, raw))


def _calibrate_qlike_scale(
    targets: Sequence[float],
    predictors: Sequence[float],
    *,
    fallback: float,
    min_obs: int = 5,
) -> float:
    """Analytical QLIKE-optimal multiplier sqrt(mean((y/x)^2)) on training window."""
    if len(targets) < min_obs or len(targets) != len(predictors):
        return fallback
    ratios_sq = [
        max(EPS_VAR, float(y) * float(y)) / max(EPS_VAR, float(x) * float(x))
        for y, x in zip(targets, predictors)
    ]
    raw = math.sqrt(sum(ratios_sq) / len(ratios_sq))
    return max(0.1, min(3.0, raw))


def _evaluate_vol_target(
    *,
    target: str,
    y_true: np.ndarray,
    y_model: np.ndarray,
    baselines_mae: dict[str, Sequence[float | None]],
    baselines_qlike: dict[str, Sequence[float | None]],
    fold_count: int,
    n_resamples: int,
) -> VolatilityTargetReport:
    is_abs = target == "abs_ret"
    var_scale = (math.pi / 2.0) if is_abs else 1.0
    realized_var = y_true * y_true

    m_mae_arr = np.abs(y_true - y_model)
    m_qlike_arr = _qlike_array(realized_var, var_scale * (y_model * y_model))
    m_metrics = VolatilityMetrics(
        name="har_log_ridge",
        sample_size=len(y_true),
        mae=round(float(np.mean(m_mae_arr)), 6),
        qlike=round(float(np.mean(m_qlike_arr)), 6),
    )

    comps: list[BaselineComparison] = []
    for b_name, b_mae_vals in baselines_mae.items():
        b_q_vals = baselines_qlike.get(b_name, b_mae_vals)
        mask = np.array([v is not None for v in b_mae_vals], dtype=bool)
        matched_n = int(np.sum(mask))
        if matched_n == 0:
            continue
        b_mae_arr = np.asarray(
            [float(v) for v, keep in zip(b_mae_vals, mask) if keep], dtype=float
        )
        b_q_arr = np.asarray(
            [float(v) for v, keep in zip(b_q_vals, mask) if keep], dtype=float
        )
        yt = y_true[mask]
        ym = y_model[mask]
        rv = realized_var[mask]

        mae_diffs = np.abs(yt - ym) - np.abs(yt - b_mae_arr)
        mae_diff, mae_ord_ci = ordinary_bootstrap_ci(mae_diffs, n_resamples=n_resamples)
        _, mae_blk_ci = stationary_block_bootstrap_ci(mae_diffs, n_resamples=n_resamples)
        _, _, mae_dm_ci = diebold_mariano_hac_ci(mae_diffs)

        q_diffs = _qlike_array(rv, var_scale * (ym * ym)) - _qlike_array(
            rv, var_scale * (b_q_arr * b_q_arr)
        )
        q_diff, q_ord_ci = ordinary_bootstrap_ci(q_diffs, n_resamples=n_resamples)
        _, q_blk_ci = stationary_block_bootstrap_ci(q_diffs, n_resamples=n_resamples)
        q_dm_stat, q_dm_p, q_dm_ci = diebold_mariano_hac_ci(q_diffs)

        is_primary_comp = (target == "hl_range") and (b_name == "trailing_atr")
        robust_beat = (q_blk_ci[1] < 0.0) and (q_dm_ci[1] < 0.0)

        comps.append(
            BaselineComparison(
                baseline_name=b_name,
                matched_n=matched_n,
                model_mae=round(float(np.mean(np.abs(yt - ym))), 6),
                baseline_mae=round(float(np.mean(np.abs(yt - b_mae_arr))), 6),
                mae_diff=mae_diff,
                mae_ordinary_ci_95=mae_ord_ci,
                mae_block_ci_95=mae_blk_ci,
                mae_dm_hac_ci_95=mae_dm_ci,
                mae_role="exploratory",
                model_qlike=round(
                    float(np.mean(_qlike_array(rv, var_scale * (ym * ym)))), 6
                ),
                baseline_qlike=round(
                    float(np.mean(_qlike_array(rv, var_scale * (b_q_arr * b_q_arr)))), 6
                ),
                qlike_diff=q_diff,
                qlike_ordinary_ci_95=q_ord_ci,
                qlike_block_ci_95=q_blk_ci,
                qlike_dm_hac_ci_95=q_dm_ci,
                qlike_dm_stat=q_dm_stat,
                qlike_dm_p_value=q_dm_p,
                qlike_role="PRIMARY" if is_primary_comp else "exploratory",
                beats_primary_or_qlike_robust=robust_beat,
            )
        )

    beats_all = bool(comps) and all(
        c.beats_primary_or_qlike_robust and c.mae_block_ci_95[1] < 0.0 for c in comps
    )
    verdict = "beats baselines" if beats_all else "does not beat baselines"
    return VolatilityTargetReport(
        target=target,
        sample_size=len(y_true),
        fold_count=fold_count,
        model_metrics=m_metrics,
        comparisons=tuple(comps),
        beats_all_baselines=beats_all,
        verdict=verdict,
    )


def run_volatility_walk_forward(
    *,
    exchange: str,
    tradingsymbol: str,
    bars: Sequence[Bar],
    india_vix_by_date: Mapping[date, float] | None = None,
    calendar: EventsCalendar | None = None,
    min_train_bars: int = 60,
    min_eval_bars: int = 20,
    purge_bars: int = 1,
    embargo_bars: int = 1,
    n_resamples: int = 2000,
    alpha: float = 25.0,
) -> VolatilityWalkForwardReport:
    """Expanding-window walk-forward for Stage 2b volatility & expected-range models."""
    samples = _build_vol_samples(
        exchange=exchange,
        tradingsymbol=tradingsymbol,
        bars=bars,
        india_vix_by_date=india_vix_by_date,
        calendar=calendar,
    )
    total_gap = max(1, purge_bars) + max(1, embargo_bars)
    primary_name = "hl_range QLIKE vs calibrated trailing_atr"
    multi_note = (
        "Pre-registered 1 primary hypothesis per instrument (hl_range QLIKE vs calibrated "
        "trailing_atr using stationary block bootstrap + DM HAC). All other 11 comparisons per "
        "instrument (abs_ret MAE/QLIKE, hl_range MAE, and VIX/EWMA) are exploratory and "
        "unadjusted for multiple comparisons."
    )
    if len(samples) < min_train_bars + total_gap + min_eval_bars:
        return VolatilityWalkForwardReport(
            exchange=exchange.upper(),
            tradingsymbol=tradingsymbol.upper(),
            status="DISABLED_INSUFFICIENT_HISTORY",
            reason=(
                f"Insufficient history for Stage 2b: {len(samples)} bars < "
                f"required {min_train_bars + total_gap + min_eval_bars}"
            ),
            primary_comparison_name=primary_name,
            beats_primary=False,
            primary_verdict="does not beat calibrated ATR",
            recommended_expected_range_source=DEFAULT_EXPECTED_RANGE_SOURCE,
            multiple_comparisons_note=multi_note,
            calibration_scales={},
            abs_ret_report=None,
            hl_range_report=None,
        )

    eval_pool = len(samples) - (min_train_bars + total_gap)
    n_folds = max(3, min(8, eval_pool // 15))
    fold_size = max(5, eval_pool // n_folds)

    y_abs_true: list[float] = []
    y_abs_pred: list[float] = []
    y_hl_true: list[float] = []
    y_hl_pred: list[float] = []

    vix_abs_base: list[float | None] = []
    atr_abs_base: list[float | None] = []
    ewma_abs_base: list[float | None] = []

    vix_hl_mae_base: list[float | None] = []
    vix_hl_q_base: list[float | None] = []
    atr_hl_mae_base: list[float | None] = []
    atr_hl_q_base: list[float | None] = []
    ewma_hl_mae_base: list[float | None] = []
    ewma_hl_q_base: list[float | None] = []

    atr_hl_mean_hist: list[float] = []
    atr_hl_qlike_hist: list[float] = []
    ewma_hl_mean_hist: list[float] = []
    ewma_hl_qlike_hist: list[float] = []
    vix_hl_mean_hist: list[float] = []
    vix_hl_qlike_hist: list[float] = []

    eval_cursor = min_train_bars + total_gap
    fold_count = 0
    while eval_cursor < len(samples):
        eval_end = min(len(samples), eval_cursor + fold_size)
        if eval_end - eval_cursor < 3 and fold_count > 0:
            break
        eval_slice = samples[eval_cursor:eval_end]
        eval_start_idx = eval_slice[0].idx

        train_slice = [
            s for s in samples[:eval_cursor] if (s.idx + total_gap) <= eval_start_idx
        ]
        if len(train_slice) < min_train_bars:
            eval_cursor = eval_end
            continue

        x_train = np.asarray([s.features for s in train_slice], dtype=float)
        x_eval = np.asarray([s.features for s in eval_slice], dtype=float)

        m_abs = LogVolatilityRidgeModel(alpha=alpha)
        m_abs.fit(x_train, np.asarray([s.y_abs for s in train_slice], dtype=float))
        p_abs = m_abs.predict(x_eval)

        m_hl = LogVolatilityRidgeModel(alpha=alpha)
        m_hl.fit(x_train, np.asarray([s.y_hl for s in train_slice], dtype=float))
        p_hl = m_hl.predict(x_eval)

        # Training-window ONLY scale calibrations (zero look-ahead)
        atr_abs_scale = _calibrate_positive_ratio(
            [s.y_abs for s in train_slice],
            [s.atr_hl for s in train_slice],
            fallback=SQRT_2_OVER_PI / SQRT_4_LN_2,
        )
        atr_hl_mean_s = _calibrate_positive_ratio(
            [s.y_hl for s in train_slice],
            [s.atr_hl for s in train_slice],
            fallback=1.0,
        )
        atr_hl_q_s = _calibrate_qlike_scale(
            [s.y_hl for s in train_slice],
            [s.atr_hl for s in train_slice],
            fallback=1.0,
        )
        ewma_hl_mean_s = _calibrate_positive_ratio(
            [s.y_hl for s in train_slice],
            [s.ewma_hl for s in train_slice],
            fallback=1.0,
        )
        ewma_hl_q_s = _calibrate_qlike_scale(
            [s.y_hl for s in train_slice],
            [s.ewma_hl for s in train_slice],
            fallback=1.0,
        )
        vix_train = [s for s in train_slice if s.vix_sigma is not None]
        vix_abs_scale = _calibrate_positive_ratio(
            [s.y_abs for s in vix_train],
            [float(s.vix_sigma) for s in vix_train],
            fallback=SQRT_2_OVER_PI,
        )
        vix_hl_mean_s = _calibrate_positive_ratio(
            [s.y_hl for s in vix_train],
            [float(s.vix_sigma) for s in vix_train],
            fallback=SQRT_4_LN_2,
        )
        vix_hl_q_s = _calibrate_qlike_scale(
            [s.y_hl for s in vix_train],
            [float(s.vix_sigma) for s in vix_train],
            fallback=SQRT_4_LN_2,
        )

        atr_hl_mean_hist.append(atr_hl_mean_s)
        atr_hl_qlike_hist.append(atr_hl_q_s)
        ewma_hl_mean_hist.append(ewma_hl_mean_s)
        ewma_hl_qlike_hist.append(ewma_hl_q_s)
        vix_hl_mean_hist.append(vix_hl_mean_s)
        vix_hl_qlike_hist.append(vix_hl_q_s)

        for k, s in enumerate(eval_slice):
            y_abs_true.append(s.y_abs)
            y_abs_pred.append(float(p_abs[k]))
            vix_abs_base.append(
                max(EPS_PCT, s.vix_sigma * vix_abs_scale) if s.vix_sigma is not None else None
            )
            atr_abs_base.append(max(EPS_PCT, s.atr_hl * atr_abs_scale))
            ewma_abs_base.append(s.ewma_abs)

            y_hl_true.append(s.y_hl)
            y_hl_pred.append(float(p_hl[k]))
            vix_hl_mae_base.append(
                max(EPS_PCT, s.vix_sigma * vix_hl_mean_s) if s.vix_sigma is not None else None
            )
            vix_hl_q_base.append(
                max(EPS_PCT, s.vix_sigma * vix_hl_q_s) if s.vix_sigma is not None else None
            )
            atr_hl_mae_base.append(max(EPS_PCT, s.atr_hl * atr_hl_mean_s))
            atr_hl_q_base.append(max(EPS_PCT, s.atr_hl * atr_hl_q_s))
            ewma_hl_mae_base.append(max(EPS_PCT, s.ewma_hl * ewma_hl_mean_s))
            ewma_hl_q_base.append(max(EPS_PCT, s.ewma_hl * ewma_hl_q_s))

        fold_count += 1
        eval_cursor = eval_end

    abs_report = _evaluate_vol_target(
        target="abs_ret",
        y_true=np.asarray(y_abs_true, dtype=float),
        y_model=np.asarray(y_abs_pred, dtype=float),
        baselines_mae={
            "india_vix_implied": vix_abs_base,
            "trailing_atr": atr_abs_base,
            "ewma": ewma_abs_base,
        },
        baselines_qlike={
            "india_vix_implied": vix_abs_base,
            "trailing_atr": atr_abs_base,
            "ewma": ewma_abs_base,
        },
        fold_count=fold_count,
        n_resamples=n_resamples,
    )
    hl_report = _evaluate_vol_target(
        target="hl_range",
        y_true=np.asarray(y_hl_true, dtype=float),
        y_model=np.asarray(y_hl_pred, dtype=float),
        baselines_mae={
            "india_vix_implied": vix_hl_mae_base,
            "trailing_atr": atr_hl_mae_base,
            "ewma": ewma_hl_mae_base,
        },
        baselines_qlike={
            "india_vix_implied": vix_hl_q_base,
            "trailing_atr": atr_hl_q_base,
            "ewma": ewma_hl_q_base,
        },
        fold_count=fold_count,
        n_resamples=n_resamples,
    )

    primary_comp = next(
        (c for c in hl_report.comparisons if c.baseline_name == "trailing_atr"),
        None,
    )
    beats_primary = bool(primary_comp and primary_comp.beats_primary_or_qlike_robust)
    primary_verdict = (
        "beats calibrated ATR" if beats_primary else "does not beat calibrated ATR"
    )
    rec_source = "har_log_ridge" if beats_primary else DEFAULT_EXPECTED_RANGE_SOURCE
    scales_summary = {
        "atr_hl_mean_scale_last": round(atr_hl_mean_hist[-1], 4),
        "atr_hl_qlike_scale_last": round(atr_hl_qlike_hist[-1], 4),
        "atr_hl_qlike_scale_fold_mean": round(sum(atr_hl_qlike_hist) / len(atr_hl_qlike_hist), 4),
        "ewma_hl_mean_scale_last": round(ewma_hl_mean_hist[-1], 4),
        "ewma_hl_qlike_scale_last": round(ewma_hl_qlike_hist[-1], 4),
        "ewma_hl_qlike_scale_fold_mean": round(
            sum(ewma_hl_qlike_hist) / len(ewma_hl_qlike_hist), 4
        ),
        "vix_hl_mean_scale_last": round(vix_hl_mean_hist[-1], 4),
        "vix_hl_qlike_scale_last": round(vix_hl_qlike_hist[-1], 4),
    }

    return VolatilityWalkForwardReport(
        exchange=exchange.upper(),
        tradingsymbol=tradingsymbol.upper(),
        status="OK",
        reason=None,
        primary_comparison_name=primary_name,
        beats_primary=beats_primary,
        primary_verdict=primary_verdict,
        recommended_expected_range_source=rec_source,
        multiple_comparisons_note=multi_note,
        calibration_scales=scales_summary,
        abs_ret_report=abs_report,
        hl_range_report=hl_report,
    )


@dataclass(frozen=True)
class VolatilityPrediction:
    status: str  # OK | INSUFFICIENT_HISTORY
    reason: str | None
    expected_range_source: str  # raw_trailing_atr | calibrated_trailing_atr | har_log_ridge
    active_abs_ret_pct: float | None
    active_hl_range_pct: float | None
    shadow_model_abs_ret_pct: float | None
    shadow_model_hl_range_pct: float | None
    atr_abs_scale: float | None
    atr_hl_scale: float | None
    baselines: dict[str, dict[str, float | None]]
    india_vix_reference: dict[str, Any] = field(default_factory=dict)
    har_shadow_only: bool = True
    verdict_note: str = "raw_atr14_active_har_shadow_only"


def _unavailable_vix_reference(
    freshness: str,
    *,
    reason_override: str | None = None,
) -> dict[str, Any]:
    if reason_override is not None:
        reason = reason_override
    elif freshness in {"SIMULATED", "STALE", "DELAYED"}:
        reason = f"India VIX feed is {freshness} (live provider feed required)"
    else:
        reason = "Provider has no LIVE India VIX quote"
    return {
        "status": "UNAVAILABLE",
        "reason": reason,
        "provider_freshness": freshness,
        "vix_spot": None,
        "daily_sigma_pct": None,
        "implied_abs_ret_pct": None,
        "implied_hl_range_pct": None,
        "implied_hl_range_qlike_pct": None,
        "abs_scale": None,
        "hl_mean_scale": None,
        "hl_qlike_scale": None,
        "calibration_basis": None,
        "vix_history_n": 0,
    }


def predict_next_day_volatility(
    *,
    exchange: str,
    tradingsymbol: str,
    bars: Sequence[Bar],
    india_vix_value: float | None = None,
    india_vix_freshness: str = "UNAVAILABLE",
    india_vix_by_date: Mapping[date, float] | None = None,
    calendar: EventsCalendar | None = None,
    min_train_bars: int = 60,
    alpha: float = 25.0,
    expected_range_source: str = DEFAULT_EXPECTED_RANGE_SOURCE,
    apply_atr_calibration: bool = False,
    har_shadow_only: bool = True,
) -> VolatilityPrediction:
    """Compute raw ATR(14) active range + shadow HAR/calibrated volatility references."""
    vix_live = (
        india_vix_freshness == "LIVE"
        and india_vix_value is not None
        and float(india_vix_value) > 0
    )
    ordered = sorted(valid_bars(bars), key=lambda b: b.open_time)
    if len(ordered) < min_train_bars + 26:
        return VolatilityPrediction(
            status="INSUFFICIENT_HISTORY",
            reason=f"Need >= {min_train_bars + 26} daily bars, got {len(ordered)}",
            expected_range_source=expected_range_source,
            active_abs_ret_pct=None,
            active_hl_range_pct=None,
            shadow_model_abs_ret_pct=None,
            shadow_model_hl_range_pct=None,
            atr_abs_scale=None,
            atr_hl_scale=None,
            baselines={},
            india_vix_reference=_unavailable_vix_reference(
                india_vix_freshness,
                reason_override="Insufficient daily bar history to calibrate daily move"
                if vix_live
                else None,
            ),
            har_shadow_only=har_shadow_only,
        )

    vix_map = dict(india_vix_by_date or {}) if vix_live else {}
    if vix_live and india_vix_value is not None:
        vix_map[ordered[-1].open_time.astimezone(IST).date()] = float(india_vix_value)

    samples = _build_vol_samples(
        exchange=exchange,
        tradingsymbol=tradingsymbol,
        bars=ordered,
        india_vix_by_date=vix_map,
        calendar=calendar,
    )
    if len(samples) < min_train_bars:
        return VolatilityPrediction(
            status="INSUFFICIENT_HISTORY",
            reason=f"Need >= {min_train_bars} volatility samples, got {len(samples)}",
            expected_range_source=expected_range_source,
            active_abs_ret_pct=None,
            active_hl_range_pct=None,
            shadow_model_abs_ret_pct=None,
            shadow_model_hl_range_pct=None,
            atr_abs_scale=None,
            atr_hl_scale=None,
            baselines={},
            india_vix_reference=_unavailable_vix_reference(
                india_vix_freshness,
                reason_override="Insufficient daily volatility samples to calibrate daily move"
                if vix_live
                else None,
            ),
            har_shadow_only=har_shadow_only,
        )

    x_train = np.asarray([s.features for s in samples], dtype=float)
    m_abs = LogVolatilityRidgeModel(alpha=alpha)
    m_abs.fit(x_train, np.asarray([s.y_abs for s in samples], dtype=float))
    m_hl = LogVolatilityRidgeModel(alpha=alpha)
    m_hl.fit(x_train, np.asarray([s.y_hl for s in samples], dtype=float))

    closes = [float(b.close or 0) for b in ordered]
    opens = [float(b.open or 0) for b in ordered]
    highs = [float(b.high or 0) for b in ordered]
    lows = [float(b.low or 0) for b in ordered]
    ret_pcts = [0.0] + [
        ((closes[i] - closes[i - 1]) / closes[i - 1] * 100.0) if closes[i - 1] > 0 else 0.0
        for i in range(1, len(ordered))
    ]
    abs_rets = [abs(r) for r in ret_pcts]
    hl_pcts = [
        max(0.0, highs[i] - lows[i]) / closes[i - 1] * 100.0
        if i > 0 and closes[i - 1] > 0
        else 0.0
        for i in range(len(ordered))
    ]
    atr_val = atr(ordered, 14)[-1]
    ewma_val = _causal_ewma_series(ret_pcts, lam=0.94)[-1]
    c_last = closes[-1]
    if atr_val is None or ewma_val is None or c_last <= 0:
        return VolatilityPrediction(
            status="INSUFFICIENT_HISTORY",
            reason="ATR or EWMA unavailable at latest bar",
            expected_range_source=expected_range_source,
            active_abs_ret_pct=None,
            active_hl_range_pct=None,
            shadow_model_abs_ret_pct=None,
            shadow_model_hl_range_pct=None,
            atr_abs_scale=None,
            atr_hl_scale=None,
            baselines={},
            india_vix_reference=_unavailable_vix_reference(
                india_vix_freshness,
                reason_override="ATR or EWMA unavailable at latest bar" if vix_live else None,
            ),
            har_shadow_only=har_shadow_only,
        )

    atr_pct = float(atr_val) / c_last * 100.0
    gap_last = (
        abs(opens[-1] - closes[-2]) / closes[-2] * 100.0
        if len(ordered) >= 2 and closes[-2] > 0
        else 0.0
    )
    day_last = ordered[-1].open_time.astimezone(IST).date()
    vix_now = vix_map.get(day_last)
    evt_flag = 0.0
    if calendar is not None:
        dec_dt = datetime.combine(day_last, time(15, 35), tzinfo=IST)
        evt = evaluate_events(
            dec_dt,
            dec_dt,
            instrument=tradingsymbol,
            calendar=calendar,
            buffer_minutes=60,
        )
        if evt.event_in_horizon_window:
            evt_flag = 1.0

    x_now = np.asarray(
        [
            [
                math.log(max(EPS_PCT, abs_rets[-1])),
                math.log(max(EPS_PCT, float(np.mean(abs_rets[-5:])))),
                math.log(max(EPS_PCT, float(np.mean(abs_rets[-21:])))),
                math.log(max(EPS_PCT, hl_pcts[-1])),
                math.log(max(EPS_PCT, float(np.mean(hl_pcts[-5:])))),
                math.log(max(EPS_PCT, float(np.mean(hl_pcts[-21:])))),
                math.log(max(EPS_PCT, ewma_val)),
                math.log(max(EPS_PCT, atr_pct)),
                gap_last,
                math.log(max(1.0, vix_now)) if vix_now is not None else math.nan,
                evt_flag,
            ]
        ],
        dtype=float,
    )

    har_abs = round(float(m_abs.predict(x_now)[0]), 4)
    har_hl = round(float(m_hl.predict(x_now)[0]), 4)

    atr_abs_scale = _calibrate_positive_ratio(
        [s.y_abs for s in samples],
        [s.atr_hl for s in samples],
        fallback=SQRT_2_OVER_PI / SQRT_4_LN_2,
    )
    atr_hl_scale = _calibrate_positive_ratio(
        [s.y_hl for s in samples],
        [s.atr_hl for s in samples],
        fallback=1.0,
    )
    atr_hl_raw = max(EPS_PCT, atr_pct)
    raw_atr_hl = round(atr_hl_raw, 4)
    atr_abs = round(max(EPS_PCT, atr_hl_raw * atr_abs_scale), 4)
    atr_hl = round(max(EPS_PCT, atr_hl_raw * atr_hl_scale), 4)

    if vix_live and vix_now is not None and vix_now > 0:
        vix_train = [s for s in samples if s.vix_sigma is not None]
        vix_abs_scale = _calibrate_positive_ratio(
            [s.y_abs for s in vix_train],
            [float(s.vix_sigma) for s in vix_train],
            fallback=SQRT_2_OVER_PI,
        )
        vix_hl_scale = _calibrate_positive_ratio(
            [s.y_hl for s in vix_train],
            [float(s.vix_sigma) for s in vix_train],
            fallback=SQRT_4_LN_2,
        )
        vix_hl_qlike_scale = _calibrate_qlike_scale(
            [s.y_hl for s in vix_train],
            [float(s.vix_sigma) for s in vix_train],
            fallback=SQRT_4_LN_2,
        )
        vix_sigma_now = float(vix_now) / SQRT_252
        vix_abs = round(max(EPS_PCT, vix_sigma_now * vix_abs_scale), 4)
        vix_hl = round(max(EPS_PCT, vix_sigma_now * vix_hl_scale), 4)
        vix_hl_qlike = round(max(EPS_PCT, vix_sigma_now * vix_hl_qlike_scale), 4)
        cal_basis = (
            "historical_vix_bars" if len(vix_train) >= 5 else "gaussian_scaling_no_vix_history"
        )
        vix_ref: dict[str, Any] = {
            "status": "LIVE",
            "reason": None,
            "provider_freshness": "LIVE",
            "vix_spot": round(float(vix_now), 4),
            "daily_sigma_pct": round(vix_sigma_now, 4),
            "implied_abs_ret_pct": vix_abs,
            "implied_hl_range_pct": vix_hl,
            "implied_hl_range_qlike_pct": vix_hl_qlike,
            "abs_scale": round(vix_abs_scale, 4),
            "hl_mean_scale": round(vix_hl_scale, 4),
            "hl_qlike_scale": round(vix_hl_qlike_scale, 4),
            "calibration_basis": cal_basis,
            "vix_history_n": len(vix_train),
        }
    else:
        vix_abs = None
        vix_hl = None
        vix_ref = _unavailable_vix_reference(india_vix_freshness)

    use_har = expected_range_source == "har_log_ridge" and not har_shadow_only
    use_cal_atr = (not use_har) and (
        apply_atr_calibration or expected_range_source == "calibrated_trailing_atr"
    )
    if use_har:
        resolved_source = "har_log_ridge"
        active_abs: float | None = har_abs
        active_hl = har_hl
        rep_abs_scale: float | None = None
        rep_hl_scale: float | None = None
    elif use_cal_atr:
        resolved_source = "calibrated_trailing_atr"
        active_abs = atr_abs
        active_hl = atr_hl
        rep_abs_scale = round(atr_abs_scale, 4)
        rep_hl_scale = round(atr_hl_scale, 4)
    else:
        resolved_source = "raw_trailing_atr"
        active_abs = None
        active_hl = raw_atr_hl
        rep_abs_scale = None
        rep_hl_scale = 1.0

    return VolatilityPrediction(
        status="OK",
        reason=None,
        expected_range_source=resolved_source,
        active_abs_ret_pct=active_abs,
        active_hl_range_pct=active_hl,
        shadow_model_abs_ret_pct=har_abs,
        shadow_model_hl_range_pct=har_hl,
        atr_abs_scale=rep_abs_scale,
        atr_hl_scale=rep_hl_scale,
        baselines={
            "raw_trailing_atr": {"abs_ret_pct": None, "hl_range_pct": raw_atr_hl},
            "india_vix_implied": {"abs_ret_pct": vix_abs, "hl_range_pct": vix_hl},
            "calibrated_trailing_atr": {"abs_ret_pct": atr_abs, "hl_range_pct": atr_hl},
            "ewma": {
                "abs_ret_pct": round(SQRT_2_OVER_PI * ewma_val, 4),
                "hl_range_pct": round(SQRT_4_LN_2 * ewma_val, 4),
            },
        },
        india_vix_reference=vix_ref,
        har_shadow_only=har_shadow_only,
    )
