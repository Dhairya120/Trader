"""Forward scorecard comparing shadow direction model vs logged sibling baselines."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from outlook.ledger import (
    ForecastRecord,
    OutcomeRecord,
    list_resolved_pairs,
    require_postgres_store,
)
from outlook.model import CLASS_TO_IDX, CLASSES
from outlook.validation import (
    BaselineMetrics,
    CalibrationBin,
    compute_reliability_table,
    multiclass_brier,
    multiclass_log_loss,
    paired_logloss_bootstrap_ci,
)


@dataclass(frozen=True)
class ConfidenceBucketStats:
    bucket: str
    count: int
    hit_rate: float | None


@dataclass(frozen=True)
class ScorecardSummary:
    edge_status: str  # NO_PROVEN_EDGE | PROVISIONAL | EDGE
    resolved_n: int
    min_edge_n: int
    simulated_excluded_count: int
    model_metrics: BaselineMetrics | None
    climatology_metrics: BaselineMetrics | None
    persistence_metrics: BaselineMetrics | None
    best_baseline_name: str | None
    logloss_diff_vs_best_baseline: float | None
    logloss_diff_ci_95: tuple[float, float] | None
    calibration_ece: float | None
    reliability_table: tuple[CalibrationBin, ...]
    hit_rate_by_confidence_bucket: tuple[ConfidenceBucketStats, ...]


def _prob_vec(fc: ForecastRecord) -> list[float] | None:
    if fc.prob_down is None or fc.prob_flat is None or fc.prob_up is None:
        return None
    vec = [float(fc.prob_down), float(fc.prob_flat), float(fc.prob_up)]
    s = sum(vec)
    if s <= 0:
        return None
    return [v / s for v in vec]


def _confidence_buckets(
    y_indices: Sequence[int], probs: Sequence[Sequence[float]]
) -> tuple[ConfidenceBucketStats, ...]:
    ranges = (
        ("0.33-0.45", 0.0, 0.45),
        ("0.45-0.60", 0.45, 0.60),
        ("0.60-1.00", 0.60, 1.01),
    )
    out: list[ConfidenceBucketStats] = []
    for label, lo, hi in ranges:
        hits = 0
        cnt = 0
        for y, row in zip(y_indices, probs):
            mx = max(row)
            pred_cls = row.index(mx)
            if lo <= mx < hi:
                cnt += 1
                if pred_cls == y:
                    hits += 1
        out.append(
            ConfidenceBucketStats(
                bucket=label,
                count=cnt,
                hit_rate=round(hits / cnt, 4) if cnt > 0 else None,
            )
        )
    return tuple(out)


def compute_scorecard_from_pairs(
    pairs: Sequence[tuple[ForecastRecord, OutcomeRecord]],
    *,
    min_edge_n: int = 100,
    bootstrap_resamples: int = 2000,
    simulated_excluded_count: int = 0,
    num_bins: int = 10,
    gate2_has_edge: bool = False,
) -> ScorecardSummary:
    """Compute matched forward scorecard grouping sibling model + baseline forecasts."""
    by_group: dict[str, dict[str, tuple[ForecastRecord, OutcomeRecord]]] = {}
    for fc, out in pairs:
        by_group.setdefault(fc.forecast_group_id, {})[fc.model_name] = (fc, out)

    y_indices: list[int] = []
    m_probs: list[list[float]] = []
    c_probs: list[list[float]] = []
    p_probs: list[list[float]] = []

    for group_rows in by_group.values():
        m_pair = group_rows.get("multinomial_logistic")
        c_pair = group_rows.get("climatology")
        p_pair = group_rows.get("smoothed_persistence")
        if m_pair is None or c_pair is None or p_pair is None:
            continue
        mv = _prob_vec(m_pair[0])
        cv = _prob_vec(c_pair[0])
        pv = _prob_vec(p_pair[0])
        if mv is None or cv is None or pv is None:
            continue
        y_idx = CLASS_TO_IDX[m_pair[1].realised_class]
        y_indices.append(y_idx)
        m_probs.append(mv)
        c_probs.append(cv)
        p_probs.append(pv)

    n = len(y_indices)
    if n == 0:
        return ScorecardSummary(
            edge_status="NO_PROVEN_EDGE",
            resolved_n=0,
            min_edge_n=min_edge_n,
            simulated_excluded_count=simulated_excluded_count,
            model_metrics=None,
            climatology_metrics=None,
            persistence_metrics=None,
            best_baseline_name=None,
            logloss_diff_vs_best_baseline=None,
            logloss_diff_ci_95=None,
            calibration_ece=None,
            reliability_table=(),
            hit_rate_by_confidence_bucket=(),
        )

    def _acc(probs: Sequence[Sequence[float]]) -> float:
        hits = sum(1 for y, row in zip(y_indices, probs) if row.index(max(row)) == y)
        return round(hits / len(y_indices), 4)

    m_metrics = BaselineMetrics(
        "multinomial_logistic",
        multiclass_log_loss(y_indices, m_probs),
        multiclass_brier(y_indices, m_probs),
        _acc(m_probs),
    )
    c_metrics = BaselineMetrics(
        "climatology",
        multiclass_log_loss(y_indices, c_probs),
        multiclass_brier(y_indices, c_probs),
        _acc(c_probs),
    )
    p_metrics = BaselineMetrics(
        "smoothed_persistence",
        multiclass_log_loss(y_indices, p_probs),
        multiclass_brier(y_indices, p_probs),
        _acc(p_probs),
    )

    if c_metrics.log_loss <= p_metrics.log_loss:
        best_base_name = "climatology"
        best_base_probs = c_probs
    else:
        best_base_name = "smoothed_persistence"
        best_base_probs = p_probs

    diff_mean, diff_ci = paired_logloss_bootstrap_ci(
        y_indices,
        m_probs,
        best_base_probs,
        n_resamples=bootstrap_resamples,
    )
    rel_table, ece = compute_reliability_table(y_indices, m_probs, num_bins=num_bins)
    buckets = _confidence_buckets(y_indices, m_probs)

    if n < min_edge_n:
        # Gate 2 verdict was NO_PROVEN_EDGE; keep NO_PROVEN_EDGE unless proven or marked provisional
        edge_status = "PROVISIONAL" if gate2_has_edge else "NO_PROVEN_EDGE"
    elif diff_ci[1] < 0.0:
        edge_status = "EDGE"
    else:
        edge_status = "NO_PROVEN_EDGE"

    return ScorecardSummary(
        edge_status=edge_status,
        resolved_n=n,
        min_edge_n=min_edge_n,
        simulated_excluded_count=simulated_excluded_count,
        model_metrics=m_metrics,
        climatology_metrics=c_metrics,
        persistence_metrics=p_metrics,
        best_baseline_name=best_base_name,
        logloss_diff_vs_best_baseline=diff_mean,
        logloss_diff_ci_95=diff_ci,
        calibration_ece=ece,
        reliability_table=rel_table,
        hit_rate_by_confidence_bucket=buckets,
    )


def load_scorecard(
    store,
    *,
    exchange: str | None = None,
    tradingsymbol: str | None = None,
    horizon: str | None = None,
    min_edge_n: int = 100,
    bootstrap_resamples: int = 2000,
    include_simulated: bool = False,
) -> ScorecardSummary:
    require_postgres_store(store)
    pairs, sim_excluded = list_resolved_pairs(
        store,
        exchange=exchange,
        tradingsymbol=tradingsymbol,
        horizon=horizon,
        forecast_type="direction",
        include_simulated=include_simulated,
    )
    return compute_scorecard_from_pairs(
        pairs,
        min_edge_n=min_edge_n,
        bootstrap_resamples=bootstrap_resamples,
        simulated_excluded_count=sim_excluded,
    )


def ensure_classes_ordered() -> tuple[str, str, str]:
    return CLASSES

