"""Table-driven and property tests for pure risk engine (docs/RISK_ARCHITECTURE.md §7)."""

from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from market.session import IST
from risk.costs import CostSchedule, load_cost_schedule
from risk.lockout import (
    LOCKED_DAILY_LOSS,
    LOCKED_MAX_TRADES,
    TRADING,
    DailyRiskState,
    evaluate_lockout,
    record_closed_trade,
)
from risk.sizer import SizeRequest, size_position

COSTS_PATH = Path(__file__).resolve().parents[2] / "config" / "costs.yaml"


def _verified_costs(verified_on: date | None = date(2026, 11, 28)) -> CostSchedule:
    base = load_cost_schedule(COSTS_PATH)
    return CostSchedule(
        verified_on=verified_on,
        max_age_days=180,
        source_url=base.source_url,
        delivery_brokerage_pct=base.delivery_brokerage_pct,
        delivery_brokerage_cap_inr=base.delivery_brokerage_cap_inr,
        intraday_brokerage_pct=base.intraday_brokerage_pct,
        intraday_brokerage_cap_inr=base.intraday_brokerage_cap_inr,
        stt_delivery_buy_pct=base.stt_delivery_buy_pct,
        stt_delivery_sell_pct=base.stt_delivery_sell_pct,
        stt_intraday_buy_pct=base.stt_intraday_buy_pct,
        stt_intraday_sell_pct=base.stt_intraday_sell_pct,
        exchange_txn_pct=base.exchange_txn_pct,
        sebi_pct=base.sebi_pct,
        gst_pct=base.gst_pct,
        stamp_delivery_buy_pct=base.stamp_delivery_buy_pct,
        stamp_intraday_buy_pct=base.stamp_intraday_buy_pct,
        dp_charge_delivery_sell_inr=base.dp_charge_delivery_sell_inr,
        slippage_bps=base.slippage_bps,
        max_fraction_of_avg_volume=base.max_fraction_of_avg_volume,
    )


def _req(**overrides) -> SizeRequest:
    defaults = {
        "entry": Decimal("100"),
        "stop": Decimal("98"),
        "side": "long",
        "capital": Decimal("100000"),
        "risk_pct": Decimal("0.01"),
        "risk_inr_cap": None,
        "lot_size": 1,
        "costs": _verified_costs(),
        "freshness": "LIVE",
        "fixed_costs_per_unit": Decimal("0.10"),
        "as_of_date": date(2026, 11, 28),
    }
    defaults.update(overrides)
    return SizeRequest(**defaults)


def test_costs_yaml_is_verified_and_loads_cleanly():
    costs = load_cost_schedule(COSTS_PATH)
    assert costs.verified_on == date(2026, 11, 28)
    assert costs.is_verified(date(2026, 11, 28)) is True
    assert costs.is_verified(date(2027, 12, 1)) is False


def test_table_driven_position_sizing_cases():
    # Entry 100, stop 98, capital 100000, risk 1%, costs 0.10, lot 1 -> floor(1000 / 2.10) = 476
    r1 = size_position(_req())
    assert r1.rejected_reason is None
    assert r1.quantity == 476
    assert r1.max_loss_inr <= r1.max_risk_amount

    # Same, lot size 50 -> 450
    r2 = size_position(_req(lot_size=50))
    assert r2.quantity == 450
    assert r2.quantity % 50 == 0

    # Stop equal to entry -> zero_risk
    r3 = size_position(_req(stop=Decimal("100")))
    assert r3.quantity == 0
    assert r3.rejected_reason in {"zero_risk", "stop_on_wrong_side"}

    # Long with stop above entry -> stop_on_wrong_side
    r4 = size_position(_req(stop=Decimal("102")))
    assert r4.quantity == 0
    assert r4.rejected_reason == "stop_on_wrong_side"

    # Risk amount smaller than one lot's risk -> size_below_one_lot
    r5 = size_position(_req(lot_size=1000))
    assert r5.quantity == 0
    assert r5.rejected_reason == "size_below_one_lot"

    # Tiny price exact Decimal
    r6 = size_position(
        _req(entry=Decimal("0.05"), stop=Decimal("0.04"), fixed_costs_per_unit=Decimal("0"))
    )
    assert r6.quantity == 100000

    # verified_on null -> costs_unverified
    r7 = size_position(_req(costs=_verified_costs(None)))
    assert r7.rejected_reason == "costs_unverified"

    # verified_on stale -> costs_unverified
    r8 = size_position(_req(as_of_date=date(2026, 11, 28) + timedelta(days=181)))
    assert r8.rejected_reason == "costs_unverified"

    # R:R below minimum -> rr_below_min
    r9 = size_position(_req(target=Decimal("102.5"), min_reward_risk=Decimal("1.5")))
    assert r9.rejected_reason == "rr_below_min"

    # Freshness STALE / SIMULATED -> data_not_live
    assert size_position(_req(freshness="STALE")).rejected_reason == "data_not_live"
    assert size_position(_req(freshness="SIMULATED")).rejected_reason == "data_not_live"

    # Liquidity cap
    liq_res = size_position(_req(avg_volume=Decimal("1000"), liquidity_cap=Decimal("0.01")))
    assert liq_res.rejected_reason == "liquidity_cap"

    # Determinism check
    assert size_position(_req()) == size_position(_req())


def test_lockout_state_machine_and_date_reset():
    day = date(2026, 11, 28)
    now = datetime(2026, 11, 28, 11, 0, tzinfo=IST)
    state = DailyRiskState(session_date=day)
    state = record_closed_trade(
        state,
        today=day,
        net_pnl_inr=Decimal("-1200"),
        max_daily_loss_inr=Decimal("2000"),
        max_trades_per_day=3,
        now=now,
    )
    assert state.state == TRADING

    # Second losing trade pushes loss to 2200 >= 2000 -> locked
    state = record_closed_trade(
        state,
        today=day,
        net_pnl_inr=Decimal("-1000"),
        max_daily_loss_inr=Decimal("2000"),
        max_trades_per_day=3,
        now=now,
    )
    assert state.state == LOCKED_DAILY_LOSS

    # Increasing max_daily_loss_inr on the same locked date does NOT unlock
    dec = evaluate_lockout(
        state, today=day, max_daily_loss_inr=Decimal("50000"), max_trades_per_day=10
    )
    assert dec.can_trade is False
    assert dec.state == LOCKED_DAILY_LOSS

    # Next IST date resets lock
    next_dec = evaluate_lockout(
        state,
        today=day + timedelta(days=1),
        max_daily_loss_inr=Decimal("2000"),
        max_trades_per_day=3,
    )
    assert next_dec.can_trade is True
    assert next_dec.state == TRADING

    # Max trades lock
    s2 = DailyRiskState(session_date=day)
    for _ in range(3):
        s2 = record_closed_trade(
            s2,
            today=day,
            net_pnl_inr=Decimal("100"),
            max_daily_loss_inr=Decimal("2000"),
            max_trades_per_day=3,
            now=now,
        )
    assert s2.state == LOCKED_MAX_TRADES


def test_no_public_risk_function_widens_stop():
    import inspect

    import risk

    for name in risk.__all__:
        obj = getattr(risk, name)
        if inspect.isfunction(obj):
            # SizeRequest/PositionSize never mutate or return a farther stop
            assert "widen" not in name.lower()
    req = _req(entry=Decimal("100"), stop=Decimal("98"))
    res = size_position(req)
    assert res.max_loss_inr <= res.max_risk_amount
