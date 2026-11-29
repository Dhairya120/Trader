"""Stage 3 Market Outlook orchestrator: shadow direction, baselines, gating, and IST scheduling."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import asdict
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any

from indicators.structure import analyze_structure
from ingest.candles import Bar
from ingest.freshness import classify
from market.session import IST, Calendar, SessionState, evaluate_session
from market.universe import HEADLINE
from providers.base import resolve_volatility_index_symbol

from outlook.config import OutlookConfig, load_outlook_config
from outlook.events import EventsCalendar, load_events_calendar
from outlook.features import FeatureSnapshot, build_features
from outlook.gating import GateEvaluation, evaluate_outlook_gates
from outlook.ledger import (
    ForecastCreate,
    LedgerRequiresPostgresError,
    append_forecast_bundle,
    list_forecasts,
    new_forecast_group_id,
)
from outlook.model import CLASS_TO_IDX, CLASSES, MultinomialLogisticModel, OutlookPrediction
from outlook.resolver import resolve_due_forecasts
from outlook.scorecard import ScorecardSummary, load_scorecard
from outlook.validation import _supervised_samples, smoothed_persistence_probs
from outlook.volatility import VolatilityPrediction, predict_next_day_volatility

_REPO_ROOT = Path(__file__).resolve().parents[2]
_DEFAULT_OUTLOOK_CFG = _REPO_ROOT / "config" / "outlook.yaml"
_DEFAULT_EVENTS_CAL = _REPO_ROOT / "config" / "events.yaml"


def load_runtime_outlook_configs(
    *,
    outlook_path: Path | None = None,
    events_path: Path | None = None,
) -> tuple[OutlookConfig, EventsCalendar]:
    cfg = load_outlook_config(outlook_path or _DEFAULT_OUTLOOK_CFG)
    cal = load_events_calendar(events_path or _DEFAULT_EVENTS_CAL)
    return cfg, cal


def _next_trading_day(start_day: datetime, calendar: Calendar | None) -> datetime:
    cur = start_day.astimezone(IST) + timedelta(days=1)
    for _ in range(15):
        probe = cur.replace(hour=12, minute=0, second=0, microsecond=0)
        if calendar is not None:
            st = evaluate_session(probe, calendar).state
            if st not in {SessionState.CLOSED_WEEKEND, SessionState.CLOSED_HOLIDAY}:
                return probe
        elif cur.weekday() < 5:
            return probe
        cur += timedelta(days=1)
    return cur


def compute_horizon_times(
    *,
    horizon: str,
    now: datetime,
    calendar: Calendar | None = None,
) -> tuple[datetime, datetime]:
    ist = now.astimezone(IST)
    if horizon == "pre_market":
        return (
            ist.replace(second=0, microsecond=0),
            ist.replace(hour=15, minute=30, second=0, microsecond=0),
        )
    if horizon == "next_session":
        next_day = _next_trading_day(ist, calendar)
        return (
            ist.replace(second=0, microsecond=0),
            next_day.replace(hour=15, minute=30, second=0, microsecond=0),
        )
    # intraday 60m horizon
    return (
        ist.replace(second=0, microsecond=0),
        (ist + timedelta(minutes=60)).replace(second=0, microsecond=0),
    )


def _baseline_probs_from_samples(
    samples: Sequence[tuple[int, datetime, FeatureSnapshot, str, float]],
    *,
    as_of: datetime,
    alpha: float,
) -> tuple[dict[str, float], dict[str, float]]:
    if not samples:
        equal = {lbl: round(1.0 / 3.0, 6) for lbl in CLASSES}
        return equal, dict(equal)

    counts = [0, 0, 0]
    for _idx, _dt, _snap, lbl, _ret in samples:
        counts[CLASS_TO_IDX[lbl]] += 1
    total = len(samples) or 1
    clim_vec = [max(1e-6, c / total) for c in counts]
    csum = sum(clim_vec) or 1.0
    clim_norm = [round(v / csum, 6) for v in clim_vec]
    clim_dict = {lbl: clim_norm[idx] for idx, lbl in enumerate(CLASSES)}

    resolved = [s for s in samples if s[1] <= as_of]
    last_idx = CLASS_TO_IDX[resolved[-1][3]] if resolved else None
    pers_vec = smoothed_persistence_probs(last_idx, clim_norm, alpha=alpha)
    pers_dict = {lbl: pers_vec[idx] for idx, lbl in enumerate(CLASSES)}
    return clim_dict, pers_dict


def _extract_structure_summary(bars: Sequence[Bar]) -> dict:
    if not bars:
        return {
            "trend": "sideways",
            "structure_label": "insufficient data",
            "support_zones": [],
            "resistance_zones": [],
        }
    rep = analyze_structure(list(bars))
    return {
        "trend": rep.trend,
        "structure_label": rep.structure_label,
        "support_zones": list(rep.support_zones[:3]),
        "resistance_zones": list(rep.resistance_zones[:3]),
    }


def _safe_scorecard(
    store: Any,
    *,
    exchange: str,
    tradingsymbol: str,
    horizon: str,
    cfg: OutlookConfig,
) -> tuple[ScorecardSummary | None, str]:
    try:
        sc = load_scorecard(
            store,
            exchange=exchange,
            tradingsymbol=tradingsymbol,
            horizon=horizon,
            min_edge_n=cfg.scorecard.min_edge_n,
            bootstrap_resamples=cfg.scorecard.edge_bootstrap_resamples,
            include_simulated=False,
        )
        return sc, "POSTGRES_ACTIVE"
    except LedgerRequiresPostgresError:
        return None, "UNAVAILABLE_REQUIRES_POSTGRES"


def evaluate_and_log_instrument(
    *,
    store: Any,
    exchange: str,
    tradingsymbol: str,
    horizon: str,
    now: datetime,
    bars: Sequence[Bar],
    nifty_bars: Sequence[Bar] | None,
    bank_bars: Sequence[Bar] | None,
    data_freshness: str,
    outlook_config: OutlookConfig,
    events_calendar: EventsCalendar,
    session_calendar: Calendar | None = None,
    quote_india_vix: float | None = None,
    india_vix_freshness: str = "UNAVAILABLE",
    india_vix_by_date: Mapping[date, float] | None = None,
    news_tilt: float | None = None,
    stale_after_hours: int = 24,
    persist: bool = True,
) -> dict[str, Any]:
    """Build snapshot, run shadow model + baselines + gating, and log to Postgres."""
    from outlook.news_layer import compute_news_tilt_snapshot

    h_cfg = outlook_config.horizons[horizon]
    m_cfg = outlook_config.model
    inst_row = store.get(exchange.upper(), tradingsymbol.upper()) if store else None
    instrument_id = inst_row.id if inst_row is not None else None
    vix_live = (
        india_vix_freshness == "LIVE"
        and quote_india_vix is not None
        and float(quote_india_vix) > 0
    )
    live_vix_value = float(quote_india_vix) if vix_live else None

    decision_time, target_time = compute_horizon_times(
        horizon=horizon,
        now=now,
        calendar=session_calendar,
    )

    snapshot = build_features(
        exchange=exchange,
        tradingsymbol=tradingsymbol,
        horizon=horizon,
        as_of=decision_time,
        bars=bars,
        nifty_bars=nifty_bars,
        bank_bars=bank_bars,
        quote_india_vix=live_vix_value,
        calendar=events_calendar,
        event_buffer_minutes=outlook_config.gating.event_buffer_minutes,
    )

    samples = _supervised_samples(
        exchange=exchange,
        tradingsymbol=tradingsymbol,
        horizon=horizon,
        horizon_cfg=h_cfg,
        bars=bars,
        nifty_bars=nifty_bars,
        bank_bars=bank_bars,
        india_vix_by_date=india_vix_by_date if vix_live else None,
        calendar=events_calendar,
        event_buffer_minutes=outlook_config.gating.event_buffer_minutes,
    )
    resolved_train = [s for s in samples if s[1] <= decision_time]

    prediction: OutlookPrediction | None = None
    horizon_disabled_reason: str | None = None
    if len(resolved_train) < h_cfg.min_train_bars:
        horizon_disabled_reason = (
            f"INSUFFICIENT_HISTORY: {len(resolved_train)} supervised bars < "
            f"required {h_cfg.min_train_bars}"
        )
    else:
        model = MultinomialLogisticModel(
            l2_reg=m_cfg.l2_reg,
            max_iter=m_cfg.max_iter,
            tol=m_cfg.tol,
        )
        model.fit(
            [row[2] for row in resolved_train],
            [row[3] for row in resolved_train],
            [row[4] for row in resolved_train],
        )
        prediction = model.predict(snapshot)

    clim_probs, pers_probs = _baseline_probs_from_samples(
        resolved_train,
        as_of=decision_time,
        alpha=m_cfg.persistence_smoothing_alpha,
    )

    # Stage 2b expected-range forecast: calibrated_trailing_atr active, HAR shadow-only
    vol_pred: VolatilityPrediction | None = None
    if horizon in {"pre_market", "next_session"}:
        vol_pred = predict_next_day_volatility(
            exchange=exchange,
            tradingsymbol=tradingsymbol,
            bars=bars,
            india_vix_value=live_vix_value,
            india_vix_freshness=india_vix_freshness if vix_live else (
                "UNAVAILABLE" if live_vix_value is None and india_vix_freshness == "LIVE"
                else india_vix_freshness
            ),
            india_vix_by_date=india_vix_by_date if vix_live else None,
            calendar=events_calendar,
            min_train_bars=h_cfg.min_train_bars,
            expected_range_source=outlook_config.volatility.expected_range_source,
            apply_atr_calibration=outlook_config.volatility.apply_atr_calibration,
            har_shadow_only=outlook_config.volatility.har_shadow_only,
        )

    scorecard, ledger_status = _safe_scorecard(
        store,
        exchange=exchange,
        tradingsymbol=tradingsymbol,
        horizon=horizon,
        cfg=outlook_config,
    )
    edge_status = scorecard.edge_status if scorecard is not None else "NO_PROVEN_EDGE"
    cal_ece = scorecard.calibration_ece if scorecard is not None else None

    if news_tilt is not None:
        effective_news_tilt: float | None = news_tilt
        news_snapshot: dict[str, Any] = {
            "status": "CONTEXT_ONLY",
            "tilt": news_tilt,
            "in_probability": False,
            "item_count": 0,
            "cluster_count": 0,
            "stale_excluded_count": 0,
            "rumour_excluded_count": 0,
            "top_3_items": [],
            "excluded_rumour": [],
            "excluded_stale": [],
        }
    elif store is not None and hasattr(store, "load_news_items"):
        news_rows = store.load_news_items(limit=60)
        intel_map = (
            store.load_news_intelligence([n.content_hash for n in news_rows])
            if hasattr(store, "load_news_intelligence")
            else {}
        )
        news_snapshot = compute_news_tilt_snapshot(
            news_records=news_rows,
            intelligence_by_hash=intel_map,
            news_config=outlook_config.news,
            horizon=horizon,
            target_symbol=tradingsymbol,
            now=decision_time,
            stale_after_hours=stale_after_hours,
        )
        effective_news_tilt = news_snapshot.get("tilt")
    else:
        effective_news_tilt = None
        news_snapshot = {
            "status": "NO_ELIGIBLE_NEWS",
            "tilt": None,
            "in_probability": False,
            "item_count": 0,
            "cluster_count": 0,
            "stale_excluded_count": 0,
            "rumour_excluded_count": 0,
            "top_3_items": [],
            "excluded_rumour": [],
            "excluded_stale": [],
        }

    gate: GateEvaluation = evaluate_outlook_gates(
        horizon=horizon,
        snapshot=snapshot,
        prediction=prediction,
        data_freshness=data_freshness,
        outlook_config=outlook_config,
        edge_status=edge_status,
        train_bar_count=len(resolved_train),
        horizon_disabled_reason=horizon_disabled_reason,
        calibration_ece=cal_ece,
        news_tilt=effective_news_tilt,
    )
    availability_dict = {
        "available": list(snapshot.available_features),
        "unavailable": list(snapshot.unavailable_features),
        "missing_ratio": snapshot.missing_ratio,
        "core_missing": list(snapshot.core_missing),
    }

    persisted_ids: list[int] = []
    ledger_error: str | None = None
    group_id = new_forecast_group_id()

    if persist:
        shadow_probs = prediction.probs if prediction is not None else clim_probs
        shadow_intervals = prediction.prob_intervals if prediction is not None else None
        expected_range = (
            {
                "regime": prediction.expected_range.regime,
                "sample_size": prediction.expected_range.sample_size,
                "low_pct": prediction.expected_range.low_pct,
                "median_pct": prediction.expected_range.median_pct,
                "high_pct": prediction.expected_range.high_pct,
                "atr_pct": prediction.expected_range.atr_pct,
                "low_price": prediction.expected_range.low_price,
                "high_price": prediction.expected_range.high_price,
            }
            if prediction is not None
            else None
        )
        entries: list[ForecastCreate] = [
            ForecastCreate(
                forecast_group_id=group_id,
                instrument_id=instrument_id,
                exchange=exchange,
                tradingsymbol=tradingsymbol,
                horizon=horizon,
                forecast_type="direction",
                model_name="multinomial_logistic",
                model_role="shadow",
                decision_time=decision_time,
                target_time=target_time,
                model_version=prediction.model_version if prediction else "outlook-disabled",
                feature_snapshot=snapshot.values,
                feature_hash=snapshot.snapshot_hash,
                feature_availability=availability_dict,
                prob_up=shadow_probs["UP"],
                prob_flat=shadow_probs["FLAT"],
                prob_down=shadow_probs["DOWN"],
                prob_intervals=shadow_intervals,
                expected_range_pct=expected_range,
                news_tilt_snapshot=news_snapshot,
                gating_flags=gate.gating_flags,
                bias_label=gate.effective_bias,
                no_call_reason=gate.no_call_reason,
                data_freshness=data_freshness,
                is_simulated=gate.is_simulated,
                shadow_mode=True,
            ),
            ForecastCreate(
                forecast_group_id=group_id,
                instrument_id=instrument_id,
                exchange=exchange,
                tradingsymbol=tradingsymbol,
                horizon=horizon,
                forecast_type="direction",
                model_name="climatology",
                model_role="baseline",
                decision_time=decision_time,
                target_time=target_time,
                model_version="clim-v1",
                feature_snapshot={"train_n": len(resolved_train)},
                feature_hash=snapshot.snapshot_hash,
                feature_availability=availability_dict,
                prob_up=clim_probs["UP"],
                prob_flat=clim_probs["FLAT"],
                prob_down=clim_probs["DOWN"],
                gating_flags=gate.gating_flags,
                bias_label=max(CLASSES, key=lambda c: clim_probs[c]),
                no_call_reason=gate.no_call_reason,
                data_freshness=data_freshness,
                is_simulated=gate.is_simulated,
                shadow_mode=True,
            ),
            ForecastCreate(
                forecast_group_id=group_id,
                instrument_id=instrument_id,
                exchange=exchange,
                tradingsymbol=tradingsymbol,
                horizon=horizon,
                forecast_type="direction",
                model_name="smoothed_persistence",
                model_role="baseline",
                decision_time=decision_time,
                target_time=target_time,
                model_version=f"persist-alpha-{m_cfg.persistence_smoothing_alpha}",
                feature_snapshot={"train_n": len(resolved_train)},
                feature_hash=snapshot.snapshot_hash,
                feature_availability=availability_dict,
                prob_up=pers_probs["UP"],
                prob_flat=pers_probs["FLAT"],
                prob_down=pers_probs["DOWN"],
                gating_flags=gate.gating_flags,
                bias_label=max(CLASSES, key=lambda c: pers_probs[c]),
                no_call_reason=gate.no_call_reason,
                data_freshness=data_freshness,
                is_simulated=gate.is_simulated,
                shadow_mode=True,
            ),
        ]

        if vol_pred is not None and vol_pred.status == "OK":
            entries.append(
                ForecastCreate(
                    forecast_group_id=group_id,
                    instrument_id=instrument_id,
                    exchange=exchange,
                    tradingsymbol=tradingsymbol,
                    horizon=horizon,
                    forecast_type="volatility",
                    model_name="har_log_ridge",
                    model_role="shadow",
                    decision_time=decision_time,
                    target_time=target_time,
                    model_version="vol-har-ridge-v1",
                    feature_snapshot={"verdict": vol_pred.verdict_note},
                    feature_hash=snapshot.snapshot_hash,
                    feature_availability=availability_dict,
                    vol_pred_abs_pct=vol_pred.shadow_model_abs_ret_pct,
                    vol_pred_hl_pct=vol_pred.shadow_model_hl_range_pct,
                    gating_flags=gate.gating_flags,
                    bias_label="CONTEXT_ONLY",
                    no_call_reason=gate.no_call_reason,
                    data_freshness=data_freshness,
                    is_simulated=gate.is_simulated,
                    shadow_mode=True,
                )
            )
            for b_name, b_vals in vol_pred.baselines.items():
                if b_vals.get("abs_ret_pct") is None and b_vals.get("hl_range_pct") is None:
                    continue
                is_active_range = b_name == vol_pred.expected_range_source
                entries.append(
                    ForecastCreate(
                        forecast_group_id=group_id,
                        instrument_id=instrument_id,
                        exchange=exchange,
                        tradingsymbol=tradingsymbol,
                        horizon=horizon,
                        forecast_type="volatility",
                        model_name=b_name,
                        model_role="active" if is_active_range else "baseline",
                        decision_time=decision_time,
                        target_time=target_time,
                        model_version=(
                            "vol-raw-atr14-v1"
                            if b_name == "raw_trailing_atr"
                            else ("vol-calibrated-atr-v1" if is_active_range else "vol-baseline-v1")
                        ),
                        feature_snapshot={},
                        feature_hash=snapshot.snapshot_hash,
                        feature_availability=availability_dict,
                        vol_pred_abs_pct=b_vals.get("abs_ret_pct"),
                        vol_pred_hl_pct=b_vals.get("hl_range_pct"),
                        gating_flags=gate.gating_flags,
                        bias_label="CONTEXT_ONLY",
                        no_call_reason=gate.no_call_reason,
                        data_freshness=data_freshness,
                        is_simulated=gate.is_simulated,
                        shadow_mode=not is_active_range,
                    )
                )

        try:
            persisted_ids = append_forecast_bundle(store, entries)
            ledger_status = "POSTGRES_ACTIVE"
        except LedgerRequiresPostgresError as exc:
            ledger_status = "UNAVAILABLE_REQUIRES_POSTGRES"
            ledger_error = str(exc)

    default_vix_ref: dict[str, Any] = {
        "status": "UNAVAILABLE",
        "reason": (
            "Daily India VIX expected-move reference applies to pre_market / next_session"
            if horizon == "intraday"
            else (
                f"India VIX feed is {india_vix_freshness} (live provider feed required)"
                if india_vix_freshness != "LIVE"
                else "Provider has no LIVE India VIX quote"
            )
        ),
        "provider_freshness": india_vix_freshness,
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

    structure = _extract_structure_summary(bars)
    context_payload: dict[str, Any] = {
        "exchange": exchange.upper(),
        "tradingsymbol": tradingsymbol.upper(),
        "horizon": horizon,
        "decision_time": decision_time.isoformat(),
        "target_time": target_time.isoformat(),
        "direction_mode": gate.direction_mode,  # CONTEXT_ONLY while edge_status != EDGE
        "edge_status": edge_status,
        "show_probabilities": gate.show_probabilities,
        "status": "NO_CALL" if gate.is_no_call else gate.effective_bias,
        "is_no_call": gate.is_no_call,
        "no_call_reason": gate.no_call_reason,
        "gate_reasons": list(gate.gate_reasons),
        "gating_flags": gate.gating_flags,
        "data_freshness": data_freshness,
        "is_simulated": gate.is_simulated,
        "ledger_status": ledger_status,
        "ledger_persisted": bool(persisted_ids),
        "ledger_error": ledger_error,
        # Strictly strip probabilities & probability intervals from public UI payload when not EDGE
        "probs": (
            prediction.probs
            if gate.show_probabilities and prediction is not None
            else None
        ),
        "prob_intervals": (
            prediction.prob_intervals
            if gate.show_probabilities and prediction is not None
            else None
        ),
        "structure": structure,
        "events": snapshot.event_flags,
        "news_tilt": news_snapshot,
        "volatility_context": {
            "status": vol_pred.status if vol_pred else "DISABLED",
            "expected_range_source": (
                vol_pred.expected_range_source
                if vol_pred
                else outlook_config.volatility.expected_range_source
            ),
            "har_shadow_only": vol_pred.har_shadow_only if vol_pred else True,
            "expected_abs_ret_pct": vol_pred.active_abs_ret_pct if vol_pred else None,
            "expected_hl_range_pct": vol_pred.active_hl_range_pct if vol_pred else None,
            "atr_abs_scale": vol_pred.atr_abs_scale if vol_pred else None,
            "atr_hl_scale": vol_pred.atr_hl_scale if vol_pred else None,
            "note": vol_pred.verdict_note if vol_pred else None,
            "india_vix_reference": (
                vol_pred.india_vix_reference if vol_pred is not None else default_vix_ref
            ),
        },
        "disclaimer": (
            "Probabilistic research context only — NO_PROVEN_EDGE for daily direction. "
            "Not investment advice or a trade signal."
        ),
    }

    diagnostics_payload: dict[str, Any] = {
        **context_payload,
        "forecast_group_id": group_id,
        "snapshot_hash": snapshot.snapshot_hash,
        "train_bar_count": len(resolved_train),
        "feature_availability": availability_dict,
        "shadow_direction_model": {
            "model_name": "multinomial_logistic",
            "model_version": prediction.model_version if prediction else "disabled",
            "shadow_mode": True,
            "probs": prediction.probs if prediction else None,
            "prob_intervals": prediction.prob_intervals if prediction else None,
            "bias_label": prediction.bias_label if prediction else None,
            "top_drivers": list(prediction.top_drivers) if prediction else [],
        },
        "shadow_volatility_model": {
            "model_name": "har_log_ridge",
            "shadow_mode": True,
            "abs_ret_pct": vol_pred.shadow_model_abs_ret_pct if vol_pred else None,
            "hl_range_pct": vol_pred.shadow_model_hl_range_pct if vol_pred else None,
            "baselines": vol_pred.baselines if vol_pred else {},
        },
        "baselines": {
            "climatology": clim_probs,
            "smoothed_persistence": pers_probs,
        },
        "scorecard": asdict(scorecard) if scorecard is not None else None,
    }
    return {"context": context_payload, "diagnostics": diagnostics_payload}


class OutlookSchedulerState:
    """Tracks IST scheduling boundaries inside backend/worker.py."""

    def __init__(self) -> None:
        self.last_pre_market_date: Any = None
        self.last_intraday_slot: tuple[Any, int, int] | None = None
        self.last_next_session_date: Any = None
        self.last_resolve_at: datetime | None = None


def run_worker_outlook_cycle(
    *,
    store: Any,
    provider: Any,
    now: datetime,
    session_calendar: Calendar,
    scheduler_state: OutlookSchedulerState,
    outlook_config: OutlookConfig | None = None,
    events_calendar: EventsCalendar | None = None,
    stale_index_seconds: int = 5,
    stale_equity_seconds: int = 15,
    unavailable_seconds: int = 30,
) -> dict[str, Any]:
    """Run scheduled IST Market Outlook generation & outcome resolution cycle."""
    cfg = outlook_config or load_outlook_config(_DEFAULT_OUTLOOK_CFG)
    cal = events_calendar or load_events_calendar(_DEFAULT_EVENTS_CAL)
    ist = now.astimezone(IST)
    today = ist.date()
    session_snap = evaluate_session(ist, session_calendar)
    actions: list[str] = []

    is_trading_day = session_snap.state not in {
        SessionState.CLOSED_WEEKEND,
        SessionState.CLOSED_HOLIDAY,
        SessionState.UNKNOWN,
    }
    hhmm = ist.time()

    horizons_due: list[str] = []
    if (
        is_trading_day
        and time(8, 30) <= hhmm <= time(9, 10)
        and scheduler_state.last_pre_market_date != today
    ):
        horizons_due.append("pre_market")
        scheduler_state.last_pre_market_date = today

    if (
        session_snap.state in {SessionState.OPEN, SessionState.SPECIAL_SESSION}
        and time(9, 15) <= hhmm < time(15, 30)
    ):
        slot = (today, ist.hour, ist.minute // 15)
        if scheduler_state.last_intraday_slot != slot:
            horizons_due.append("intraday")
            scheduler_state.last_intraday_slot = slot

    if (
        is_trading_day
        and hhmm >= time(15, 35)
        and scheduler_state.last_next_session_date != today
        and session_snap.state in {SessionState.POST_CLOSE, SessionState.SPECIAL_SESSION}
    ):
        horizons_due.append("next_session")
        scheduler_state.last_next_session_date = today

    if horizons_due:
        nifty_row = store.get("NSE", "NIFTY 50")
        bank_row = store.get("NSE", "NIFTY BANK")
        vix_key = resolve_volatility_index_symbol(provider)
        vix_row = store.get(*vix_key) if vix_key is not None else None
        vix_q = store.load_quotes([vix_key]).get(vix_key) if vix_key is not None else None
        p_status = provider.status() if hasattr(provider, "status") else None
        p_connected = bool(getattr(p_status, "connected", False))
        vix_freshness = (
            classify(
                ist,
                vix_q.exchange_timestamp,
                session=session_snap,
                kind="index",
                provider_connected=p_connected,
                source=vix_q.source,
                stale_index_seconds=stale_index_seconds,
                stale_equity_seconds=stale_equity_seconds,
                unavailable_seconds=unavailable_seconds,
            )
            if vix_q is not None and vix_q.last_price is not None and float(vix_q.last_price) > 0
            else "UNAVAILABLE"
        )
        vix_val = (
            float(vix_q.last_price)
            if vix_freshness == "LIVE" and vix_q is not None and vix_q.last_price is not None
            else None
        )
        vix_bars = (
            store.load_candles(vix_row.id, "1d")
            if (vix_row and vix_freshness == "LIVE")
            else []
        )
        vix_by_date = (
            {
                b.open_time.astimezone(IST).date(): float(b.close)
                for b in vix_bars
                if b.close is not None and float(b.close) > 0
            }
            if vix_bars
            else None
        )
        for horizon in horizons_due:
            tf = "15m" if horizon == "intraday" else "1d"
            nifty_bars = store.load_candles(nifty_row.id, tf) if nifty_row else []
            bank_bars = store.load_candles(bank_row.id, tf) if bank_row else []
            for exchange, _label, candidates in HEADLINE:
                sym = candidates[0]
                row = store.get(exchange, sym)
                bars = store.load_candles(row.id, tf) if row else []
                freshness = (
                    "SIMULATED"
                    if getattr(provider, "name", "") == "simulated"
                    else ("LIVE" if session_snap.allows_live and bars else "UNAVAILABLE")
                )
                res = evaluate_and_log_instrument(
                    store=store,
                    exchange=exchange,
                    tradingsymbol=sym,
                    horizon=horizon,
                    now=ist,
                    bars=bars,
                    nifty_bars=nifty_bars if sym != "NIFTY 50" else None,
                    bank_bars=bank_bars if sym != "NIFTY BANK" else None,
                    data_freshness=freshness,
                    outlook_config=cfg,
                    events_calendar=cal,
                    session_calendar=session_calendar,
                    quote_india_vix=vix_val,
                    india_vix_freshness=vix_freshness,
                    india_vix_by_date=vix_by_date,
                    persist=True,
                )
                actions.append(
                    f"{horizon}:{sym}:persisted={res['context']['ledger_persisted']}"
                )

    resolved_summary: dict[str, int] | None = None
    if (
        scheduler_state.last_resolve_at is None
        or (ist - scheduler_state.last_resolve_at) >= timedelta(minutes=5)
    ):
        scheduler_state.last_resolve_at = ist
        try:
            resolved_summary = resolve_due_forecasts(
                store,
                now=ist,
                flat_atr_multiple=cfg.flat_atr_multiple,
            )
            actions.append(f"resolve:{resolved_summary}")
        except LedgerRequiresPostgresError:
            resolved_summary = None
            actions.append("resolve:skipped_requires_postgres")

    # Optional recent count check cleanly ignoring non-postgres
    recent_count = 0
    if getattr(store, "kind", None) == "postgres":
        recent_count = len(list_forecasts(store, limit=5))

    return {
        "horizons_due": horizons_due,
        "actions": actions,
        "resolved": resolved_summary,
        "recent_count": recent_count,
    }
