"""Interpretable pure-Python L2 multinomial logistic baseline with temperature calibration."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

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


def _softmax(logits: Sequence[float]) -> list[float]:
    m = max(logits)
    exps = [math.exp(max(-40.0, min(40.0, z - m))) for z in logits]
    denom = sum(exps) or 1.0
    return [e / denom for e in exps]


def _percentile(sorted_vals: Sequence[float], q: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return float(sorted_vals[0])
    pos = max(0.0, min(1.0, q)) * (len(sorted_vals) - 1)
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return float(sorted_vals[lo])
    frac = pos - lo
    return float(sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac)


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
        r
        for r, reg in zip(train_returns, train_regimes)
        if reg is not None and reg == current_regime_num
    ]
    pool = matched if len(matched) >= 15 else list(train_returns)
    if len(pool) >= 5:
        ordered = sorted(pool)
        lo = round(_percentile(ordered, 0.20), 4)
        med = round(_percentile(ordered, 0.50), 4)
        hi = round(_percentile(ordered, 0.80), 4)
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
    """L2-regularized 3-class logistic regression (DOWN/FLAT/UP) with temperature scaling."""

    def __init__(
        self,
        *,
        l2_reg: float = 1.0,
        max_iter: int = 300,
        tol: float = 1e-6,
        model_version: str = "outlook-logit-v1",
    ) -> None:
        self.l2_reg = l2_reg
        self.max_iter = max_iter
        self.tol = tol
        self.model_version = model_version
        self.active_cols: tuple[str, ...] = ()
        self.means: dict[str, float] = {}
        self.stds: dict[str, float] = {}
        self.weights: list[list[float]] = []  # [K][D + 1], col 0 = bias
        self.temperature: float = 1.0
        self.train_n: int = 0
        self.train_returns: list[float] = []
        self.train_regimes: list[float | None] = []
        self.class_priors: list[float] = [1.0 / 3.0, 1.0 / 3.0, 1.0 / 3.0]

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

        # Select columns available in at least 30% of training rows with non-zero variance
        candidate_cols = list(snapshots[0].values.keys())
        cols: list[str] = []
        means: dict[str, float] = {}
        stds: dict[str, float] = {}
        for col in candidate_cols:
            vals = [snap.values[col] for snap in snapshots if snap.values.get(col) is not None]
            if len(vals) < max(5, int(0.30 * n)):
                continue
            mu = sum(vals) / len(vals)
            var = sum((v - mu) ** 2 for v in vals) / len(vals)
            sd = math.sqrt(var)
            if sd <= 1e-9:
                continue
            cols.append(col)
            means[col] = mu
            stds[col] = sd

        self.active_cols = tuple(cols)
        self.means = means
        self.stds = stds

        # Chronological 80/20 split inside training window to fit temperature without look-ahead
        split_idx = max(12, int(n * 0.8)) if n >= 30 else n
        core_x = self._design_matrix(snapshots[:split_idx])
        core_y = [CLASS_TO_IDX[lbl] for lbl in labels[:split_idx]]
        w_core = self._optimize_weights(core_x, core_y)

        if split_idx < n - 5 and cols:
            cal_x = self._design_matrix(snapshots[split_idx:])
            cal_y = [CLASS_TO_IDX[lbl] for lbl in labels[split_idx:]]
            self.temperature = self._fit_temperature(w_core, cal_x, cal_y)
        else:
            self.temperature = 1.0

        # Refit final weights on 100% of training fold keeping OOF temperature
        full_x = self._design_matrix(snapshots)
        full_y = [CLASS_TO_IDX[lbl] for lbl in labels]
        self.weights = self._optimize_weights(full_x, full_y)

    def _design_matrix(self, snapshots: Sequence[FeatureSnapshot]) -> list[list[float]]:
        rows: list[list[float]] = []
        for snap in snapshots:
            row = [1.0]
            for col in self.active_cols:
                raw = snap.values.get(col)
                if raw is None:
                    row.append(0.0)
                else:
                    z = (raw - self.means[col]) / self.stds[col]
                    row.append(max(-6.0, min(6.0, z)))
            rows.append(row)
        return rows

    def _optimize_weights(self, x_mat: list[list[float]], y_idx: list[int]) -> list[list[float]]:
        n = len(x_mat)
        dim = len(x_mat[0]) if x_mat else 1
        k_num = 3
        w = [[0.0] * dim for _ in range(k_num)]
        if dim == 1:
            log_priors = [math.log(p) for p in self.class_priors]
            for k in range(k_num):
                w[k][0] = log_priors[k]
            return w

        def _obj_and_grad(weights: list[list[float]]) -> tuple[float, list[list[float]]]:
            loss = 0.0
            grad = [[0.0] * dim for _ in range(k_num)]
            for row, y in zip(x_mat, y_idx):
                logits = [sum(weights[k][j] * row[j] for j in range(dim)) for k in range(k_num)]
                probs = _softmax(logits)
                loss -= math.log(max(1e-12, probs[y]))
                for k in range(k_num):
                    diff = probs[k] - (1.0 if k == y else 0.0)
                    gk = grad[k]
                    for j in range(dim):
                        gk[j] += diff * row[j]
            inv_n = 1.0 / n
            l2_loss = 0.0
            for k in range(k_num):
                grad[k][0] *= inv_n
                for j in range(1, dim):
                    l2_loss += weights[k][j] * weights[k][j]
                    grad[k][j] = grad[k][j] * inv_n + (self.l2_reg * inv_n) * weights[k][j]
            total_loss = loss * inv_n + 0.5 * self.l2_reg * inv_n * l2_loss
            return total_loss, grad

        # Momentum GD with Armijo backtracking guarantees monotone decrease on convex objective
        cur_loss, grad = _obj_and_grad(w)
        step = 1.0
        for _ in range(self.max_iter):
            grad_norm_sq = sum(g * g for row in grad for g in row)
            if grad_norm_sq <= self.tol * self.tol:
                break
            accepted = False
            trial_step = min(4.0, step * 1.5)
            for _bt in range(18):
                cand = [
                    [w[k][j] - trial_step * grad[k][j] for j in range(dim)]
                    for k in range(k_num)
                ]
                cand_loss, cand_grad = _obj_and_grad(cand)
                if cand_loss <= cur_loss - 1e-4 * trial_step * grad_norm_sq:
                    w = cand
                    cur_loss = cand_loss
                    grad = cand_grad
                    step = trial_step
                    accepted = True
                    break
                trial_step *= 0.5
            if not accepted:
                break
        return w

    def _fit_temperature(
        self,
        weights: list[list[float]],
        cal_x: list[list[float]],
        cal_y: list[int],
    ) -> float:
        dim = len(weights[0])
        logits_list = [
            [sum(weights[k][j] * row[j] for j in range(dim)) for k in range(3)]
            for row in cal_x
        ]

        def _nll(temp: float) -> float:
            total = 0.0
            for logits, y in zip(logits_list, cal_y):
                scaled = [z / temp for z in logits]
                p = _softmax(scaled)
                total -= math.log(max(1e-12, p[y]))
            return total / len(cal_y)

        best_t = 1.0
        best_nll = _nll(1.0)
        for grid_step in range(5, 31):
            t = grid_step * 0.1
            val = _nll(t)
            if val < best_nll:
                best_nll = val
                best_t = t
        # Local refinement around best grid point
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

    def predict_probs(self, snapshot: FeatureSnapshot) -> tuple[dict[str, float], list[float]]:
        row = self._design_matrix([snapshot])[0]
        dim = len(row)
        raw_logits = [sum(self.weights[k][j] * row[j] for j in range(dim)) for k in range(3)]
        scaled = [z / max(0.25, self.temperature) for z in raw_logits]
        probs_vec = _softmax(scaled)
        return {label: round(probs_vec[idx], 6) for idx, label in enumerate(CLASSES)}, row

    def predict(self, snapshot: FeatureSnapshot) -> OutlookPrediction:
        probs, row = self.predict_probs(snapshot)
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
        for idx, col in enumerate(self.active_cols, start=1):
            contrib = (self.weights[top_idx][idx] / max(0.25, self.temperature)) * row[idx]
            raw_val = snapshot.values.get(col)
            if raw_val is None:
                continue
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

