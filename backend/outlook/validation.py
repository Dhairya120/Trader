"""Expanding-window walk-forward validation with purge/embargo and reliability tables."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, time

from ingest.candles import Bar
from market.session import IST

from outlook.config import HorizonConfig, OutlookConfig
from outlook.events import EventsCalendar
from outlook.features import FeatureSnapshot, build_features
from outlook.model import CLASS_TO_IDX, CLASSES, MultinomialLogisticModel, classify_return


@dataclass(frozen=True)
class WalkForwardFoldSummary:
    fold_index: int
    train_size: int
    eval_size: int
    train_max_decision_time: str
    train_max_target_time: str
    eval_min_decision_time: str
    eval_max_target_time: str
    purge_bars: int
    embargo_bars: int
    temperature: float


@dataclass(frozen=True)
class CalibrationBin:
    bin_low: float
    bin_high: float
    count: int
    mean_pred_prob: float | None
    empirical_freq: float | None


@dataclass(frozen=True)
class BaselineMetrics:
    name: str
    log_loss: float
    brier_score: float
    accuracy: float


@dataclass(frozen=True)
class WalkForwardReport:
    exchange: str
    tradingsymbol: str
    horizon: str
    status: str  # OK | DISABLED_INSUFFICIENT_HISTORY | UNCALIBRATED
    reason: str | None
    sample_size: int
    fold_count: int
    model_metrics: BaselineMetrics | None
    climatology_metrics: BaselineMetrics | None
    persistence_metrics: BaselineMetrics | None
    beats_climatology: bool
    beats_persistence: bool
    calibration_ece: float | None
    reliability_table: tuple[CalibrationBin, ...]
    folds: tuple[WalkForwardFoldSummary, ...]


def multiclass_log_loss(y_indices: Sequence[int], probs: Sequence[Sequence[float]]) -> float:
    total = 0.0
    for y, row in zip(y_indices, probs):
        p = max(1e-6, min(1.0 - 1e-6, float(row[y])))
        total -= math.log(p)
    return round(total / len(y_indices), 6)


def multiclass_brier(y_indices: Sequence[int], probs: Sequence[Sequence[float]]) -> float:
    total = 0.0
    for y, row in zip(y_indices, probs):
        for k in range(3):
            target = 1.0 if k == y else 0.0
            diff = float(row[k]) - target
            total += diff * diff
    return round(total / len(y_indices), 6)


def compute_reliability_table(
    y_indices: Sequence[int],
    probs: Sequence[Sequence[float]],
    *,
    num_bins: int = 10,
) -> tuple[tuple[CalibrationBin, ...], float]:
    bin_preds: list[list[float]] = [[] for _ in range(num_bins)]
    bin_hits: list[list[float]] = [[] for _ in range(num_bins)]
    total_pairs = 0

    for y, row in zip(y_indices, probs):
        for k in range(3):
            p = max(0.0, min(1.0, float(row[k])))
            b_idx = min(num_bins - 1, int(p * num_bins))
            bin_preds[b_idx].append(p)
            bin_hits[b_idx].append(1.0 if y == k else 0.0)
            total_pairs += 1

    bins: list[CalibrationBin] = []
    ece = 0.0
    for b_idx in range(num_bins):
        lo = round(b_idx / num_bins, 2)
        hi = round((b_idx + 1) / num_bins, 2)
        preds = bin_preds[b_idx]
        hits = bin_hits[b_idx]
        cnt = len(preds)
        if cnt == 0:
            bins.append(CalibrationBin(lo, hi, 0, None, None))
            continue
        mp = sum(preds) / cnt
        ef = sum(hits) / cnt
        ece += (cnt / max(1, total_pairs)) * abs(mp - ef)
        bins.append(CalibrationBin(lo, hi, cnt, round(mp, 4), round(ef, 4)))

    return tuple(bins), round(ece, 6)


def _supervised_samples(
    *,
    exchange: str,
    tradingsymbol: str,
    horizon: str,
    horizon_cfg: HorizonConfig,
    bars: Sequence[Bar],
    nifty_bars: Sequence[Bar] | None,
    bank_bars: Sequence[Bar] | None,
    calendar: EventsCalendar | None,
    event_buffer_minutes: int,
    warmup: int = 25,
) -> list[tuple[int, datetime, FeatureSnapshot, str, float]]:
    ordered = sorted(
        (b for b in bars if not b.is_gap and b.close is not None),
        key=lambda b: b.open_time,
    )
    step_bars = horizon_cfg.horizon_bars
    if len(ordered) <= warmup + step_bars:
        return []

    rows: list[tuple[int, datetime, FeatureSnapshot, str, float]] = []
    for i in range(warmup, len(ordered) - step_bars):
        decision_bar = ordered[i]
        target_bar = ordered[i + step_bars]
        c0 = float(decision_bar.close or 0)
        c1 = float(target_bar.close or 0)
        if c0 <= 0 or c1 <= 0:
            continue
        if horizon == "pre_market":
            target_day = target_bar.open_time.astimezone(IST).date()
            decision_dt = datetime.combine(target_day, time(8, 45), tzinfo=IST)
            target_dt = datetime.combine(target_day, time(15, 30), tzinfo=IST)
        elif horizon == "next_session":
            decision_day = decision_bar.open_time.astimezone(IST).date()
            target_day = target_bar.open_time.astimezone(IST).date()
            decision_dt = datetime.combine(decision_day, time(15, 35), tzinfo=IST)
            target_dt = datetime.combine(target_day, time(15, 30), tzinfo=IST)
        else:
            decision_dt = decision_bar.open_time
            target_dt = target_bar.open_time

        snap = build_features(
            exchange=exchange,
            tradingsymbol=tradingsymbol,
            horizon=horizon,
            as_of=decision_dt,
            bars=ordered[: i + 1],
            nifty_bars=nifty_bars,
            bank_bars=bank_bars,
            calendar=calendar,
            event_buffer_minutes=event_buffer_minutes,
        )
        atr_pct = snap.atr_pct if snap.atr_pct is not None else 1.0
        ret_pct = (c1 - c0) / c0 * 100.0
        lbl = classify_return(ret_pct, atr_pct, horizon_cfg.flat_atr_multiple)
        rows.append((i, target_dt, snap, lbl, ret_pct))
    return rows


def run_walk_forward_validation(
    *,
    exchange: str,
    tradingsymbol: str,
    horizon: str,
    bars: Sequence[Bar],
    outlook_config: OutlookConfig,
    nifty_bars: Sequence[Bar] | None = None,
    bank_bars: Sequence[Bar] | None = None,
    calendar: EventsCalendar | None = None,
    warmup: int = 25,
) -> WalkForwardReport:
    """Run expanding-window walk-forward validation with strict purge and embargo."""
    h_cfg = outlook_config.horizons[horizon]
    m_cfg = outlook_config.model

    samples = _supervised_samples(
        exchange=exchange,
        tradingsymbol=tradingsymbol,
        horizon=horizon,
        horizon_cfg=h_cfg,
        bars=bars,
        nifty_bars=nifty_bars,
        bank_bars=bank_bars,
        calendar=calendar,
        event_buffer_minutes=outlook_config.gating.event_buffer_minutes,
        warmup=warmup,
    )

    purge_gap = max(h_cfg.horizon_bars, h_cfg.purge_bars)
    embargo_gap = max(h_cfg.horizon_bars, h_cfg.embargo_bars)
    total_gap = purge_gap + embargo_gap

    min_needed = h_cfg.min_train_bars + total_gap + h_cfg.min_eval_bars
    if len(samples) < min_needed:
        return WalkForwardReport(
            exchange=exchange.upper(),
            tradingsymbol=tradingsymbol.upper(),
            horizon=horizon,
            status="DISABLED_INSUFFICIENT_HISTORY",
            reason=(
                f"Insufficient history for {horizon}: {len(samples)} supervised bars < "
                f"required {min_needed}"
            ),
            sample_size=0,
            fold_count=0,
            model_metrics=None,
            climatology_metrics=None,
            persistence_metrics=None,
            beats_climatology=False,
            beats_persistence=False,
            calibration_ece=None,
            reliability_table=(),
            folds=(),
        )

    eval_pool = len(samples) - (h_cfg.min_train_bars + total_gap)
    n_folds = max(m_cfg.min_walkforward_folds, min(6, eval_pool // 15))
    fold_size = max(5, eval_pool // n_folds)

    y_all: list[int] = []
    model_probs_all: list[list[float]] = []
    clim_probs_all: list[list[float]] = []
    pers_probs_all: list[list[float]] = []
    fold_summaries: list[WalkForwardFoldSummary] = []

    eval_cursor = h_cfg.min_train_bars + total_gap
    fold_num = 0
    while eval_cursor < len(samples):
        eval_end = min(len(samples), eval_cursor + fold_size)
        if eval_end - eval_cursor < 3 and fold_num > 0:
            break
        eval_slice = samples[eval_cursor:eval_end]
        eval_min_decision = eval_slice[0][2].as_of

        # Enforce strict purge + embargo: every training row target completes before
        # eval_min_decision AND stays separated by total_gap bar indices.
        eval_start_bar_idx = eval_slice[0][0]
        train_slice = [
            row
            for row in samples[:eval_cursor]
            if (row[0] + total_gap) <= eval_start_bar_idx and row[1] < eval_min_decision
        ]
        if len(train_slice) < h_cfg.min_train_bars:
            eval_cursor = eval_end
            continue

        model = MultinomialLogisticModel(
            l2_reg=m_cfg.l2_reg,
            max_iter=m_cfg.max_iter,
            tol=m_cfg.tol,
        )
        model.fit(
            [row[2] for row in train_slice],
            [row[3] for row in train_slice],
            [row[4] for row in train_slice],
        )

        # Climatology probabilities from training fold strictly
        counts = [0, 0, 0]
        for row in train_slice:
            counts[CLASS_TO_IDX[row[3]]] += 1
        clim_probs = [max(1e-6, c / len(train_slice)) for c in counts]

        for idx_in_samples, row in enumerate(eval_slice, start=eval_cursor):
            bar_idx, _t_dt, snap, lbl, _ret = row
            probs_dict, _ = model.predict_probs(snap)
            model_probs_all.append([probs_dict[c] for c in CLASSES])
            clim_probs_all.append(clim_probs)

            # Persistence uses ONLY latest realized class resolved BEFORE decision_time
            prev_resolved = [
                prev
                for prev in samples[:idx_in_samples]
                if prev[1] <= snap.as_of and prev[0] < bar_idx
            ]
            if prev_resolved:
                last_lbl_idx = CLASS_TO_IDX[prev_resolved[-1][3]]
                # Smooth persistence distribution blended with training climatology
                p_vec = [
                    round(0.65 * (1.0 if k == last_lbl_idx else 0.0) + 0.35 * clim_probs[k], 6)
                    for k in range(3)
                ]
            else:
                p_vec = clim_probs
            pers_probs_all.append(p_vec)
            y_all.append(CLASS_TO_IDX[lbl])

        fold_num += 1
        fold_summaries.append(
            WalkForwardFoldSummary(
                fold_index=fold_num,
                train_size=len(train_slice),
                eval_size=len(eval_slice),
                train_max_decision_time=train_slice[-1][2].as_of.isoformat(),
                train_max_target_time=train_slice[-1][1].isoformat(),
                eval_min_decision_time=eval_min_decision.isoformat(),
                eval_max_target_time=eval_slice[-1][1].isoformat(),
                purge_bars=purge_gap,
                embargo_bars=embargo_gap,
                temperature=model.temperature,
            )
        )
        eval_cursor = eval_end

    if not y_all:
        return WalkForwardReport(
            exchange=exchange.upper(),
            tradingsymbol=tradingsymbol.upper(),
            horizon=horizon,
            status="DISABLED_INSUFFICIENT_HISTORY",
            reason="Purge/embargo reduced valid folds to zero.",
            sample_size=0,
            fold_count=0,
            model_metrics=None,
            climatology_metrics=None,
            persistence_metrics=None,
            beats_climatology=False,
            beats_persistence=False,
            calibration_ece=None,
            reliability_table=(),
            folds=(),
        )

    def _acc(probs: Sequence[Sequence[float]]) -> float:
        hits = sum(1 for y, row in zip(y_all, probs) if row.index(max(row)) == y)
        return round(hits / len(y_all), 4)

    m_metrics = BaselineMetrics(
        "multinomial_logistic",
        multiclass_log_loss(y_all, model_probs_all),
        multiclass_brier(y_all, model_probs_all),
        _acc(model_probs_all),
    )
    c_metrics = BaselineMetrics(
        "climatology",
        multiclass_log_loss(y_all, clim_probs_all),
        multiclass_brier(y_all, clim_probs_all),
        _acc(clim_probs_all),
    )
    p_metrics = BaselineMetrics(
        "persistence",
        multiclass_log_loss(y_all, pers_probs_all),
        multiclass_brier(y_all, pers_probs_all),
        _acc(pers_probs_all),
    )

    rel_table, ece = compute_reliability_table(
        y_all,
        model_probs_all,
        num_bins=m_cfg.calibration_bins,
    )
    calibrated = ece <= m_cfg.max_calibration_ece
    beats_pers = m_metrics.log_loss < p_metrics.log_loss

    status = "OK" if calibrated else "UNCALIBRATED"
    reason = (
        None
        if calibrated
        else f"Calibration ECE {ece:.4f} exceeds {m_cfg.max_calibration_ece}"
    )

    return WalkForwardReport(
        exchange=exchange.upper(),
        tradingsymbol=tradingsymbol.upper(),
        horizon=horizon,
        status=status,
        reason=reason,
        sample_size=len(y_all),
        fold_count=len(fold_summaries),
        model_metrics=m_metrics,
        climatology_metrics=c_metrics,
        persistence_metrics=p_metrics,
        beats_climatology=beats_climatology_val(m_metrics, c_metrics),
        beats_persistence=beats_pers,
        calibration_ece=ece,
        reliability_table=rel_table,
        folds=tuple(fold_summaries),
    )


def beats_climatology_val(model_m: BaselineMetrics, clim_m: BaselineMetrics) -> bool:
    return model_m.log_loss < clim_m.log_loss
