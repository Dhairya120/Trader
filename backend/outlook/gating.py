"""Deterministic Stage 3 gating & UI context-only redaction for Market Outlook."""

from __future__ import annotations

from dataclasses import dataclass

from outlook.config import OutlookConfig
from outlook.features import FeatureSnapshot
from outlook.model import OutlookPrediction


@dataclass(frozen=True)
class GateEvaluation:
    is_no_call: bool
    gate_reasons: tuple[str, ...]
    gating_flags: dict[str, bool]
    effective_bias: str  # NO_CALL | CONTEXT_ONLY | UP | FLAT | DOWN
    no_call_reason: str | None
    is_simulated: bool
    show_probabilities: bool
    direction_mode: str  # CONTEXT_ONLY | ACTIVE


def evaluate_outlook_gates(
    *,
    horizon: str,
    snapshot: FeatureSnapshot,
    prediction: OutlookPrediction | None,
    data_freshness: str,
    outlook_config: OutlookConfig,
    edge_status: str = "NO_PROVEN_EDGE",
    train_bar_count: int = 0,
    horizon_disabled_reason: str | None = None,
    calibration_ece: float | None = None,
    news_tilt: float | None = None,
) -> GateEvaluation:
    """Evaluate mandatory NO_CALL gates & strict context-only mode while NO_PROVEN_EDGE."""
    h_cfg = outlook_config.horizons[horizon]
    m_cfg = outlook_config.model
    g_cfg = outlook_config.gating

    reasons: list[str] = []
    flags: dict[str, bool] = {
        "INSUFFICIENT_HISTORY": False,
        "NOT_LIVE": False,
        "STALE": False,
        "SIMULATED": False,
        "MISSING_FEATURES": False,
        "UNCALIBRATED": False,
        "EVENT_RISK": False,
        "CONFLICTING": False,
    }

    is_simulated = data_freshness == "SIMULATED"
    if is_simulated:
        flags["SIMULATED"] = True
        reasons.append("SIMULATED: development/simulated feed cannot produce live calls")

    if horizon_disabled_reason is not None or train_bar_count < h_cfg.min_train_bars:
        flags["INSUFFICIENT_HISTORY"] = True
        reasons.append(
            horizon_disabled_reason
            or f"INSUFFICIENT_HISTORY: {train_bar_count} bars < required {h_cfg.min_train_bars}"
        )

    if data_freshness == "UNAVAILABLE":
        flags["NOT_LIVE"] = True
        reasons.append("NOT_LIVE: market data UNAVAILABLE")
    elif data_freshness in {"STALE", "DELAYED"}:
        flags["STALE"] = True
        if horizon == "intraday":
            flags["NOT_LIVE"] = True
        reasons.append(f"STALE: intraday/quote freshness is {data_freshness}")

    if snapshot.core_missing or snapshot.missing_ratio > m_cfg.max_missing_feature_ratio:
        flags["MISSING_FEATURES"] = True
        reasons.append(
            "MISSING_FEATURES: "
            + (
                f"core={list(snapshot.core_missing)}"
                if snapshot.core_missing
                else f"missing_ratio={snapshot.missing_ratio:.2f}"
            )
        )

    if calibration_ece is not None and calibration_ece > m_cfg.max_calibration_ece:
        flags["UNCALIBRATED"] = True
        reasons.append(
            f"UNCALIBRATED: ECE {calibration_ece:.4f} > {m_cfg.max_calibration_ece:.4f}"
        )

    if snapshot.event_flags.get("event_in_horizon_window"):
        flags["EVENT_RISK"] = True
        active_names = [
            ev.get("name", "macro_event")
            for ev in (snapshot.event_flags.get("active_events") or [])
            if ev.get("impact") == "high"
        ]
        joined = ", ".join(active_names) or "event"
        reasons.append(f"EVENT_RISK: high-impact scheduled event in window ({joined})")

    # Check directional conflicts between model prob, trend structure, and non-stale news tilt
    if prediction is not None:
        up_p = prediction.probs.get("UP", 0.0)
        dn_p = prediction.probs.get("DOWN", 0.0)
        trend_num = snapshot.values.get("trend_num")
        model_dir = (
            1
            if up_p >= g_cfg.conflicting_model_prob_min and up_p > dn_p
            else (-1 if dn_p >= g_cfg.conflicting_model_prob_min and dn_p > up_p else 0)
        )
        news_dir = (
            1
            if (news_tilt is not None and news_tilt >= g_cfg.conflicting_news_tilt_min)
            else (
                -1
                if (news_tilt is not None and news_tilt <= -g_cfg.conflicting_news_tilt_min)
                else 0
            )
        )
        struct_dir = int(trend_num) if trend_num in (-1.0, 1.0) else 0

        conflict_parts: list[str] = []
        if model_dir != 0 and struct_dir != 0 and model_dir != struct_dir:
            conflict_parts.append("model vs structure")
        if model_dir != 0 and news_dir != 0 and model_dir != news_dir:
            conflict_parts.append("model vs news tilt")
        if struct_dir != 0 and news_dir != 0 and struct_dir != news_dir:
            conflict_parts.append("structure vs news tilt")

        if conflict_parts:
            flags["CONFLICTING"] = True
            reasons.append(f"CONFLICTING: {', '.join(conflict_parts)}")

    is_no_call = bool(reasons)
    no_call_reason = " | ".join(reasons) if reasons else None

    # Requirement #1: while edge_status != "EDGE" (i.e., NO_PROVEN_EDGE or PROVISIONAL),
    # main UI shows direction as "CONTEXT_ONLY" with NO probabilities displayed.
    has_edge = edge_status == "EDGE"
    direction_mode = "ACTIVE" if has_edge else "CONTEXT_ONLY"
    show_probabilities = has_edge and not is_no_call

    if is_no_call:
        effective_bias = "NO_CALL"
    elif not has_edge:
        effective_bias = "CONTEXT_ONLY"
    elif prediction is not None:
        effective_bias = prediction.bias_label
    else:
        effective_bias = "NO_CALL"

    return GateEvaluation(
        is_no_call=is_no_call,
        gate_reasons=tuple(reasons),
        gating_flags=flags,
        effective_bias=effective_bias,
        no_call_reason=no_call_reason,
        is_simulated=is_simulated,
        show_probabilities=show_probabilities,
        direction_mode=direction_mode,
    )
