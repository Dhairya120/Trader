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
from outlook.validation import (
    paired_logloss_bootstrap_ci,
    run_walk_forward_validation,
    smoothed_persistence_probs,
)

ROOT = Path(__file__).resolve().parents[2]


def _make_daily_bars(
    count: int,
    *,
    pattern: str = "trend_signal",
    start: datetime | None = None,
) -> list[Bar]:
    base_start = start or datetime(2026, 1, 1, 9, 15, tzinfo=IST)
    bars: list[Bar] = []
    price = 22000.0
    day = base_start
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


# ---- Step 4 verification tests ----


def test_smoothed_persistence_probs_basic():
    """Verify smoothed persistence formula and edge cases."""
    clim = [0.3, 0.4, 0.3]  # DOWN, FLAT, UP

    # When last_class_idx is None, falls back to climatology
    result_none = smoothed_persistence_probs(None, clim, alpha=0.35)
    for a, b in zip(result_none, clim):
        assert abs(a - b) < 1e-6

    # When alpha=0 (pure persistence), all mass on last class
    result_pure = smoothed_persistence_probs(2, clim, alpha=0.0)
    assert abs(result_pure[2] - 1.0) < 1e-6
    assert abs(result_pure[0]) < 1e-6
    assert abs(result_pure[1]) < 1e-6

    # When alpha=1 (ignore persistence), equals climatology
    result_clim = smoothed_persistence_probs(0, clim, alpha=1.0)
    for a, b in zip(result_clim, clim):
        assert abs(a - b) < 1e-6

    # Default alpha=0.35, last_class_idx=1 (FLAT)
    result_mid = smoothed_persistence_probs(1, clim, alpha=0.35)
    # p(FLAT) = (1-0.35)*1.0 + 0.35*0.4 = 0.65 + 0.14 = 0.79
    # p(DOWN) = 0 + 0.35*0.3 = 0.105
    # p(UP)   = 0 + 0.35*0.3 = 0.105
    assert abs(sum(result_mid) - 1.0) < 1e-5
    assert result_mid[1] > result_mid[0]  # FLAT > DOWN
    assert result_mid[1] > result_mid[2]  # FLAT > UP
    expected_flat = (0.65 + 0.14) / (0.65 + 0.14 + 0.105 + 0.105)
    assert abs(result_mid[1] - expected_flat) < 1e-4


def test_paired_logloss_bootstrap_ci_deterministic():
    """Verify bootstrap CI on a simple deterministic case."""
    import numpy as np

    rng = np.random.default_rng(99)
    n = 200
    y = rng.integers(0, 3, size=n).tolist()

    # Model: slightly better than baseline (closer to 1-hot)
    model_p = []
    base_p = []
    for yi in y:
        row_m = [0.1, 0.1, 0.1]
        row_m[yi] = 0.7
        model_p.append(row_m)
        base_p.append([1.0 / 3.0, 1.0 / 3.0, 1.0 / 3.0])

    mean_diff, (lo, hi) = paired_logloss_bootstrap_ci(
        y, model_p, base_p, n_resamples=1000, seed=42
    )
    # Model has lower log loss, so diff should be negative
    assert mean_diff < 0.0
    assert hi < 0.0  # entire CI below zero => model is better
    assert lo <= hi

    # Identical probs => diff ≈ 0, CI straddles 0
    diff2, (lo2, hi2) = paired_logloss_bootstrap_ci(
        y, base_p, base_p, n_resamples=500, seed=42
    )
    assert abs(diff2) < 1e-9
    assert abs(lo2) < 1e-9
    assert abs(hi2) < 1e-9


def test_sklearn_parity_on_fixed_data():
    """Verify our MultinomialLogisticModel wraps sklearn correctly on numeric data."""
    import numpy as np
    from outlook.features import FeatureSnapshot
    from sklearn.impute import SimpleImputer
    from sklearn.linear_model import LogisticRegression
    from sklearn.pipeline import Pipeline
    from sklearn.preprocessing import StandardScaler

    rng = np.random.default_rng(7)
    n_train = 80
    n_feat = 4
    X = rng.standard_normal((n_train, n_feat))
    y_idx = rng.integers(0, 3, size=n_train)
    labels_map = {0: "DOWN", 1: "FLAT", 2: "UP"}

    # Build FeatureSnapshot stubs with numeric feature names
    feat_names = [f"f{i}" for i in range(n_feat)]
    snapshots = []
    for row in X:
        values = {feat_names[j]: float(row[j]) for j in range(n_feat)}
        snap = FeatureSnapshot(
            exchange="NSE",
            tradingsymbol="TEST",
            horizon="next_session",
            as_of=datetime(2026, 6, 1, 15, 35, tzinfo=IST),
            last_close=22000.0,
            atr_pct=1.0,
            values=values,
            available_features=tuple(feat_names),
            unavailable_features=(),
            missing_ratio=0.0,
            core_missing=(),
            levels={},
            event_flags={},
            snapshot_hash="test",
        )
        snapshots.append(snap)

    labels = [labels_map[int(yi)] for yi in y_idx]
    rets = [(1.5 if yi == 2 else (-1.5 if yi == 0 else 0.05)) for yi in y_idx]

    # --- Our wrapper ---
    model = MultinomialLogisticModel(l2_reg=1.0, max_iter=500, tol=1e-4)
    model.fit(snapshots, labels, rets)

    # --- Raw sklearn reference ---
    ref_pipe = Pipeline([
        ("imputer", SimpleImputer(strategy="mean")),
        ("scaler", StandardScaler()),
        ("clf", LogisticRegression(C=1.0, solver="lbfgs", max_iter=500, tol=1e-4)),
    ])
    ref_pipe.fit(X, y_idx)
    ref_pipe.predict_proba(X[-1:])  # verify no crash

    # Compare: our model's raw probabilities (before temperature) should match
    # sklearn reference on same data. Temperature calibration may differ slightly,
    # so we check that the pipeline coefficients match exactly.
    our_clf = model.pipeline.named_steps["clf"]
    ref_clf = ref_pipe.named_steps["clf"]
    assert list(our_clf.classes_) == list(ref_clf.classes_)

    our_coef = our_clf.coef_
    ref_coef = ref_clf.coef_
    assert our_coef.shape == ref_coef.shape
    assert np.allclose(our_coef, ref_coef, atol=1e-4), (
        f"Coef mismatch: max diff {np.max(np.abs(our_coef - ref_coef))}"
    )

    # Predict and verify normalized output
    pred = model.predict(snapshots[-1])
    assert abs(sum(pred.probs.values()) - 1.0) < 1e-5
    assert pred.model_version == "outlook-sklearn-logit-v2"


# ---- Step 5 data_loader tests ----


def test_data_loader_loads_real_csvs():
    """Load real research CSVs and verify sorting, OHLC bounds, VIX range, and holiday gaps."""
    from datetime import date

    from outlook.data_loader import DataValidationError, load_research_csv, load_vix_by_date

    # NIFTY 50 & NIFTY BANK must pass strict holiday gap validation (0 non-holiday gaps)
    for instrument in ("NIFTY 50", "NIFTY BANK"):
        result = load_research_csv(instrument, strict_holidays=True)
        assert result.row_count > 1000, f"{instrument}: only {result.row_count} rows"
        assert result.errors == []
        assert result.unexpected_weekday_gaps == []
        assert result.holiday_gaps_count == 71
        assert result.metadata is not None
        assert result.metadata.source_url.startswith("https://")
        assert result.metadata.download_date == "2026-11-29"
        assert result.date_range[0] == date(2021, 11, 29)
        assert result.date_range[1] == date(2026, 11, 27)

        dates = [b.open_time.date() for b in result.bars]
        assert dates == sorted(dates)
        assert len(dates) == len(set(dates)), f"{instrument}: duplicate dates"
        for bar in result.bars:
            assert bar.open > 0 and bar.high > 0 and bar.low > 0 and bar.close > 0
            assert bar.low <= min(bar.open, bar.close)
            assert max(bar.open, bar.close) <= bar.high

    # INDIA VIX & SENSEX have known Yahoo-omitted NSE open weekdays (rejected under strict mode)
    for aux_inst, expected_count in (("INDIA VIX", 5), ("SENSEX", 1)):
        try:
            load_research_csv(aux_inst, strict_holidays=True)
            assert False, f"{aux_inst} should fail strict holiday gap validation"
        except DataValidationError as exc:
            assert "non-holiday weekday gaps" in str(exc)

        aux_res = load_research_csv(aux_inst, strict_holidays=False)
        assert len(aux_res.unexpected_weekday_gaps) == expected_count
        assert aux_res.row_count > 1000
        assert aux_res.metadata is not None

    vix = load_research_csv("INDIA VIX", strict_holidays=False)
    for bar in vix.bars:
        assert 5.0 <= float(bar.close) <= 90.0

    vix_map = load_vix_by_date(strict_holidays=False)
    assert len(vix_map) == vix.row_count
    assert date(2024, 1, 1) not in vix_map  # omitted by Yahoo, must not be fabricated
    for v in vix_map.values():
        assert 5.0 <= v <= 90.0


def test_data_loader_rejects_corrupted_csv(tmp_path):
    """Test that data_loader rejects duplicate dates, bad OHLC, bad VIX, and non-holiday gaps."""
    from outlook.data_loader import DataValidationError, load_research_csv

    (tmp_path / "metadata.yaml").write_text(
        "files:\n"
        "  NIFTY_50_daily.csv:\n"
        "    source_url: 'https://example.com'\n"
        "    download_date: '2026-11-29'\n"
        "  INDIA_VIX_daily.csv:\n"
        "    source_url: 'https://example.com'\n"
        "    download_date: '2026-11-29'\n"
    )

    csv_path = tmp_path / "NIFTY_50_daily.csv"
    csv_path.write_text(
        "Date,Open,High,Low,Close,Volume\n"
        "2026-01-02,22000,22100,21900,22050,100\n"
        "2026-01-02,22000,22100,21900,22050,100\n"
    )
    try:
        load_research_csv("NIFTY 50", data_dir=tmp_path)
        assert False, "Should have raised DataValidationError"
    except DataValidationError as e:
        assert "not strictly after" in str(e).lower() or "validation" in str(e).lower()

    # Negative price & impossible OHLC (Low > Close)
    csv_path.write_text(
        "Date,Open,High,Low,Close,Volume\n"
        "2026-01-02,-100,22100,21900,22050,100\n"
    )
    try:
        load_research_csv("NIFTY 50", data_dir=tmp_path)
        assert False, "Should have raised DataValidationError"
    except DataValidationError as e:
        assert "non-positive" in str(e).lower()

    csv_path.write_text(
        "Date,Open,High,Low,Close,Volume\n"
        "2026-01-02,22000,22100,22090,22050,100\n"
    )
    try:
        load_research_csv("NIFTY 50", data_dir=tmp_path)
        assert False, "Should have raised DataValidationError on Low > Close"
    except DataValidationError as e:
        assert "impossible ohlc" in str(e).lower()

    # Synthetic non-holiday weekday gap (missing Tuesday 2026-01-06 between Jan 5 and Jan 7)
    csv_path.write_text(
        "Date,Open,High,Low,Close,Volume\n"
        "2026-01-05,22000,22100,21950,22050,100\n"
        "2026-01-07,22050,22150,22000,22100,100\n"
    )
    try:
        load_research_csv("NIFTY 50", data_dir=tmp_path, strict_holidays=True)
        assert False, "Should reject missing non-holiday weekday"
    except DataValidationError as e:
        assert "2026-01-06" in str(e)

    # Implausible VIX close
    vix_path = tmp_path / "INDIA_VIX_daily.csv"
    vix_path.write_text(
        "Date,Open,High,Low,Close,Volume\n"
        "2026-01-02,120,125,115,120,0\n"
    )
    try:
        load_research_csv("INDIA VIX", data_dir=tmp_path)
        assert False, "Should reject implausible VIX"
    except DataValidationError as e:
        assert "outside" in str(e).lower()

    # Unknown instrument
    try:
        load_research_csv("UNKNOWN_INDEX", data_dir=tmp_path)
        assert False, "Should have raised DataValidationError"
    except DataValidationError as e:
        assert "unknown" in str(e).lower()


# ---- Stage 2b & Stage 3 tests ----


def test_stage2b_volatility_walk_forward_and_prediction():
    """Verify Stage 2b calibrated baselines, stationary block/DM-HAC CIs, and primary contract."""
    import numpy as np
    from outlook.volatility import (
        diebold_mariano_hac_ci,
        ordinary_bootstrap_ci,
        predict_next_day_volatility,
        run_volatility_walk_forward,
        stationary_block_bootstrap_ci,
    )

    # Check autocorrelation-aware CIs widen relative to i.i.d. ordinary bootstrap under persistence
    rng = np.random.default_rng(11)
    ar = np.zeros(240, dtype=float)
    eps = rng.normal(0.0, 0.2, size=240)
    for t in range(1, 240):
        ar[t] = 0.75 * ar[t - 1] + eps[t]
    _, (o_lo, o_hi) = ordinary_bootstrap_ci(ar, n_resamples=1000, seed=7)
    _, (b_lo, b_hi) = stationary_block_bootstrap_ci(ar, avg_block_len=10, n_resamples=1000, seed=7)
    dm_stat, dm_p, (d_lo, d_hi) = diebold_mariano_hac_ci(ar)
    assert (b_hi - b_lo) > (o_hi - o_lo)
    assert (d_hi - d_lo) > (o_hi - o_lo)
    assert 0.0 <= dm_p <= 1.0 and isinstance(dm_stat, float)

    bars = _make_daily_bars(160, pattern="trend_signal")
    cal = load_events_calendar(ROOT / "config" / "events.yaml")
    vix_map = {b.open_time.date(): 14.5 for b in bars[:-3]}  # leave a few missing VIX days

    rep = run_volatility_walk_forward(
        exchange="NSE",
        tradingsymbol="NIFTY 50",
        bars=bars,
        india_vix_by_date=vix_map,
        calendar=cal,
    )
    assert rep.status == "OK"
    assert rep.primary_comparison_name == "hl_range QLIKE vs calibrated trailing_atr"
    assert rep.recommended_expected_range_source in {
        "raw_trailing_atr",
        "har_log_ridge",
    }
    assert rep.abs_ret_report is not None and rep.hl_range_report is not None
    for sub in (rep.abs_ret_report, rep.hl_range_report):
        assert sub.sample_size > 0
        assert sub.fold_count >= 3
        assert sub.model_metrics.mae >= 0.0
        assert sub.model_metrics.qlike >= 0.0
        names = {c.baseline_name for c in sub.comparisons}
        assert names == {"india_vix_implied", "trailing_atr", "ewma"}
        for comp in sub.comparisons:
            assert comp.mae_role == "exploratory"
            expected_qlike_role = (
                "PRIMARY"
                if (sub.target == "hl_range" and comp.baseline_name == "trailing_atr")
                else "exploratory"
            )
            assert comp.qlike_role == expected_qlike_role
        assert sub.verdict in {"beats baselines", "does not beat baselines"}

    assert "atr_hl_qlike_scale_last" in rep.calibration_scales
    assert "ewma_hl_qlike_scale_last" in rep.calibration_scales

    pred_live = predict_next_day_volatility(
        exchange="NSE",
        tradingsymbol="NIFTY 50",
        bars=bars,
        india_vix_value=14.2,
        india_vix_freshness="LIVE",
        calendar=cal,
    )
    assert pred_live.status == "OK"
    assert pred_live.expected_range_source == "raw_trailing_atr"
    assert pred_live.har_shadow_only is True
    assert pred_live.atr_hl_scale == 1.0
    assert pred_live.atr_abs_scale is None
    assert pred_live.active_abs_ret_pct is None
    assert (
        pred_live.active_hl_range_pct
        == pred_live.baselines["raw_trailing_atr"]["hl_range_pct"]
    )
    assert (
        pred_live.shadow_model_abs_ret_pct is not None
        and pred_live.shadow_model_abs_ret_pct > 0
    )
    assert {
        "raw_trailing_atr",
        "india_vix_implied",
        "calibrated_trailing_atr",
        "ewma",
    } <= set(pred_live.baselines.keys())
    assert pred_live.india_vix_reference["status"] == "LIVE"
    assert pred_live.india_vix_reference["implied_abs_ret_pct"] > 0
    assert pred_live.india_vix_reference["implied_hl_range_pct"] > 0

    for bad_freshness in ("SIMULATED", "STALE", "UNAVAILABLE"):
        pred_nonlive = predict_next_day_volatility(
            exchange="NSE",
            tradingsymbol="NIFTY 50",
            bars=bars,
            india_vix_value=14.2,
            india_vix_freshness=bad_freshness,
            calendar=cal,
        )
        assert pred_nonlive.india_vix_reference["status"] == "UNAVAILABLE"
        assert pred_nonlive.india_vix_reference["vix_spot"] is None
        assert pred_nonlive.india_vix_reference["implied_hl_range_pct"] is None
        assert pred_nonlive.baselines["india_vix_implied"] == {
            "abs_ret_pct": None,
            "hl_range_pct": None,
        }


def test_stage3_postgres_only_ledger_refuses_memorystore_and_emits_append_only_ddl():
    """Verify append-only Postgres schema/triggers and strict rejection of MemoryStore."""
    from app.schema import OUTLOOK_APPEND_ONLY_SQL, TABLES, build_restricted_role_sql
    from app.store import MemoryStore
    from outlook.ledger import (
        ForecastCreate,
        LedgerRequiresPostgresError,
        append_forecast_bundle,
        new_forecast_group_id,
    )

    mem = MemoryStore()
    gid = new_forecast_group_id()
    sample_fc = ForecastCreate(
        forecast_group_id=gid,
        instrument_id=None,
        exchange="NSE",
        tradingsymbol="NIFTY 50",
        horizon="next_session",
        forecast_type="direction",
        model_name="multinomial_logistic",
        model_role="shadow",
        decision_time=datetime(2026, 11, 27, 15, 35, tzinfo=IST),
        target_time=datetime(2026, 11, 30, 15, 30, tzinfo=IST),
        model_version="outlook-sklearn-logit-v2",
        feature_snapshot={"trend_num": 1.0},
        feature_hash="abc123",
        feature_availability={"available": ["trend_num"], "unavailable": []},
        prob_up=0.4,
        prob_flat=0.35,
        prob_down=0.25,
        bias_label="CONTEXT_ONLY",
        data_freshness="LIVE",
        is_simulated=False,
        shadow_mode=True,
    )

    for call in (
        lambda: append_forecast_bundle(mem, [sample_fc]),
        lambda: mem.append_outlook_forecasts([sample_fc]),
        lambda: mem.list_unresolved_outlook_forecasts(as_of=datetime.now(IST)),
        lambda: mem.list_outlook_forecasts(),
        lambda: mem.list_resolved_outlook_pairs(),
    ):
        try:
            call()
            assert False, "MemoryStore must refuse Outlook ledger operations"
        except LedgerRequiresPostgresError:
            pass

    ddl_joined = "\n".join(TABLES) + "\n".join(OUTLOOK_APPEND_ONLY_SQL)
    assert "CREATE TABLE IF NOT EXISTS outlook_forecasts" in ddl_joined
    assert "CREATE TABLE IF NOT EXISTS outlook_outcomes" in ddl_joined
    assert "BEFORE UPDATE OR DELETE ON outlook_forecasts" in ddl_joined
    assert "BEFORE TRUNCATE ON outlook_forecasts" in ddl_joined
    assert "BEFORE TRUNCATE ON outlook_outcomes" in ddl_joined
    assert "RAISE EXCEPTION 'outlook_forecasts is append-only" in ddl_joined

    role_ddl = "\n".join(build_restricted_role_sql("outlook_writer", "strong-test-pw"))
    expected_grant = (
        "GRANT SELECT, INSERT ON TABLE outlook_forecasts, outlook_outcomes TO outlook_writer"
    )
    assert expected_grant in role_ddl
    assert "UPDATE" not in role_ddl and "DELETE" not in role_ddl and "TRUNCATE" not in role_ddl
    try:
        build_restricted_role_sql("outlook_writer", "change_me")
        assert False, "Must refuse default change_me password"
    except ValueError:
        pass

    # Verify parameterized Postgres bundle insert via fake PEP-249 connection
    executed: list[tuple[str, tuple]] = []

    class _FakeCursor:
        def __init__(self, start_id: int = 10) -> None:
            self._id = start_id

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, sql, params=()):
            executed.append((sql, params))
            self._id += 1
            return self

        def fetchone(self):
            return {"id": self._id}

    class _FakePgStore:
        kind = "postgres"

        def __init__(self) -> None:
            self.conn = self

        def cursor(self):
            return _FakeCursor()

    ids = append_forecast_bundle(
        _FakePgStore(),
        [
            sample_fc,
            ForecastCreate(
                forecast_group_id=gid,
                instrument_id=None,
                exchange="NSE",
                tradingsymbol="NIFTY 50",
                horizon="next_session",
                forecast_type="direction",
                model_name="climatology",
                model_role="baseline",
                decision_time=sample_fc.decision_time,
                target_time=sample_fc.target_time,
                model_version="clim-v1",
                feature_snapshot={"train_n": 60},
                feature_hash="abc123",
                feature_availability={},
                prob_up=0.35,
                prob_flat=0.35,
                prob_down=0.30,
                bias_label="UP",
                data_freshness="LIVE",
                is_simulated=False,
                shadow_mode=True,
            ),
        ],
    )
    assert len(ids) == 2
    assert len(executed) == 2
    assert "INSERT INTO outlook_forecasts" in executed[0][0]


def test_stage3_gating_rules_and_context_only_redaction():
    """Verify EVENT_RISK, CONFLICTING, STALE, SIMULATED gates and hidden probabilities."""
    from outlook.gating import evaluate_outlook_gates
    from outlook.model import MoveRange, OutlookPrediction

    cfg = load_outlook_config(ROOT / "config" / "outlook.yaml")
    cal = load_events_calendar(ROOT / "config" / "events.yaml")
    bars = _make_daily_bars(80)

    # Normal snapshot on non-event day
    snap = build_features(
        exchange="NSE",
        tradingsymbol="NIFTY 50",
        horizon="next_session",
        as_of=bars[-1].open_time.replace(hour=15, minute=35),
        bars=bars,
        calendar=cal,
    )
    bull_pred = OutlookPrediction(
        probs={"UP": 0.55, "FLAT": 0.25, "DOWN": 0.20},
        prob_intervals={"UP": (0.45, 0.65), "FLAT": (0.15, 0.35), "DOWN": (0.12, 0.28)},
        bias_label="UP",
        expected_range=MoveRange("bullish", 50, -0.8, 0.2, 1.0, 1.0, 21800.0, 22200.0),
        model_version="test-v2",
        active_features=("trend_num",),
        active_missing_ratio=0.0,
        top_drivers=(),
    )

    # 1. Context-only when NO_PROVEN_EDGE even if non-simulated & live
    ok_gate = evaluate_outlook_gates(
        horizon="next_session",
        snapshot=snap,
        prediction=bull_pred,
        data_freshness="LIVE",
        outlook_config=cfg,
        edge_status="NO_PROVEN_EDGE",
        train_bar_count=65,
    )
    assert ok_gate.direction_mode == "CONTEXT_ONLY"
    assert ok_gate.show_probabilities is False
    assert ok_gate.effective_bias == "CONTEXT_ONLY"
    assert ok_gate.is_no_call is False

    # 2. STALE gate
    stale_gate = evaluate_outlook_gates(
        horizon="intraday",
        snapshot=snap,
        prediction=bull_pred,
        data_freshness="STALE",
        outlook_config=cfg,
        train_bar_count=200,
    )
    assert stale_gate.is_no_call and stale_gate.gating_flags["STALE"]

    # 3. SIMULATED gate
    sim_gate = evaluate_outlook_gates(
        horizon="next_session",
        snapshot=snap,
        prediction=bull_pred,
        data_freshness="SIMULATED",
        outlook_config=cfg,
        train_bar_count=65,
    )
    assert sim_gate.is_no_call and sim_gate.is_simulated and sim_gate.gating_flags["SIMULATED"]

    # 4. CONFLICTING gate (bullish model vs bearish news tilt)
    conflict_gate = evaluate_outlook_gates(
        horizon="next_session",
        snapshot=snap,
        prediction=bull_pred,
        data_freshness="LIVE",
        outlook_config=cfg,
        train_bar_count=65,
        news_tilt=-0.60,
    )
    assert conflict_gate.is_no_call and conflict_gate.gating_flags["CONFLICTING"]

    # 5. EVENT_RISK gate on RBI MPC Dec 4, 2026
    rbi_snap = build_features(
        exchange="NSE",
        tradingsymbol="NIFTY 50",
        horizon="pre_market",
        as_of=datetime(2026, 12, 4, 8, 45, tzinfo=IST),
        bars=bars,
        calendar=cal,
    )
    evt_gate = evaluate_outlook_gates(
        horizon="pre_market",
        snapshot=rbi_snap,
        prediction=bull_pred,
        data_freshness="LIVE",
        outlook_config=cfg,
        train_bar_count=65,
    )
    assert evt_gate.is_no_call and evt_gate.gating_flags["EVENT_RISK"]


def test_stage3_outcome_resolver_scorecard_and_ist_scheduler():
    """Verify candle resolution, matched-group scorecard, and IST scheduler slots."""
    from market.holidays import load_calendar
    from outlook.ledger import ForecastRecord, OutcomeRecord
    from outlook.resolver import resolve_forecast_against_bars
    from outlook.scorecard import compute_scorecard_from_pairs
    from outlook.service import OutlookSchedulerState, run_worker_outlook_cycle

    dec_dt = datetime(2026, 11, 26, 15, 35, tzinfo=IST)
    tgt_dt = datetime(2026, 11, 27, 15, 30, tzinfo=IST)
    bars = [
        Bar(
            datetime(2026, 11, 26, 9, 15, tzinfo=IST),
            Decimal("25000"),
            Decimal("25100"),
            Decimal("24950"),
            Decimal("25000"),
            Decimal("1000"),
            False,
            source="kite",
        ),
        Bar(
            datetime(2026, 11, 27, 9, 15, tzinfo=IST),
            Decimal("25050"),
            Decimal("25300"),
            Decimal("25020"),
            Decimal("25250"),
            Decimal("1200"),
            False,
            source="kite",
        ),
    ]
    fc_shadow = ForecastRecord(
        id=1,
        forecast_group_id="00000000-0000-0000-0000-000000000001",
        created_at_utc=dec_dt,
        instrument_id=1,
        exchange="NSE",
        tradingsymbol="NIFTY 50",
        horizon="next_session",
        forecast_type="direction",
        model_name="multinomial_logistic",
        model_role="shadow",
        decision_time=dec_dt,
        target_time=tgt_dt,
        model_version="v2",
        feature_snapshot={},
        feature_hash="h",
        feature_availability={},
        prob_up=0.50,
        prob_flat=0.30,
        prob_down=0.20,
        prob_intervals=None,
        expected_range_pct=None,
        vol_pred_abs_pct=None,
        vol_pred_hl_pct=None,
        news_tilt_snapshot={},
        gating_flags={},
        bias_label="CONTEXT_ONLY",
        no_call_reason=None,
        data_freshness="LIVE",
        is_simulated=False,
        shadow_mode=True,
    )

    # Not yet due -> None
    assert (
        resolve_forecast_against_bars(fc_shadow, bars, as_of=tgt_dt - timedelta(minutes=1))
        is None
    )
    # Due -> resolves +1.0% UP
    out = resolve_forecast_against_bars(fc_shadow, bars, as_of=tgt_dt)
    assert out is not None
    assert out.realised_class == "UP"
    assert abs(out.realised_return_pct - 1.0) < 1e-4
    assert abs(out.realised_hl_range_pct - 1.12) < 1e-4

    # Scorecard across matched (shadow, climatology, smoothed_persistence) group
    pairs = []
    for m_name, m_role, probs in (
        ("multinomial_logistic", "shadow", (0.50, 0.30, 0.20)),
        ("climatology", "baseline", (0.35, 0.35, 0.30)),
        ("smoothed_persistence", "baseline", (0.60, 0.20, 0.20)),
    ):
        rec = ForecastRecord(
            **{
                **fc_shadow.__dict__,
                "id": len(pairs) + 1,
                "model_name": m_name,
                "model_role": m_role,
                "prob_up": probs[0],
                "prob_flat": probs[1],
                "prob_down": probs[2],
            }
        )
        o_rec = OutcomeRecord(
            forecast_id=rec.id,
            resolved_at=tgt_dt,
            entry_price=25000.0,
            exit_price=25250.0,
            high_price=25300.0,
            low_price=25020.0,
            realised_return_pct=1.0,
            realised_class="UP",
            realised_abs_return_pct=1.0,
            realised_hl_range_pct=1.12,
            source="kite",
            is_simulated=False,
        )
        pairs.append((rec, o_rec))

    sc = compute_scorecard_from_pairs(pairs, min_edge_n=100, simulated_excluded_count=2)
    assert sc.resolved_n == 1
    assert sc.simulated_excluded_count == 2
    assert sc.edge_status == "NO_PROVEN_EDGE"
    assert sc.model_metrics is not None and sc.climatology_metrics is not None
    assert sc.persistence_metrics is not None

    # IST scheduler test (MemoryStore cleanly skips Postgres ledger without crashing)
    from app.store import MemoryStore

    class _DummyProvider:
        name = "simulated"

    sched = OutlookSchedulerState()
    cal_sess = load_calendar(ROOT / "config" / "market_holidays.yaml")
    r_pre = run_worker_outlook_cycle(
        store=MemoryStore(),
        provider=_DummyProvider(),
        now=datetime(2026, 11, 27, 8, 45, tzinfo=IST),
        session_calendar=cal_sess,
        scheduler_state=sched,
    )
    assert r_pre["horizons_due"] == ["pre_market"]
    r_pre_dup = run_worker_outlook_cycle(
        store=MemoryStore(),
        provider=_DummyProvider(),
        now=datetime(2026, 11, 27, 8, 55, tzinfo=IST),
        session_calendar=cal_sess,
        scheduler_state=sched,
    )
    assert r_pre_dup["horizons_due"] == []
    r_intraday = run_worker_outlook_cycle(
        store=MemoryStore(),
        provider=_DummyProvider(),
        now=datetime(2026, 11, 27, 10, 15, tzinfo=IST),
        session_calendar=cal_sess,
        scheduler_state=sched,
    )
    assert r_intraday["horizons_due"] == ["intraday"]


def test_stage3_api_outlook_endpoints_strip_probs_on_main_route(tmp_path):
    """Verify /api/outlook/latest hides probs while /api/outlook/diagnostics exposes shadow."""
    from app.config import Settings
    from app.main import create_app
    from app.store import MemoryStore
    from fastapi.testclient import TestClient

    frozen_now = datetime(2026, 11, 27, 11, 0, tzinfo=IST)
    settings = Settings(
        app_env="development",
        data_provider="simulated",
        holidays_path=ROOT / "config" / "market_holidays.yaml",
        costs_path=ROOT / "config" / "costs.yaml",
        kite_token_file=str(tmp_path / "tok.json"),
    )
    app = create_app(settings=settings, store=MemoryStore(), clock=lambda: frozen_now)
    with TestClient(app) as client:
        r_latest = client.get("/api/outlook/latest?exchange=NSE&tradingsymbol=NIFTY+50")
        assert r_latest.status_code == 200
        body = r_latest.json()
        assert body["direction_mode"] == "CONTEXT_ONLY"
        assert body["edge_status"] == "NO_PROVEN_EDGE"
        assert body["show_probabilities"] is False
        assert body["probs"] is None
        assert body["prob_intervals"] is None
        assert body["volatility_context"]["expected_range_source"] == "raw_trailing_atr"
        assert body["volatility_context"]["atr_hl_scale"] == 1.0
        assert body["volatility_context"]["har_shadow_only"] is True
        assert body["volatility_context"]["india_vix_reference"]["status"] == "UNAVAILABLE"
        assert "shadow_volatility_model" not in body
        assert body["ledger_status"] == "UNAVAILABLE_REQUIRES_POSTGRES"

        r_refresh = client.post("/api/outlook/refresh?exchange=NSE&tradingsymbol=NIFTY+50")
        assert r_refresh.status_code == 200
        assert r_refresh.json()["ledger_persisted"] is False
        assert r_refresh.json()["probs"] is None

        r_diag = client.get("/api/outlook/diagnostics?exchange=NSE&tradingsymbol=NIFTY+50")
        assert r_diag.status_code == 200
        diag = r_diag.json()
        assert "shadow_direction_model" in diag
        assert "shadow_volatility_model" in diag
        assert "climatology" in diag["baselines"]
        assert "smoothed_persistence" in diag["baselines"]

        r_score = client.get("/api/outlook/scorecard")
        assert r_score.status_code == 200
        assert r_score.json()["status"] == "UNAVAILABLE_REQUIRES_POSTGRES"


def test_setup_engine_never_wires_outlook_filter():
    """Verify outlook_filter_enabled stays false and setups/engine.py stays uncoupled."""
    cfg = load_outlook_config(ROOT / "config" / "outlook.yaml")
    assert cfg.gating.outlook_filter_enabled is False
    assert cfg.volatility.expected_range_source == "raw_trailing_atr"
    assert cfg.volatility.apply_atr_calibration is False
    assert cfg.volatility.har_shadow_only is True

    engine_src = (ROOT / "backend" / "setups" / "engine.py").read_text(encoding="utf-8")
    assert "outlook" not in engine_src.lower()


def test_schema_migrate_optional_timescaledb_and_restricted_ledger_role():
    """Verify plain PostgreSQL 16 fallback in migrate() and restricted ledger_conn isolation."""
    from app.schema import migrate
    from app.store import PostgresStore
    from outlook.ledger import (
        ForecastCreate,
        LedgerRequiresPostgresError,
        append_forecast_bundle,
        new_forecast_group_id,
    )

    class _FakeExecRes:
        def __init__(self, row=None) -> None:
            self._row = row

        def fetchone(self):
            return self._row

    class _FakeDbConn:
        def __init__(self, *, has_timescale: bool) -> None:
            self.has_timescale = has_timescale
            self.sqls: list[str] = []

        def execute(self, sql, params=()):
            self.sqls.append(sql)
            if "pg_available_extensions" in sql:
                return _FakeExecRes({"1": 1} if self.has_timescale else None)
            if "pg_type" in sql or "hypertables" in sql:
                return _FakeExecRes({"1": 1})
            if "INSERT INTO" in sql:
                return _FakeExecRes({"id": 1})
            return _FakeExecRes(None)

        def cursor(self):
            outer = self

            class _Cur:
                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    return False

                def execute(self, sql, params=()):
                    outer.sqls.append(sql)
                    return self

                def fetchone(self):
                    return {"id": 99}

            return _Cur()

    plain_conn = _FakeDbConn(has_timescale=False)
    assert migrate(plain_conn) is False
    joined_plain = "\n".join(plain_conn.sqls)
    assert "CREATE EXTENSION IF NOT EXISTS timescaledb" not in joined_plain
    assert "create_hypertable" not in joined_plain
    assert "ix_candles_inst_tf_open_desc" in joined_plain
    assert "BEFORE TRUNCATE ON outlook_forecasts" in joined_plain

    ts_conn = _FakeDbConn(has_timescale=True)
    assert migrate(ts_conn) is True
    joined_ts = "\n".join(ts_conn.sqls)
    assert "CREATE EXTENSION IF NOT EXISTS timescaledb" in joined_ts
    assert "add_compression_policy" in joined_ts

    # PostgresStore without restricted ledger_conn MUST refuse ledger writes (fail closed)
    owner_only = PostgresStore.__new__(PostgresStore)
    owner_only.conn = plain_conn
    owner_only.ledger_conn = None
    owner_only.ledger_role = None
    owner_only.ledger_conn_error = "Refused table-owner role"

    sample = ForecastCreate(
        forecast_group_id=new_forecast_group_id(),
        instrument_id=None,
        exchange="NSE",
        tradingsymbol="NIFTY 50",
        horizon="next_session",
        forecast_type="direction",
        model_name="multinomial_logistic",
        model_role="shadow",
        decision_time=datetime(2026, 11, 27, 15, 35, tzinfo=IST),
        target_time=datetime(2026, 11, 30, 15, 30, tzinfo=IST),
        model_version="v2",
        feature_snapshot={},
        feature_hash="h",
        feature_availability={},
        prob_up=0.4,
        prob_flat=0.3,
        prob_down=0.3,
        bias_label="CONTEXT_ONLY",
        data_freshness="LIVE",
        is_simulated=False,
        shadow_mode=True,
    )
    try:
        append_forecast_bundle(owner_only, [sample])
        assert False, "Owner-only PostgresStore must be refused"
    except LedgerRequiresPostgresError:
        pass

    writer_conn = _FakeDbConn(has_timescale=False)
    writer_store = PostgresStore.__new__(PostgresStore)
    writer_store.conn = plain_conn
    writer_store.ledger_conn = writer_conn
    writer_store.ledger_role = "outlook_writer"
    writer_store.ledger_conn_error = None
    owner_before = len(plain_conn.sqls)
    ids = append_forecast_bundle(writer_store, [sample])
    assert ids == [99]
    assert len(plain_conn.sqls) == owner_before  # ZERO ledger SQL sent to owner conn
    assert any("INSERT INTO outlook_forecasts" in s for s in writer_conn.sqls)


def test_api_india_vix_reference_live_vs_stale_and_simulated(tmp_path):
    """Expose calibrated VIX-implied move ONLY when provider supplies India VIX LIVE."""
    from app.config import Settings
    from app.main import active_subscriptions, create_app
    from app.store import MemoryStore
    from fastapi.testclient import TestClient
    from providers.base import InstrumentRecord, ProviderStatus, QuoteRecord
    from providers.kite.provider import KiteProvider
    from providers.simulated.provider import SimulatedProvider

    assert KiteProvider("", "", None, None).volatility_index_symbol() == ("NSE", "INDIA VIX")
    assert SimulatedProvider().volatility_index_symbol() is None

    frozen_now = datetime(2026, 11, 27, 11, 0, tzinfo=IST)
    daily_bars = _make_daily_bars(
        100, start=datetime(2026, 7, 1, 9, 15, tzinfo=IST)
    )
    live_bars = [
        Bar(
            open_time=b.open_time,
            open=b.open,
            high=b.high,
            low=b.low,
            close=b.close,
            volume=b.volume,
            is_gap=False,
            source="custom_broker",
        )
        for b in daily_bars
    ]
    vix_bars = [
        Bar(
            open_time=b.open_time,
            open=Decimal("14.0"),
            high=Decimal("14.8"),
            low=Decimal("13.6"),
            close=Decimal("14.2"),
            volume=None,
            is_gap=False,
            source="custom_broker",
        )
        for b in daily_bars
    ]

    class _CustomVixProvider:
        name = "custom_broker"

        def volatility_index_symbol(self):
            return ("IDX", "CUSTOM_VIX")

        def status(self):
            return ProviderStatus(provider="custom_broker", connected=True, message="ok")

        def can_stream(self):
            return False

        def instruments(self):
            return []

        def quotes(self, pairs):
            return {}

        def historical(self, *args, **kwargs):
            return []

    store = MemoryStore()
    store.upsert_instruments(
        [
            InstrumentRecord(
                "NSE",
                "NIFTY 50",
                "NIFTY 50",
                256265,
                None,
                "INDEX",
                "INDICES",
                Decimal("0.05"),
                1,
            ),
            InstrumentRecord(
                "IDX",
                "CUSTOM_VIX",
                "India VIX",
                999001,
                None,
                "INDEX",
                "INDICES",
                Decimal("0.05"),
                1,
            ),
        ]
    )
    prov = _CustomVixProvider()
    assert 999001 in active_subscriptions(store, prov)
    assert 999001 not in active_subscriptions(store, SimulatedProvider())
    nifty_id = store.get("NSE", "NIFTY 50").id
    vix_id = store.get("IDX", "CUSTOM_VIX").id
    store.save_candles(nifty_id, "1d", live_bars)
    store.save_candles(vix_id, "1d", vix_bars)

    settings = Settings(
        app_env="development",
        data_provider="kite",
        holidays_path=ROOT / "config" / "market_holidays.yaml",
        costs_path=ROOT / "config" / "costs.yaml",
        kite_token_file=str(tmp_path / "tok.json"),
    )
    app = create_app(
        settings=settings,
        store=store,
        provider=prov,
        clock=lambda: frozen_now,
    )
    with TestClient(app) as client:
        # Live custom-provider VIX quote (within stale_index_seconds)
        app.state.live_quotes[("IDX", "CUSTOM_VIX")] = QuoteRecord(
            exchange="IDX",
            tradingsymbol="CUSTOM_VIX",
            instrument_token=999001,
            last_price=Decimal("15.10"),
            open=Decimal("14.90"),
            high=Decimal("15.40"),
            low=Decimal("14.70"),
            prev_close=Decimal("14.80"),
            volume=None,
            source="custom_broker",
            exchange_timestamp=frozen_now - timedelta(seconds=2),
            received_at=frozen_now - timedelta(seconds=2),
        )
        r_live = client.get("/api/outlook/latest?exchange=NSE&tradingsymbol=NIFTY+50")
        assert r_live.status_code == 200
        vix_ref = r_live.json()["volatility_context"]["india_vix_reference"]
        assert vix_ref["status"] == "LIVE"
        assert vix_ref["vix_spot"] == 15.1
        assert vix_ref["calibration_basis"] == "historical_vix_bars"
        assert vix_ref["implied_abs_ret_pct"] > 0
        assert vix_ref["implied_hl_range_pct"] > 0

        # Stale India VIX quote (> stale_index_seconds) MUST fall back to UNAVAILABLE
        app.state.live_quotes[("IDX", "CUSTOM_VIX")] = QuoteRecord(
            exchange="IDX",
            tradingsymbol="CUSTOM_VIX",
            instrument_token=999001,
            last_price=Decimal("15.10"),
            open=Decimal("14.90"),
            high=Decimal("15.40"),
            low=Decimal("14.70"),
            prev_close=Decimal("14.80"),
            volume=None,
            source="custom_broker",
            exchange_timestamp=frozen_now - timedelta(seconds=20),
            received_at=frozen_now - timedelta(seconds=20),
        )
        r_stale = client.get("/api/outlook/latest?exchange=NSE&tradingsymbol=NIFTY+50")
        assert r_stale.status_code == 200
        vix_stale = r_stale.json()["volatility_context"]["india_vix_reference"]
        assert vix_stale["status"] == "UNAVAILABLE"
        assert vix_stale["vix_spot"] is None
        assert vix_stale["implied_hl_range_pct"] is None


def test_open_store_connects_as_restricted_role_not_owner(monkeypatch, tmp_path):
    """Verify _open_store provisions outlook_writer ledger_conn and refuses owner role."""
    import sys
    import types

    from app.config import Settings
    from app.main import _open_store
    from app.store import PostgresStore

    class _Res:
        def __init__(self, row=None, rows=None) -> None:
            self._row = row
            self._rows = rows or []

        def fetchone(self):
            return self._row

        def fetchall(self):
            return self._rows

    class _FakePsycopgConn:
        def __init__(
            self,
            role_name: str,
            *,
            is_super: bool = False,
            forbidden_grants: list[dict] | None = None,
        ) -> None:
            self.role_name = role_name
            self.is_super = is_super
            self.forbidden_grants = forbidden_grants or []
            self.closed = False

        def execute(self, sql, params=()):
            if "pg_roles" in sql and "current_user" in sql:
                return _Res(
                    row={
                        "role_name": self.role_name,
                        "is_super": self.is_super,
                        "can_createdb": False,
                        "can_createrole": False,
                    }
                )
            if "role_table_grants" in sql:
                return _Res(rows=self.forbidden_grants)
            if "current_user" in sql:
                return _Res(row={"role_name": self.role_name})
            if "FROM watchlists" in sql:
                wl = {"id": 1, "name": "Default"}
                return _Res(row=wl, rows=[wl])
            if "pg_available_extensions" in sql:
                return _Res(row=None)
            if "pg_type" in sql or "hypertables" in sql:
                return _Res(row={"1": 1})
            return _Res(row=None, rows=[])

        def close(self) -> None:
            self.closed = True

    def _build_fake_psycopg(
        *,
        ledger_returns_role: str,
        is_super: bool = False,
        forbidden_grants: list[dict] | None = None,
    ) -> types.ModuleType:
        mod = types.ModuleType("psycopg")
        rows_mod = types.ModuleType("psycopg.rows")
        rows_mod.dict_row = object()
        mod.rows = rows_mod
        mod.Error = Exception

        def _connect(dsn, **kwargs):
            if "outlook_writer" in dsn:
                return _FakePsycopgConn(
                    ledger_returns_role,
                    is_super=is_super,
                    forbidden_grants=forbidden_grants,
                )
            return _FakePsycopgConn("trader")

        mod.connect = _connect
        return mod

    missing_url_settings = Settings(
        app_env="development",
        data_provider="simulated",
        database_url="postgresql://trader:strongpass1@localhost:5432/market",
        outlook_ledger_role="outlook_writer",
        outlook_app_password="strongwriterpass1",
        outlook_ledger_database_url="",
        holidays_path=ROOT / "config" / "market_holidays.yaml",
        costs_path=ROOT / "config" / "costs.yaml",
        kite_token_file=str(tmp_path / "tok.json"),
    )
    try:
        _open_store(missing_url_settings)
        assert False, "Startup MUST fail clearly when OUTLOOK_LEDGER_DATABASE_URL is missing"
    except RuntimeError as exc:
        assert "OUTLOOK_LEDGER_DATABASE_URL is missing" in str(exc)

    base_settings = missing_url_settings.model_copy(
        update={
            "outlook_ledger_database_url": (
                "postgresql://outlook_writer:strongwriterpass1@localhost:5432/market"
            )
        }
    )

    fake_ok = _build_fake_psycopg(ledger_returns_role="outlook_writer")
    monkeypatch.setitem(sys.modules, "psycopg", fake_ok)
    monkeypatch.setitem(sys.modules, "psycopg.rows", fake_ok.rows)
    store_ok, err = _open_store(base_settings)
    assert err is None
    assert isinstance(store_ok, PostgresStore)
    assert store_ok.ledger_role == "outlook_writer"
    assert store_ok.ledger_conn is not None
    assert store_ok.ledger_conn is not store_ok.conn
    store_ok.close()

    # If live DSN authenticates as owner 'trader', startup MUST fail loudly
    fake_bad = _build_fake_psycopg(ledger_returns_role="trader")
    monkeypatch.setitem(sys.modules, "psycopg", fake_bad)
    monkeypatch.setitem(sys.modules, "psycopg.rows", fake_bad.rows)
    try:
        _open_store(base_settings)
        assert False, "Startup must fail if OUTLOOK_LEDGER_DATABASE_URL connects as table owner"
    except RuntimeError as exc:
        assert "expected restricted role" in str(exc)

    # If restricted role has SUPERUSER or UPDATE privilege, startup MUST fail loudly
    fake_priv = _build_fake_psycopg(ledger_returns_role="outlook_writer", is_super=True)
    monkeypatch.setitem(sys.modules, "psycopg", fake_priv)
    monkeypatch.setitem(sys.modules, "psycopg.rows", fake_priv.rows)
    try:
        _open_store(base_settings)
        assert False, "Startup must reject privileged outlook_writer"
    except RuntimeError as exc:
        assert "owner credentials are for migrations only" in str(exc)

    fake_grant = _build_fake_psycopg(
        ledger_returns_role="outlook_writer",
        forbidden_grants=[{"table_name": "outlook_forecasts", "privilege_type": "UPDATE"}],
    )
    monkeypatch.setitem(sys.modules, "psycopg", fake_grant)
    monkeypatch.setitem(sys.modules, "psycopg.rows", fake_grant.rows)
    try:
        _open_store(base_settings)
        assert False, "Startup must reject outlook_writer holding UPDATE privilege"
    except RuntimeError as exc:
        assert "forbidden_grants=1" in str(exc)

    # Verify throwaway verify DB helper targets market_verify (never market)
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "verify_outlook_postgres", ROOT / "scripts" / "verify_outlook_postgres.py"
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    ctrl_dsn, ver_owner, ver_ledger = mod.throwaway_verify_dsns(
        "postgresql://trader:pw1@localhost:5432/market",
        "postgresql://outlook_writer:pw2@localhost:5432/market",
    )
    assert ctrl_dsn.endswith("/postgres")
    assert ver_owner.endswith("/market_verify")
    assert ver_ledger.endswith("/market_verify")


def test_resolver_handles_utc_returned_midnight_ist_daily_bars():
    """Verify Postgres UTC-returned midnight-IST candles match IST trading dates cleanly."""
    from datetime import UTC

    from outlook.ledger import ForecastRecord
    from outlook.resolver import resolve_forecast_against_bars

    dec_utc = datetime(2026, 11, 27, 15, 35, tzinfo=IST).astimezone(UTC)
    tgt_utc = datetime(2026, 11, 30, 15, 30, tzinfo=IST).astimezone(UTC)
    # 00:00 IST on Nov 27 & Nov 30 stored in UTC become 18:30 UTC of Nov 26 & Nov 29!
    entry_utc = datetime(2026, 11, 27, 0, 0, tzinfo=IST).astimezone(UTC)
    target_utc = datetime(2026, 11, 30, 0, 0, tzinfo=IST).astimezone(UTC)

    fc = ForecastRecord(
        id=1,
        forecast_group_id="g1",
        created_at_utc=dec_utc,
        instrument_id=1,
        exchange="NSE",
        tradingsymbol="NIFTY 50",
        horizon="next_session",
        forecast_type="direction",
        model_name="multinomial_logistic",
        model_role="shadow",
        decision_time=dec_utc,
        target_time=tgt_utc,
        model_version="v2",
        feature_snapshot={},
        feature_hash="h",
        feature_availability={},
        prob_up=0.4,
        prob_flat=0.3,
        prob_down=0.3,
        prob_intervals=None,
        expected_range_pct=None,
        vol_pred_abs_pct=None,
        vol_pred_hl_pct=None,
        news_tilt_snapshot={},
        gating_flags={},
        bias_label="CONTEXT_ONLY",
        no_call_reason=None,
        data_freshness="LIVE",
        is_simulated=False,
        shadow_mode=True,
    )
    bars = [
        Bar(entry_utc, Decimal("25000"), Decimal("25100"), Decimal("24950"), Decimal("25050"),
            None, False, source="kite"),
        Bar(target_utc, Decimal("25060"), Decimal("25220"), Decimal("25010"), Decimal("25200"),
            None, False, source="kite"),
    ]
    out = resolve_forecast_against_bars(fc, bars, as_of=tgt_utc + timedelta(minutes=5))
    assert out is not None
    assert out.entry_price == 25050.0
    assert out.exit_price == 25200.0
    assert out.realised_class == "UP"


def test_stage4_to_6_news_tilt_exclusions_isolation_and_outlook_explain():
    """Verify cluster dedupe, RUMOUR/stale exclusion, zero probability/setup leak, and Stage 6."""
    import inspect
    from datetime import UTC

    from app.config import Settings
    from app.main import create_app
    from app.store import MemoryStore
    from fastapi.testclient import TestClient
    from market.holidays import load_calendar
    from news.ingest import NewsItemRecord, compute_content_hash
    from outlook.news_layer import compute_news_tilt_snapshot, evaluate_news_incremental_value
    from outlook.service import evaluate_and_log_instrument
    from providers.factory import build_provider
    from risk.costs import load_cost_schedule
    from risk.lockout import DailyRiskState
    from setups.engine import RiskConfigData, evaluate_setup

    now = datetime(2026, 11, 29, 10, 0, tzinfo=IST)
    now_utc = now.astimezone(UTC)
    cfg = load_outlook_config(ROOT / "config" / "outlook.yaml")
    cal = load_events_calendar(ROOT / "config" / "events.yaml")
    sess_cal = load_calendar(ROOT / "config" / "market_holidays.yaml")

    # 1. Two syndicated feeds cover same RBI surplus decision + 1 rumour + 1 stale item
    it1 = NewsItemRecord(
        source="RBI Press Releases",
        source_tier="official",
        classification="FACT",
        url="https://rbi.org.in/pr/1",
        title="RBI announces liquidity surplus measure and repo rate cut",
        body="Official release.",
        published_at=now_utc - timedelta(hours=1),
        fetched_at=now_utc,
        content_hash=compute_content_hash("RBI announces liquidity surplus cut", None),
    )
    it_dup = NewsItemRecord(
        source="PIB India",
        source_tier="official",
        classification="FACT",
        url="https://pib.gov.in/pr/1",
        title="RBI announces liquidity surplus measure and repo rate cut",
        body="Official release.",
        published_at=now_utc - timedelta(hours=1, minutes=5),
        fetched_at=now_utc,
        content_hash=compute_content_hash("RBI announces liquidity surplus cut dup", None),
    )
    it_rumour = NewsItemRecord(
        source="Unverified Blog",
        source_tier="social_unverified",
        classification="RUMOUR",
        url="https://blog.example/rumour",
        title="Rumour of emergency hike overnight",
        body=None,
        published_at=now_utc - timedelta(minutes=30),
        fetched_at=now_utc,
        content_hash=compute_content_hash("Rumour of emergency hike overnight", None),
    )
    it_stale = NewsItemRecord(
        source="RBI Press Releases",
        source_tier="official",
        classification="FACT",
        url="https://rbi.org.in/pr/old",
        title="Old policy review penalty miss",
        body=None,
        published_at=now_utc - timedelta(hours=60),
        fetched_at=now_utc,
        content_hash=compute_content_hash("Old policy review penalty miss", None),
    )
    tilt_snap = compute_news_tilt_snapshot(
        news_records=[it1, it_dup, it_rumour, it_stale],
        intelligence_by_hash={},
        news_config=cfg.news,
        horizon="next_session",
        target_symbol="NIFTY 50",
        now=now_utc,
        stale_after_hours=24,
    )
    assert tilt_snap["cluster_count"] == 1
    assert tilt_snap["rumour_excluded_count"] == 1
    assert tilt_snap["stale_excluded_count"] == 1
    assert tilt_snap["in_probability"] is False
    assert -1.0 <= tilt_snap["tilt"] <= 1.0
    assert tilt_snap["tilt"] > 0.0

    # Paired incremental test requires N >= min_paired_test_n before any promotion
    paired = evaluate_news_incremental_value(
        baseline_loglosses=[1.0] * 20,
        news_augmented_loglosses=[0.8] * 20,
        min_paired_test_n=100,
    )
    assert paired["status"] == "PROVISIONAL"
    assert paired["proven_incremental_edge"] is False

    # 2. News tilt NEVER alters shadow model probabilities or setup engine output
    bars = _make_daily_bars(80)
    res_pos = evaluate_and_log_instrument(
        store=None,
        exchange="NSE",
        tradingsymbol="NIFTY 50",
        horizon="next_session",
        now=now,
        bars=bars,
        nifty_bars=None,
        bank_bars=None,
        data_freshness="LIVE",
        outlook_config=cfg,
        events_calendar=cal,
        session_calendar=sess_cal,
        news_tilt=0.95,
        persist=False,
    )
    res_neg = evaluate_and_log_instrument(
        store=None,
        exchange="NSE",
        tradingsymbol="NIFTY 50",
        horizon="next_session",
        now=now,
        bars=bars,
        nifty_bars=None,
        bank_bars=None,
        data_freshness="LIVE",
        outlook_config=cfg,
        events_calendar=cal,
        session_calendar=sess_cal,
        news_tilt=-0.95,
        persist=False,
    )
    assert res_pos["diagnostics"]["shadow_direction_model"]["probs"] == (
        res_neg["diagnostics"]["shadow_direction_model"]["probs"]
    )
    assert cfg.gating.outlook_filter_enabled is False
    sig_params = set(inspect.signature(evaluate_setup).parameters)
    assert "news_tilt" not in sig_params
    assert "outlook" not in sig_params
    setup_eval = evaluate_setup(
        exchange="NSE",
        tradingsymbol="NIFTY 50",
        bars=bars,
        style="swing",
        setup_type="breakout",
        holding_period="3-10 days",
        lot_size=1,
        freshness="LIVE",
        session_state="OPEN",
        risk_config=RiskConfigData(),
        daily_risk_state=DailyRiskState(session_date=now.date()),
        open_positions_count=0,
        costs=load_cost_schedule(ROOT / "config" / "costs.yaml"),
        now=now,
    )
    assert setup_eval.setup_type == "breakout"

    # 3. API integration: /api/news, /api/outlook/explain, /api/diagnostics/llm
    settings = Settings(
        _env_file=None,
        app_env="development",
        data_provider="simulated",
        app_secret="test-secret",
        llm_provider="mock",
        llm_model="mock-deterministic-v1",
    )
    store = MemoryStore()
    store.save_news_items([it1, it_rumour, it_stale])
    provider = build_provider(settings)
    with TestClient(create_app(settings, store, provider)) as client:
        n_resp = client.get("/api/news")
        assert n_resp.status_code == 200
        ndata = n_resp.json()
        assert len(ndata["active_items"]) == 1
        assert len(ndata["excluded_items"]) == 2
        assert ndata["llm_status"] == "ACTIVE"

        exp_resp = client.post(
            "/api/outlook/explain",
            params={"exchange": "NSE", "tradingsymbol": "NIFTY 50", "horizon": "next_session"},
        )
        assert exp_resp.status_code == 200
        edata = exp_resp.json()
        assert edata["edge_status"] == "NO_PROVEN_EDGE"
        assert edata["direction_mode"] == "CONTEXT_ONLY"
        assert edata["explanation_source"] == "AI"
        assert edata["output"]["drivers"]

        diag_resp = client.get("/api/diagnostics/llm")
        assert diag_resp.status_code == 200
        ddata = diag_resp.json()
        assert ddata["llm_configured"] is True
        assert ddata["today_usage"]
        assert ddata["recent_audit_logs"]
