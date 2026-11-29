"""Tests for Phase 4 setups/paper/journal and Phase 5 zero-lookahead backtester."""

from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from app.config import Settings
from app.main import create_app
from app.store import MemoryStore
from backtest.adjustments import CorporateActionRecord, adjust_bars
from backtest.engine import run_backtest, run_walk_forward
from backtest.scenarios import compute_scenarios
from fastapi.testclient import TestClient
from ingest.candles import Bar
from market.session import IST
from paper.blotter import close_paper_trade, compute_paper_stats, open_paper_trade
from paper.journal import JournalEntryRecord, compute_journal_analytics
from providers.factory import build_provider
from risk.costs import load_cost_schedule
from risk.lockout import LOCKED_DAILY_LOSS, DailyRiskState
from setups.engine import RiskConfigData, evaluate_setup

COSTS_PATH = Path(__file__).resolve().parents[2] / "config" / "costs.yaml"


def _bar(ts: datetime, o: float, h: float, lo: float, c: float, v: float = 10000.0) -> Bar:
    return Bar(
        open_time=ts,
        open=Decimal(str(o)),
        high=Decimal(str(h)),
        low=Decimal(str(lo)),
        close=Decimal(str(c)),
        volume=Decimal(str(v)),
        is_gap=False,
        source="fixture",
    )


def test_setup_returns_no_trade_on_lockout_and_non_live():
    costs = load_cost_schedule(COSTS_PATH)
    cfg = RiskConfigData()
    base = datetime(2026, 11, 27, 9, 15, tzinfo=IST)
    bars = [
        _bar(base + timedelta(minutes=5 * i), 100 + i, 102 + i, 99 + i, 101 + i)
        for i in range(40)
    ]

    locked = evaluate_setup(
        exchange="NSE",
        tradingsymbol="INFY",
        bars=bars,
        style="intraday",
        setup_type="sr_breakout",
        holding_period=None,
        lot_size=1,
        freshness="LIVE",
        session_state="OPEN",
        risk_config=cfg,
        daily_risk_state=DailyRiskState(session_date=base.date(), state=LOCKED_DAILY_LOSS),
        open_positions_count=0,
        costs=costs,
        now=base + timedelta(hours=2),
    )
    assert locked.status == "locked_daily_loss"
    assert locked.quantity is None

    sim = evaluate_setup(
        exchange="NSE",
        tradingsymbol="INFY",
        bars=bars,
        style="intraday",
        setup_type="sr_breakout",
        holding_period=None,
        lot_size=1,
        freshness="SIMULATED",
        session_state="OPEN",
        risk_config=cfg,
        daily_risk_state=DailyRiskState(session_date=base.date()),
        open_positions_count=0,
        costs=costs,
        now=base + timedelta(hours=2),
    )
    assert sim.status == "NO_TRADE"
    assert "not LIVE" in (sim.no_trade_reason or "")


def test_paper_trading_trusted_gate_and_journal_analytics():
    costs = load_cost_schedule(COSTS_PATH)
    cfg = RiskConfigData()
    day = date(2026, 11, 27)
    now = datetime(2026, 11, 27, 11, 0, tzinfo=IST)
    state = DailyRiskState(session_date=day)

    trade = open_paper_trade(
        trade_id=1,
        setup_id=None,
        instrument_id=1,
        exchange="NSE",
        tradingsymbol="INFY",
        style="intraday",
        setup_type="sr_breakout",
        direction="long",
        quantity=50,
        entry_price=Decimal("1000"),
        stop_loss=Decimal("980"),
        target=Decimal("1040"),
        price_source="kite",
        freshness="LIVE",
        risk_config=cfg,
        daily_risk_state=state,
        open_positions_count=0,
        now=now,
    )
    closed, next_state = close_paper_trade(
        trade,
        exit_price=Decimal("1020"),
        costs=costs,
        risk_config=cfg,
        daily_risk_state=state,
        now=now + timedelta(minutes=30),
    )
    assert closed.status == "closed"
    assert closed.charges_inr is not None and closed.charges_inr > 0
    assert closed.pnl_inr == Decimal("1000") - closed.charges_inr
    assert next_state.closed_trades_count == 1

    stats = compute_paper_stats([closed], min_trusted_trades=30)
    assert stats["overall_trusted"] is False
    assert "1/30" in stats["by_setup"][0]["gate_label"]

    analytics = compute_journal_analytics(
        [closed],
        [
            JournalEntryRecord(
                id=1,
                paper_trade_id=1,
                session_date=day,
                instrument_id=1,
                tradingsymbol="INFY",
                strategy="sr_breakout",
                notes="Followed plan",
                market_conditions="Trending",
                emotional_notes="Calm",
                created_at=now,
            )
        ],
        cfg,
    )
    assert analytics["total_closed_trades"] == 1
    assert analytics["stop_violations"] == 0


def test_no_lookahead_future_bar_cannot_alter_signal():
    """Mutating bar N+1 must NEVER alter the signal evaluated at bar N."""
    costs = load_cost_schedule(COSTS_PATH)
    cfg = RiskConfigData()
    base = datetime(2026, 1, 1, 9, 15, tzinfo=IST)
    bars_a = [
        _bar(base + timedelta(days=i), 100 + i * 0.5, 102 + i * 0.5, 99 + i * 0.5, 101 + i * 0.5)
        for i in range(40)
    ]
    bars_b = list(bars_a)
    # Replace the last bar (bar N+1) with an extreme crash; signals up to bar N must match
    bars_b[-1] = _bar(bars_b[-1].open_time, 10, 11, 5, 6)

    seen_a: list[tuple[int, Decimal]] = []
    seen_b: list[tuple[int, Decimal]] = []

    def spy_a(prefix, _strategy):
        close = prefix[-1].close or Decimal("0")
        seen_a.append((len(prefix), close))
        if len(prefix) == 30:
            return ("long", close, close - Decimal("5"), ["test"], "inv")
        return None

    def spy_b(prefix, _strategy):
        close = prefix[-1].close or Decimal("0")
        seen_b.append((len(prefix), close))
        if len(prefix) == 30:
            return ("long", close, close - Decimal("5"), ["test"], "inv")
        return None

    res_a = run_backtest(
        bars=bars_a,
        strategy="test",
        style="swing",
        exchange="NSE",
        tradingsymbol="INFY",
        risk_config=cfg,
        costs=costs,
        signal_fn=spy_a,
    )
    res_b = run_backtest(
        bars=bars_b,
        strategy="test",
        style="swing",
        exchange="NSE",
        tradingsymbol="INFY",
        risk_config=cfg,
        costs=costs,
        signal_fn=spy_b,
    )
    assert seen_a[0] == seen_b[0] == (26, bars_a[25].close)
    assert len(res_a.trades) == 1 and len(res_b.trades) == 1
    assert res_a.trades[0].entry_price == res_b.trades[0].entry_price == bars_a[30].open
    assert res_a.verdict == "INSUFFICIENT DATA"
    assert res_a.profitable_claim_allowed is False


def test_corporate_action_adjustment_and_walk_forward_and_scenarios():
    costs = load_cost_schedule(COSTS_PATH)
    cfg = RiskConfigData()
    base = datetime(2026, 1, 1, 9, 15, tzinfo=IST)
    raw_bars = [
        _bar(base + timedelta(days=i), 200, 204, 196, 202, 1000)
        if i < 50
        else _bar(
            base + timedelta(days=i),
            100 + (i - 50) * 0.5,
            103 + (i - 50) * 0.5,
            98,
            101 + (i - 50) * 0.5,
            2000,
        )
        for i in range(120)
    ]
    adj_bars, basis = adjust_bars(
        raw_bars,
        [
            CorporateActionRecord(
                instrument_id=1,
                action_type="split",
                ex_date=(base + timedelta(days=50)).date(),
                ratio_numerator=Decimal("2"),
                ratio_denominator=Decimal("1"),
                cash_amount=None,
                source="exchange",
            )
        ],
    )
    assert basis == "adjusted"
    assert adj_bars[0].open == Decimal("100.00")
    assert adj_bars[0].volume == Decimal("2000")

    wf = run_walk_forward(
        bars=adj_bars,
        strategy="momentum",
        style="swing",
        exchange="NSE",
        tradingsymbol="INFY",
        risk_config=cfg,
        costs=costs,
        adjustment_basis=basis,
    )
    assert "in_sample" in wf and "out_of_sample" in wf

    sc_small = compute_scenarios(
        bars=adj_bars[:40],
        exchange="NSE",
        tradingsymbol="INFY",
        horizon_bars=5,
        min_sample_size=30,
    )
    assert sc_small["status"] == "INSUFFICIENT DATA"


def test_phase4_and_phase5_api_endpoints():
    settings = Settings(app_env="development", data_provider="simulated", app_secret="test-secret")
    store = MemoryStore()
    provider = build_provider(settings)
    with TestClient(create_app(settings, store, provider)) as client:
        cfg = client.get("/api/risk/config").json()
        assert cfg["capital"] == "100000"
        assert cfg["costs_valid"] is True

        sized = client.post(
            "/api/risk/size",
            json={"entry": "100", "stop": "98", "target": "104", "freshness": "LIVE"},
        ).json()
        assert sized["quantity"] > 0

        sim_setup = client.post(
            "/api/setups/evaluate",
            json={"exchange": "NSE", "tradingsymbol": "NIFTY 50", "style": "intraday"},
        ).json()
        assert sim_setup["status"] == "NO_TRADE"

        bt = client.post(
            "/api/backtests/run",
            json={
                "exchange": "NSE",
                "tradingsymbol": "NIFTY 50",
                "style": "swing",
                "timeframe": "1d",
            },
        )
        assert bt.status_code == 200
        assert len(bt.json()["runs"]) == 2

        sc = client.get("/api/scenarios", params={"exchange": "NSE", "tradingsymbol": "NIFTY 50"})
        assert sc.status_code == 200
        assert "scenarios" in sc.json()

        ca_post = client.post(
            "/api/corporate-actions",
            json={
                "exchange": "NSE",
                "tradingsymbol": "NIFTY 50",
                "action_type": "split",
                "ex_date": "2026-01-15",
                "ratio_numerator": "2",
                "ratio_denominator": "1",
                "source": "manual_ui",
            },
        )
        assert ca_post.status_code == 200
        ca_get = client.get(
            "/api/corporate-actions",
            params={"exchange": "NSE", "tradingsymbol": "NIFTY 50"},
        )
        assert ca_get.status_code == 200
        assert len(ca_get.json()["actions"]) == 1
        assert ca_get.json()["actions"][0]["action_type"] == "split"


def test_backtest_as_of_date_respects_cost_expiry_without_wall_clock():
    costs = load_cost_schedule(COSTS_PATH)
    cfg = RiskConfigData()
    base = datetime(2026, 1, 1, 9, 15, tzinfo=IST)
    bars = [
        _bar(
            base + timedelta(days=i),
            100 + i * 0.5,
            102 + i * 0.5,
            99 + i * 0.5,
            101 + i * 0.5,
            500,
        )
        for i in range(40)
    ]

    def always_long(prefix, _strategy):
        if len(prefix) == 26:
            c = prefix[-1].close or Decimal("0")
            return ("long", c, c - Decimal("5"), ["test"], "inv")
        return None

    fresh = run_backtest(
        bars=bars,
        strategy="test",
        style="swing",
        exchange="NSE",
        tradingsymbol="INFY",
        risk_config=cfg,
        costs=costs,
        signal_fn=always_long,
        as_of_date=date(2026, 11, 29),
    )
    stale = run_backtest(
        bars=bars,
        strategy="test",
        style="swing",
        exchange="NSE",
        tradingsymbol="INFY",
        risk_config=cfg,
        costs=costs,
        signal_fn=always_long,
        as_of_date=date(2028, 1, 1),
    )
    assert len(fresh.trades) == 1
    assert len(stale.trades) == 0
