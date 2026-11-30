"""Verified tip gating engine — refuses to issue calls unless multi-factor checks pass."""

from tips.verifier import (
    HEADLINE_INDICES,
    HIGHER_TIMEFRAME_MAP,
    VerificationCheck,
    verify_tip_candidate,
)

__all__ = [
    "HEADLINE_INDICES",
    "HIGHER_TIMEFRAME_MAP",
    "VerificationCheck",
    "verify_tip_candidate",
]
