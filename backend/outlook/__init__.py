"""Probabilistic Market Outlook module (features, baseline quant model, validation)."""

from __future__ import annotations

from outlook.config import OutlookConfig, load_outlook_config
from outlook.events import EventsCalendar, EventWindowFlags, evaluate_events, load_events_calendar
from outlook.features import NUMERIC_FEATURE_NAMES, FeatureSnapshot, build_features
from outlook.model import CLASSES, MoveRange, MultinomialLogisticModel, OutlookPrediction
from outlook.validation import WalkForwardReport, run_walk_forward_validation

__all__ = [
    "CLASSES",
    "EventsCalendar",
    "EventWindowFlags",
    "FeatureSnapshot",
    "MultinomialLogisticModel",
    "MoveRange",
    "NUMERIC_FEATURE_NAMES",
    "OutlookConfig",
    "OutlookPrediction",
    "WalkForwardReport",
    "build_features",
    "evaluate_events",
    "load_events_calendar",
    "load_outlook_config",
    "run_walk_forward_validation",
]

