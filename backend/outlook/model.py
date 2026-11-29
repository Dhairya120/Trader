"""Interpretable L2 multinomial logistic baseline via scikit-learn with calibration."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler

from outlook.features import FeatureSnapshot

CLASSES: tuple[str, str, str] = ("DOWN", "FLAT", "UP")
CLASS_TO_IDX: dict[str, int] = {label: idx for idx, label in enumerate(CLASSES)}


@dataclass(frozen=True)
class MoveRange:
    regime: str
    sample_size: int
    low_pct: float
    median_pct: float
    high_pct: float
    atr_pct: float | None
    low_price: float | None = None
    high_price: float | None = None


@dataclass(frozen=True)
class OutlookPrediction:
    probs: dict[str, float]
    prob_intervals: dict[str, tuple[float, float]]
    bias_label: str
    expected_range: MoveRange
    model_version: str
    active_features: tuple[str, ...]
    active_missing_ratio: float
    top_drivers: tuple[dict, ...]


def classify_return(ret_pct: float, atr_pct: float, flat_atr_multiple: float = 0.2) -> str:
    threshold = max(1e-6, flat_atr_multiple * max(0.0, atr_pct))
    if ret_pct >= threshold:
        return "UP"
    if ret_pct <= -threshold:
        return "DOWN"
    return "FLAT"


def _softmax_rows(logits: np.ndarray) -> np.ndarray:
    shifted = logits - np.max(logits, axis=1, keepdims=True)
    shifted = np.clip(shifted, -40.0, 40.0)
    exps = np.exp(shifted)
    return exps / np.sum(exps, axis=1, keepdims=True)


def wilson_interval(prob: float, n_eff: float, z: float = 1.96) -> tuple[float, float]:
    n = max(1.0, n_eff)
    p = max(0.0, min(1.0, prob))
    z2 = z * z
    denom = 1.0 + z2 / n
    center = (p + z2 / (2.0 * n)) / denom
    margin = (z * math.sqrt((p * (1.0 - p) + z2 / (4.0 * n)) / n)) / denom
    return round(max(0.0, center - margin), 4), round(min(1.0, center + margin), 4)


def compute_expected_move_range(
    *,
    train_returns: Sequence[float],
    train_regimes: Sequence[float | None],
    current_regime_num: float | None,
    atr_pct: float | None,
    last_close: float | None,
) -> MoveRange:
    """Deterministic expected move range from regime-conditional historical quantiles + ATR."""
    regime_label = (
        "bullish"
        if current_regime_num == 1.0
        else ("bearish" if current_regime_num == -1.0 else "sideways")
    )
    matched = [
        float(r)
        for r, reg in zip(train_returns, train_regimes)
        if reg is not None and reg == current_regime_num
    ]
    pool = matched if len(matched) >= 15 else [float(r) for r in train_returns]
    if len(pool) >= 5:
        arr = np.asarray(pool, dtype=float)
        lo = round(float(np.quantile(arr, 0.20)), 4)
        med = round(float(np.quantile(arr, 0.50)), 4)
        hi = round(float(np.quantile(arr, 0.80)), 4)
    else:
        band = atr_pct if atr_pct is not None else 1.0
        lo, med, hi = round(-band, 4), 0.0, round(band, 4)

    lo_price = round(last_close * (1.0 + lo / 100.0), 2) if last_close else None
    hi_price = round(last_close * (1.0 + hi / 100.0), 2) if last_close else None
    return MoveRange(
        regime=regime_label,
        sample_size=len(pool),
        low_pct=lo,
        median_pct=med,
        high_pct=hi,
        atr_pct=round(atr_pct, 4) if atr_pct is not None else None,
        low_price=lo_price,
        high_price=hi_price,
    )


class MultinomialLogisticModel:
    """L2-regularized multinomial logistic regression via scikit-learn + calibration."""

    def __init__(
        self,
        *,
        l2_reg: float = 1.0,
        max_iter: int = 500,
        tol: float = 1e-4,
        model_version: str = "outlook-sklearn-logit-v2",
    ) -> None:
        self.l2_reg = l2_reg
        self.max_iter = max_iter
        self.tol = tol
        self.model_version = model_version
        self.active_cols: tuple[str, ...] = ()
        self.pipeline: Pipeline | None = None
        self.temperature: float = 1.0
        self.train_n: int = 0
        self.train_returns: list[float] = []
        self.train_regimes: list[float | None] = []
        self.class_priors: list[float] = [1.0 / 3.0, 1.0 / 3.0, 1.0 / 3.0]

    def _make_pipeline(self) -> Pipeline:
        c_val = 1.0 / max(1e-6, self.l2_reg)
        return Pipeline(
            [
                ("imputer", SimpleImputer(strategy="mean")),
                ("scaler", StandardScaler()),
                (
                    "clf",
                    LogisticRegression(
                        C=c_val,
                        solver="lbfgs",
                        max_iter=self.max_iter,
                        tol=self.tol,
                    ),
                ),
            ]
        )

    def _raw_matrix(self, snapshots: Sequence[FeatureSnapshot]) -> np.ndarray:
        if not self.active_cols:
            return np.zeros((len(snapshots), 1), dtype=float)
        data = [
            [
                float(snap.values[col]) if snap.values.get(col) is not None else math.nan
                for col in self.active_cols
            ]
            for snap in snapshots
        ]
        return np.asarray(data, dtype=float)

    def _full_log_probs(self, pipe: Pipeline, x_mat: np.ndarray) -> np.ndarray:
        n = x_mat.shape[0]
        clf: LogisticRegression = pipe.named_steps["clf"]
        probs = np.full((n, 3), 1e-6, dtype=float)
        seen_probs = clf.predict_proba(
            pipe.named_steps["scaler"].transform(pipe.named_steps["imputer"].transform(x_mat))
        )
        for j, cls_idx in enumerate(clf.classes_):
            probs[:, int(cls_idx)] = np.clip(seen_probs[:, j], 1e-9, 1.0)
        probs = probs / np.sum(probs, axis=1, keepdims=True)
        return np.log(probs)

    def _fit_temperature(self, log_probs: np.ndarray, y_idx: np.ndarray) -> float:
        def _nll(temp: float) -> float:
            p = _softmax_rows(log_probs / temp)
            chosen = np.clip(p[np.arange(len(y_idx)), y_idx], 1e-12, 1.0)
            return float(-np.mean(np.log(chosen)))

        best_t = 1.0
        best_nll = _nll(1.0)
        for grid_step in range(5, 31):
            t = grid_step * 0.1
            val = _nll(t)
            if val < best_nll:
                best_nll = val
                best_t = t
        lo = max(0.3, best_t - 0.15)
        hi = min(3.5, best_t + 0.15)
        for _ in range(12):
            m1 = lo + (hi - lo) / 3.0
            m2 = hi - (hi - lo) / 3.0
            if _nll(m1) <= _nll(m2):
                hi = m2
            else:
                lo = m1
        return round((lo + hi) * 0.5, 4)

    def fit(
        self,
        snapshots: Sequence[FeatureSnapshot],
        labels: Sequence[str],
        returns_pct: Sequence[float],
    ) -> None:
        n = len(snapshots)
        if n == 0 or n != len(labels) or n != len(returns_pct):
            raise ValueError("Training inputs must be non-empty and aligned")

        self.train_n = n
        self.train_returns = [float(r) for r in returns_pct]
        self.train_regimes = [snap.values.get("trend_num") for snap in snapshots]

        counts = [0, 0, 0]
        for lbl in labels:
            counts[CLASS_TO_IDX[lbl]] += 1
        self.class_priors = [max(1e-6, c / n) for c in counts]

        candidate_cols = list(snapshots[0].values.keys())
        cols: list[str] = []
        for col in candidate_cols:
            vals = [snap.values[col] for snap in snapshots if snap.values.get(col) is not None]
            if len(vals) < max(5, int(0.30 * n)):
                continue
            if float(np.std(vals)) <= 1e-9:
                continue
            cols.append(col)
        self.active_cols = tuple(cols)

        y_all = np.asarray([CLASS_TO_IDX[lbl] for lbl in labels], dtype=int)
        if not cols or len(np.unique(y_all)) < 2:
            self.pipeline = None
            self.temperature = 1.0
            return

        # Chronological 80/20 calibration split inside training fold (zero look-ahead)
        split_idx = max(12, int(n * 0.8)) if n >= 30 else n
        if split_idx < n - 5 and len(np.unique(y_all[:split_idx])) >= 2:
            core_pipe = self._make_pipeline()
            core_pipe.fit(self._raw_matrix(snapshots[:split_idx]), y_all[:split_idx])
            cal_logits = self._full_log_probs(core_pipe, self._raw_matrix(snapshots[split_idx:]))
            self.temperature = self._fit_temperature(cal_logits, y_all[split_idx:])
        else:
            self.temperature = 1.0

        full_pipe = self._make_pipeline()
        full_pipe.fit(self._raw_matrix(snapshots), y_all)
        self.pipeline = full_pipe

    def _transform_scaled(self, snapshot: FeatureSnapshot) -> np.ndarray:
        if self.pipeline is None:
            return np.zeros((1, 1), dtype=float)
        x = self._raw_matrix([snapshot])
        imp: SimpleImputer = self.pipeline.named_steps["imputer"]
        scaler: StandardScaler = self.pipeline.named_steps["scaler"]
        return np.clip(scaler.transform(imp.transform(x)), -6.0, 6.0)

    def predict_probs(self, snapshot: FeatureSnapshot) -> tuple[dict[str, float], list[float]]:
        if self.pipeline is None:
            probs_vec = self.class_priors
            norm = sum(probs_vec) or 1.0
            return (
                {label: round(probs_vec[idx] / norm, 6) for idx, label in enumerate(CLASSES)},
                [0.0],
            )
        x_raw = self._raw_matrix([snapshot])
        log_p = self._full_log_probs(self.pipeline, x_raw)
        calibrated = _softmax_rows(log_p / max(0.25, self.temperature))[0]
        scaled_row = self._transform_scaled(snapshot)[0].tolist()
        probs_dict = {
            label: round(float(calibrated[idx]), 6)
            for idx, label in enumerate(CLASSES)
        }
        return probs_dict, scaled_row

    def predict(self, snapshot: FeatureSnapshot) -> OutlookPrediction:
        probs, scaled_row = self.predict_probs(snapshot)
        missing_in_active = sum(
            1 for col in self.active_cols if snapshot.values.get(col) is None
        )
        active_missing_ratio = (
            missing_in_active / len(self.active_cols) if self.active_cols else 1.0
        )
        n_eff = max(10.0, self.train_n * (1.0 - 0.5 * active_missing_ratio))
        intervals = {lbl: wilson_interval(probs[lbl], n_eff) for lbl in CLASSES}

        bias_label = max(CLASSES, key=lambda lbl: (probs[lbl], 1 if lbl == "FLAT" else 0))
        top_idx = CLASS_TO_IDX[bias_label]
        drivers: list[dict] = []

        if self.pipeline is not None:
            clf: LogisticRegression = self.pipeline.named_steps["clf"]
            coef = clf.coef_
            classes = [int(c) for c in clf.classes_]
            if len(classes) == 2:
                # Binary sklearn coef_ is shape (1, D) for positive class classes[1]
                if top_idx == classes[1]:
                    row_coef = coef[0]
                elif top_idx == classes[0]:
                    row_coef = -coef[0]
                else:
                    row_coef = np.zeros(len(self.active_cols))
            elif top_idx in classes:
                row_coef = coef[classes.index(top_idx)]
            else:
                row_coef = np.zeros(len(self.active_cols))

            for idx, col in enumerate(self.active_cols):
                raw_val = snapshot.values.get(col)
                if raw_val is None:
                    continue
                contrib = (float(row_coef[idx]) / max(0.25, self.temperature)) * scaled_row[idx]
                drivers.append(
                    {
                        "feature": col,
                        "value": round(raw_val, 4),
                        "contribution": round(contrib, 4),
                    }
                )
            drivers.sort(key=lambda item: abs(item["contribution"]), reverse=True)

        expected = compute_expected_move_range(
            train_returns=self.train_returns,
            train_regimes=self.train_regimes,
            current_regime_num=snapshot.values.get("trend_num"),
            atr_pct=snapshot.atr_pct,
            last_close=snapshot.last_close,
        )
        return OutlookPrediction(
            probs=probs,
            prob_intervals=intervals,
            bias_label=bias_label,
            expected_range=expected,
            model_version=self.model_version,
            active_features=self.active_cols,
            active_missing_ratio=round(active_missing_ratio, 4),
            top_drivers=tuple(drivers[:5]),
        )
