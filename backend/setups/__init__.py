"""Deterministic rule-based trade setup evaluation (Phase 4). No LLM."""

from setups.engine import (
    INTRADAY_SETUPS,
    SWING_HORIZONS,
    SWING_SETUPS,
    RiskConfigData,
    SetupEvaluation,
    evaluate_setup,
)

__all__ = [
    "INTRADAY_SETUPS",
    "RiskConfigData",
    "SWING_HORIZONS",
    "SWING_SETUPS",
    "SetupEvaluation",
    "evaluate_setup",
]

