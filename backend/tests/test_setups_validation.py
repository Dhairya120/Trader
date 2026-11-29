"""Stage E tests: real-data swing validation, block-bootstrap CIs, and rule gating."""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

from app.config import Settings
from app.main import create_app
from app.store import MemoryStore
from backtest.engine import BacktestTrade
from fastapi.testclient import TestClient
from ingest.candles import Bar
from market.session import IST
from providers.factory import build_provider
from risk.costs import load_cost_schedule
from risk.lockout import DailyRiskState
from setups.engine import INTRADAY_SETUPS, SWING_SETUPS, RiskConfigData, evaluate_setup
from setups.validation import (
    block_bootstrap_trade_cis,
    load_setup_validation_report,
)

ROOT = Path(__file__).resolve().parents[2]


def _make_trade(idx: int, pnl: float) -> BacktestTrade:
    ts = datetime(2026, 1, 1, 9, 15, tzinfo=IST) + timedelta(days=idx * 2)
    return BacktestTrade(
        direction="long",
        entry_time=ts,
        exit_time=ts + timedelta(days=1),
        entry_price=Decimal("100"),
        exit_price=Decimal("102"),
        stop_loss=Decimal("98"),
        target=Decimal("104"),
        quantity=10,
        charges_inr=Decimal("5.00"),
        net_pnl_inr=Decimal(f"{pnl:.2f}"),
        regime="bullish",
        exit_reason="target" if pnl > 0 else "stop",
    )


def test_real_research_validation_report_and_intraday_status():
    report = load_setup_validation_report(ROOT / "config" / "setup_validation_report.json")
    assert report is not None
    assert report["summary"]["swing_total"] == len(SWING_SETUPS)
    assert report["summary"]["intraday_not_verified"] == len(INTRADAY_SETUPS)

    swing_by_name = {row["setup_type"]: row for row in report["swing_rules"]}
    for rule in SWING_SETUPS:
        assert rule in swing_by_name
        entry = swing_by_name[rule]
        assert "oos_sample_size" in entry
        assert "oos_max_drawdown_inr" in entry
        assert "oos_net_pnl_after_costs_inr" in entry
        assert "oos_expectancy_ci_95" in entry
        if entry["oos_sample_size"] < 30 or (
            entry["oos_expectancy_ci_95"] is not None
            and entry["oos_expectancy_ci_95"][0] <= 0.0
        ):
            assert entry["status"] == "RULE_DISABLED_UNPROVEN"
            assert entry["enabled"] is False

    for intra in report["intraday_rules"]:
        assert intra["status"] == "NOT VERIFIED"


def test_block_bootstrap_ci_and_rule_disabling_enforcement():
    # Positive edge synthetic series (N=40) produces strictly positive lower CI
    pos_trades = [_make_trade(i, 400.0 if i % 4 != 0 else -120.0) for i in range(40)]
    pos_ci = block_bootstrap_trade_cis(pos_trades, block_size=4, n_resamples=500, seed=7)
    assert pos_ci.sample_size == 40
    assert pos_ci.expectancy_ci_95 is not None and pos_ci.expectancy_ci_95[0] > 0

    # Mixed / negative expectancy series (N=40) includes negative CI
    neg_trades = [_make_trade(i, -200.0 if i % 2 == 0 else 150.0) for i in range(40)]
    neg_ci = block_bootstrap_trade_cis(neg_trades, block_size=4, n_resamples=500, seed=7)
    assert neg_ci.expectancy_ci_95 is not None and neg_ci.expectancy_ci_95[0] <= 0

    costs = load_cost_schedule(ROOT / "config" / "costs.yaml")
    base = datetime(2026, 11, 27, 9, 15, tzinfo=IST)
    bars = [
        Bar(
            open_time=base + timedelta(days=i),
            open=Decimal(str(100 + i)),
            high=Decimal(str(102 + i)),
            low=Decimal(str(99 + i)),
            close=Decimal(str(101 + i)),
            volume=Decimal("100000"),
            is_gap=False,
            source="fixture",
        )
        for i in range(60)
    ]

    # Swing setup disabled by validation report returns NO_TRADE with RULE_DISABLED_UNPROVEN reason
    res_disabled = evaluate_setup(
        exchange="NSE",
        tradingsymbol="NIFTY 50",
        bars=bars,
        style="swing",
        setup_type="trend_continuation",
        holding_period="2-3 days",
        lot_size=1,
        freshness="LIVE",
        session_state="OPEN",
        risk_config=RiskConfigData(),
        daily_risk_state=DailyRiskState(session_date=base.date()),
        open_positions_count=0,
        costs=costs,
        now=datetime(2026, 11, 27, 10, 0, tzinfo=IST),
    )
    assert res_disabled.status == "NO_TRADE"
    assert res_disabled.validation_status == "RULE_DISABLED_UNPROVEN"
    assert "RULE_DISABLED_UNPROVEN" in (res_disabled.no_trade_reason or "")


def test_setup_validation_api_endpoints():
    settings = Settings(
        _env_file=None,
        app_env="development",
        data_provider="simulated",
        app_secret="test-secret",
    )
    store = MemoryStore()
    provider = build_provider(settings)
    with TestClient(create_app(settings, store, provider)) as client:
        val = client.get("/api/setups/validation")
        assert val.status_code == 200
        vbody = val.json()
        assert vbody["status"] == "OK"
        assert len(vbody["swing_rules"]) == len(SWING_SETUPS)
        assert len(vbody["intraday_rules"]) == len(INTRADAY_SETUPS)
        assert all(r["status"] == "NOT VERIFIED" for r in vbody["intraday_rules"])

        ev = client.post(
            "/api/setups/evaluate",
            json={
                "exchange": "NSE",
                "tradingsymbol": "NIFTY 50",
                "style": "swing",
                "setup_type": "sr_breakout",
            },
        )
        assert ev.status_code == 200
        ebody = ev.json()
        assert ebody["status"] == "NO_TRADE"
        assert ebody["validation_status"] == "RULE_DISABLED_UNPROVEN"
        assert "RULE_DISABLED_UNPROVEN" in (ebody["no_trade_reason"] or "")

