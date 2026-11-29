"""Load Market Outlook configuration from config/outlook.yaml."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import yaml


@dataclass(frozen=True)
class HorizonConfig:
    timeframe: str
    min_train_bars: int
    min_eval_bars: int
    purge_bars: int
    embargo_bars: int
    horizon_bars: int
    flat_atr_multiple: float = 0.2
    schedule_ist: str | None = None
    refresh_minutes: int | None = None
    horizon_minutes: int | None = None


@dataclass(frozen=True)
class ModelConfig:
    l2_reg: float = 1.0
    max_iter: int = 500
    tol: float = 1e-4
    min_walkforward_folds: int = 3
    calibration_bins: int = 10
    max_calibration_ece: float = 0.12
    max_missing_feature_ratio: float = 0.45
    persistence_smoothing_alpha: float = 0.35


@dataclass(frozen=True)
class GatingConfig:
    event_buffer_minutes: int = 60
    conflicting_model_prob_min: float = 0.45
    conflicting_news_tilt_min: float = 0.35
    outlook_filter_enabled: bool = False


@dataclass(frozen=True)
class NewsOutlookConfig:
    news_in_probability: bool = False
    min_paired_test_n: int = 100
    bootstrap_resamples: int = 2000
    tier_weights: dict[str, float] = field(
        default_factory=lambda: {
            "official": 1.0,
            "reputable_publisher": 0.65,
            "social_unverified": 0.0,
        }
    )
    recency_half_life_hours: dict[str, float] = field(
        default_factory=lambda: {
            "pre_market": 12.0,
            "intraday": 4.0,
            "next_session": 12.0,
        }
    )


@dataclass(frozen=True)
class ScorecardConfig:
    min_edge_n: int = 100
    edge_bootstrap_resamples: int = 2000


@dataclass(frozen=True)
class VolatilityConfig:
    expected_range_source: str = "raw_trailing_atr"
    apply_atr_calibration: bool = False
    har_shadow_only: bool = True


@dataclass(frozen=True)
class OutlookConfig:
    flat_atr_multiple: float
    horizons: dict[str, HorizonConfig]
    model: ModelConfig
    gating: GatingConfig
    news: NewsOutlookConfig
    scorecard: ScorecardConfig
    volatility: VolatilityConfig = field(default_factory=VolatilityConfig)


def _default_horizons() -> dict[str, HorizonConfig]:
    return {
        "pre_market": HorizonConfig(
            timeframe="1d",
            min_train_bars=60,
            min_eval_bars=20,
            purge_bars=1,
            embargo_bars=1,
            horizon_bars=1,
            flat_atr_multiple=0.2,
            schedule_ist="08:30-09:10",
        ),
        "intraday": HorizonConfig(
            timeframe="15m",
            min_train_bars=160,
            min_eval_bars=40,
            purge_bars=4,
            embargo_bars=4,
            horizon_bars=4,
            flat_atr_multiple=0.2,
            refresh_minutes=15,
            horizon_minutes=60,
        ),
        "next_session": HorizonConfig(
            timeframe="1d",
            min_train_bars=60,
            min_eval_bars=20,
            purge_bars=1,
            embargo_bars=1,
            horizon_bars=1,
            flat_atr_multiple=0.2,
            schedule_ist="15:35",
        ),
    }


def load_outlook_config(path: Path) -> OutlookConfig:
    defaults = _default_horizons()
    if not path.exists():
        return OutlookConfig(
            flat_atr_multiple=0.2,
            horizons=defaults,
            model=ModelConfig(),
            gating=GatingConfig(),
            news=NewsOutlookConfig(),
            scorecard=ScorecardConfig(),
        )

    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    flat_default = float(raw.get("flat_atr_multiple") or 0.2)
    horizons: dict[str, HorizonConfig] = {}
    raw_h = raw.get("horizons") or {}
    for key, fallback in defaults.items():
        item = raw_h.get(key) or {}
        horizons[key] = HorizonConfig(
            timeframe=str(item.get("timeframe") or fallback.timeframe),
            min_train_bars=int(item.get("min_train_bars") or fallback.min_train_bars),
            min_eval_bars=int(item.get("min_eval_bars") or fallback.min_eval_bars),
            purge_bars=int(item.get("purge_bars") or fallback.purge_bars),
            embargo_bars=int(item.get("embargo_bars") or fallback.embargo_bars),
            horizon_bars=int(item.get("horizon_bars") or fallback.horizon_bars),
            flat_atr_multiple=float(item.get("flat_atr_multiple") or flat_default),
            schedule_ist=item.get("schedule_ist", fallback.schedule_ist),
            refresh_minutes=item.get("refresh_minutes", fallback.refresh_minutes),
            horizon_minutes=item.get("horizon_minutes", fallback.horizon_minutes),
        )

    m = raw.get("model") or {}
    model = ModelConfig(
        l2_reg=float(m.get("l2_reg", 1.0)),
        max_iter=int(m.get("max_iter", 500)),
        tol=float(m.get("tol", 1e-4)),
        min_walkforward_folds=int(m.get("min_walkforward_folds", 3)),
        calibration_bins=int(m.get("calibration_bins", 10)),
        max_calibration_ece=float(m.get("max_calibration_ece", 0.12)),
        max_missing_feature_ratio=float(m.get("max_missing_feature_ratio", 0.45)),
        persistence_smoothing_alpha=float(m.get("persistence_smoothing_alpha", 0.35)),
    )

    g = raw.get("gating") or {}
    gating = GatingConfig(
        event_buffer_minutes=int(g.get("event_buffer_minutes", 60)),
        conflicting_model_prob_min=float(g.get("conflicting_model_prob_min", 0.45)),
        conflicting_news_tilt_min=float(g.get("conflicting_news_tilt_min", 0.35)),
        outlook_filter_enabled=bool(g.get("outlook_filter_enabled", False)),
    )

    n = raw.get("news") or {}
    news = NewsOutlookConfig(
        news_in_probability=bool(n.get("news_in_probability", False)),
        min_paired_test_n=int(n.get("min_paired_test_n", 100)),
        bootstrap_resamples=int(n.get("bootstrap_resamples", 2000)),
        tier_weights={
            str(k): float(v)
            for k, v in (n.get("tier_weights") or NewsOutlookConfig().tier_weights).items()
        },
        recency_half_life_hours={
            str(k): float(v)
            for k, v in (
                n.get("recency_half_life_hours") or NewsOutlookConfig().recency_half_life_hours
            ).items()
        },
    )

    s = raw.get("scorecard") or {}
    scorecard = ScorecardConfig(
        min_edge_n=int(s.get("min_edge_n", 100)),
        edge_bootstrap_resamples=int(s.get("edge_bootstrap_resamples", 2000)),
    )

    v = raw.get("volatility") or {}
    volatility = VolatilityConfig(
        expected_range_source=str(v.get("expected_range_source", "raw_trailing_atr")),
        apply_atr_calibration=bool(v.get("apply_atr_calibration", False)),
        har_shadow_only=bool(v.get("har_shadow_only", True)),
    )

    return OutlookConfig(
        flat_atr_multiple=flat_default,
        horizons=horizons,
        model=model,
        gating=gating,
        news=news,
        scorecard=scorecard,
        volatility=volatility,
    )

