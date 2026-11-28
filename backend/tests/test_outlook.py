"""Stage 2+ tests for Market Outlook: config, events, point-in-time features, walk-forward."""

from __future__ import annotations

import math
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

from ingest.candles import Bar
from market.session import IST
from outlook.config import load_outlook_config
from outlook.events import evaluate_events, load_events_calendar
from outlook.features import build_features
from outlook.model import MultinomialLogisticModel, classify_return
from outlook.validation import run_walk_forward_validation

ROOT = Path(__file__).resolve().parents[2]


def _make_daily_bars(count: int, *, pattern: str = "trend_signal") -> list[Bar]:
    start = datetime(2026, 1, 1, 9, 15, tzinfo=IST)
    bars: list[Bar] = []
    price = 22000.0
    day = start
    while len(bars) < count:
        if day.weekday() < 5:
            idx = len(bars)
            if pattern == "trend_signal":
                # Deterministic regime where smoothed momentum gives mild signal
                sig = math.sin(idx / 6.0)
                drift = 0.0045 if sig > 0.1 else (-0.0045 if sig < -0.1 else 0.0002)
            else:
                # Independent alternating noise where climatology should stay competitive
                drift = 0.003 if (idx % 2 == 0) else -0.003
            prev = price
            close = max(100.0, prev * (1.0 + drift))
            hi = max(prev, close) * 1.004
            lo = min(prev, close) * 0.996
            bars.append(
                Bar(
                    open_time=day,
                    open=Decimal(f"{prev:.2f}"),
                    high=Decimal(f"{hi:.2f}"),
                    low=Decimal(f"{lo:.2f}"),
                    close=Decimal(f"{close:.2f}"),
                    volume=None,
                    is_gap=False,
                    source="fixture",
                )
            )
            price = close
        day += timedelta(days=1)
    return bars


def _make_intraday_bars(count: int) -> list[Bar]:
    bars: list[Bar] = []
    price = 22500.0
    day = datetime(2026, 10, 5, 9, 15, tzinfo=IST)
    bar_idx = 0
    while len(bars) < count:
        if day.weekday() < 5:
            for slot in range(25):  # 25 x 15m bars = 09:15..15:15
                if len(bars) >= count:
                    break
                ts = day + timedelta(minutes=15 * slot)
                drift = 0.0012 * math.sin(bar_idx / 5.0)
                close = price * (1.0 + drift)
                bars.append(
                    Bar(
                        open_time=ts,
                        open=Decimal(f"{price:.2f}"),
                        high=Decimal(f"{max(price, close) * 1.0015:.2f}"),
                        low=Decimal(f"{min(price, close) * 0.9985:.2f}"),
                        close=Decimal(f"{close:.2f}"),
                        volume=None,
                        is_gap=False,
                        source="fixture",
                    )
                )
                price = close
                bar_idx += 1
        day += timedelta(days=1)
    return bars


def test_outlook_config_and_events_calendar_load_with_sources():
    cfg = load_outlook_config(ROOT / "config" / "outlook.yaml")
    assert cfg.flat_atr_multiple == 0.2
    assert cfg.gating.outlook_filter_enabled is False
    assert cfg.news.news_in_probability is False
    assert cfg.news.min_paired_test_n == 100

    cal = load_events_calendar(ROOT / "config" / "events.yaml")
    assert cal.verified_on is not None
    assert len(cal.events) >= 10
    assert all(ev.source_url.startswith("https://") for ev in cal.events)

    # FOMC Dec 9, 2026 14:00 EST -> Dec 10 00:30 IST should trigger buffer near pre-market
    w_start = datetime(2026, 12, 9, 23, 45, tzinfo=IST)
    w_end = datetime(2026, 12, 10, 1, 30, tzinfo=IST)
    flags = evaluate_events(w_start, w_end, instrument="NIFTY 50", calendar=cal, buffer_minutes=60)
    assert flags.event_in_horizon_window is True
    assert flags.has_unknown_major_event is True  # Budget 2027 + heavyweight earnings UNKNOWN


def test_point_in_time_feature_isolation():
    bars = _make_intraday_bars(120)
    t = bars[79].open_time

    snap_orig = build_features(
        exchange="NSE",
        tradingsymbol="NIFTY 50",
        horizon="intraday",
        as_of=t,
        bars=bars,
    )

    # Mutate every bar strictly after time t dramatically + append an extreme future bar
    mutated = list(bars[:80])
    for fut in bars[80:]:
        mutated.append(
            Bar(
                open_time=fut.open_time,
                open=Decimal("99999.00"),
                high=Decimal("99999.00"),
                low=Decimal("100.00"),
                close=Decimal("500.00"),
                volume=Decimal("99999999"),
                is_gap=False,
                source="mutated_future",
            )
        )
    snap_mutated = build_features(
        exchange="NSE",
        tradingsymbol="NIFTY 50",
        horizon="intraday",
        as_of=t,
        bars=mutated,
    )

    assert snap_orig.snapshot_hash == snap_mutated.snapshot_hash
    assert snap_orig.values == snap_mutated.values
    assert "fii_dii" in snap_orig.unavailable_features
    assert "global_markets" in snap_orig.unavailable_features
    assert "india_vix" in snap_orig.unavailable_features

    # Pre-market at 08:45 IST on a daily bar's date must ignore that same day's 09:15 bar
    daily = _make_daily_bars(80)
    day_target = daily[-1].open_time.astimezone(IST).date()
    pre_as_of = datetime.combine(day_target, datetime.min.time(), tzinfo=IST).replace(
        hour=8,
        minute=45,
    )
    pre_orig = build_features(
        exchange="NSE",
        tradingsymbol="NIFTY 50",
        horizon="pre_market",
        as_of=pre_as_of,
        bars=daily,
    )
    daily_altered = list(daily[:-1]) + [
        Bar(
            open_time=daily[-1].open_time,
            open=Decimal("1000.00"),
            high=Decimal("50000.00"),
            low=Decimal("1000.00"),
            close=Decimal("50000.00"),
            volume=None,
            is_gap=False,
            source="future_day",
        )
    ]
    pre_mutated = build_features(
        exchange="NSE",
        tradingsymbol="NIFTY 50",
        horizon="pre_market",
        as_of=pre_as_of,
        bars=daily_altered,
    )
    assert pre_orig.snapshot_hash == pre_mutated.snapshot_hash


def test_walk_forward_purge_embargo_calibration_and_insufficient_history():
    cfg = load_outlook_config(ROOT / "config" / "outlook.yaml")

    # 1. Insufficient history disables horizon cleanly
    short_bars = _make_daily_bars(40)
    short_report = run_walk_forward_validation(
        exchange="NSE",
        tradingsymbol="NIFTY 50",
        horizon="next_session",
        bars=short_bars,
        outlook_config=cfg,
    )
    assert short_report.status == "DISABLED_INSUFFICIENT_HISTORY"
    assert short_report.fold_count == 0

    # 2. Full intraday walk-forward checks strict purge/embargo (horizon=4, total_gap=8)
    intraday_bars = _make_intraday_bars(320)
    report = run_walk_forward_validation(
        exchange="NSE",
        tradingsymbol="NIFTY 50",
        horizon="intraday",
        bars=intraday_bars,
        outlook_config=cfg,
    )
    assert report.sample_size > 0
    assert report.fold_count >= cfg.model.min_walkforward_folds
    assert report.model_metrics is not None
    assert report.climatology_metrics is not None
    assert report.persistence_metrics is not None
    assert len(report.reliability_table) == cfg.model.calibration_bins
    assert report.calibration_ece is not None

    for fold in report.folds:
        assert fold.purge_bars == cfg.horizons["intraday"].purge_bars
        assert fold.embargo_bars == cfg.horizons["intraday"].embargo_bars
        assert fold.train_max_target_time < fold.eval_min_decision_time


def test_model_calibration_check_and_flat_threshold():
    assert classify_return(0.10, 1.0, 0.2) == "FLAT"
    assert classify_return(0.25, 1.0, 0.2) == "UP"
    assert classify_return(-0.25, 1.0, 0.2) == "DOWN"

    bars = _make_daily_bars(240, pattern="trend_signal")
    cfg = load_outlook_config(ROOT / "config" / "outlook.yaml")
    report = run_walk_forward_validation(
        exchange="NSE",
        tradingsymbol="NIFTY 50",
        horizon="next_session",
        bars=bars,
        outlook_config=cfg,
    )
    assert report.fold_count >= 3
    assert report.calibration_ece is not None and report.calibration_ece < 0.25

    # Verify MultinomialLogisticModel outputs normalized probabilities + valid move range
    snaps = [
        build_features(
            exchange="NSE",
            tradingsymbol="NIFTY 50",
            horizon="next_session",
            as_of=b.open_time.replace(hour=15, minute=35),
            bars=bars[: idx + 1],
        )
        for idx, b in enumerate(bars[30:100], start=30)
    ]
    labels = [
        classify_return(
            (float(bars[idx + 1].close or 1) - float(bars[idx].close or 1))
            / float(bars[idx].close or 1)
            * 100.0,
            s.atr_pct or 1.0,
            0.2,
        )
        for idx, s in zip(range(30, 100), snaps)
    ]
    rets = [
        (float(bars[idx + 1].close or 1) - float(bars[idx].close or 1))
        / float(bars[idx].close or 1)
        * 100.0
        for idx in range(30, 100)
    ]
    model = MultinomialLogisticModel(l2_reg=1.0)
    model.fit(snaps, labels, rets)
    pred = model.predict(snaps[-1])
    assert abs(sum(pred.probs.values()) - 1.0) < 1e-4
    assert pred.expected_range.low_pct <= pred.expected_range.high_pct

