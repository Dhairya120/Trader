"""Pure deterministic position sizer (docs/RISK_ARCHITECTURE.md)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from risk.costs import CostSchedule, estimate_unit_cost


@dataclass(frozen=True)
class SizeRequest:
    entry: Decimal
    stop: Decimal
    side: str  # long | short
    capital: Decimal
    risk_pct: Decimal  # fraction, e.g. Decimal("0.01") for 1%
    risk_inr_cap: Decimal | None
    lot_size: int
    costs: CostSchedule
    freshness: str  # LIVE | DELAYED | STALE | UNAVAILABLE | SIMULATED
    target: Decimal | None = None
    min_reward_risk: Decimal = Decimal("1.5")
    style: str = "intraday"
    exchange: str = "NSE"
    avg_volume: Decimal | None = None
    liquidity_cap: Decimal = Decimal("0.01")
    atr: Decimal | None = None
    stop_min_atr_multiple: Decimal | None = None
    fixed_costs_per_unit: Decimal | None = None
    as_of_date: date | None = None


@dataclass(frozen=True)
class PositionSize:
    quantity: int
    risk_per_unit: Decimal
    max_risk_amount: Decimal
    estimated_costs_per_unit: Decimal
    max_loss_inr: Decimal
    reward_risk: Decimal | None
    rejected_reason: str | None = None


def size_position(request: SizeRequest) -> PositionSize:
    """Compute exact integer lot-rounded quantity or return quantity=0 with reason.

    Never widens stops, never overrides rejections, never increases size after losses.
    """
    today = request.as_of_date or date.today()
    if not request.costs.is_verified(today):
        return _reject("costs_unverified")

    if request.entry <= 0 or request.stop <= 0:
        return _reject("bad_price")

    if request.side not in {"long", "short"}:
        return _reject("bad_side")

    if request.stop == request.entry:
        return _reject("zero_risk")

    if (request.side == "long" and request.stop > request.entry) or (
        request.side == "short" and request.stop < request.entry
    ):
        return _reject("stop_on_wrong_side")

    if request.freshness != "LIVE":
        return _reject("data_not_live")

    if request.capital <= 0 or request.risk_pct <= 0 or request.lot_size <= 0:
        return _reject("bad_risk_config")

    max_risk = request.capital * request.risk_pct
    if request.risk_inr_cap is not None and request.risk_inr_cap > 0:
        max_risk = min(max_risk, request.risk_inr_cap)

    if request.fixed_costs_per_unit is not None:
        costs_unit = request.fixed_costs_per_unit
    else:
        costs_unit = estimate_unit_cost(
            entry=request.entry,
            exit_price=request.stop,
            style=request.style,
            exchange=request.exchange,
            costs=request.costs,
        )

    stop_dist = abs(request.entry - request.stop)
    risk_per_unit = stop_dist + costs_unit
    if risk_per_unit <= 0:
        return _reject("zero_risk")

    if (
        request.atr is not None
        and request.stop_min_atr_multiple is not None
        and stop_dist < request.atr * request.stop_min_atr_multiple
    ):
        return _reject("stop_inside_noise", risk_per_unit, max_risk, costs_unit)

    rr: Decimal | None = None
    if request.target is not None:
        if (request.side == "long" and request.target <= request.entry) or (
            request.side == "short" and request.target >= request.entry
        ):
            return _reject("rr_below_min", risk_per_unit, max_risk, costs_unit)
        reward_per_unit = abs(request.target - request.entry) - costs_unit
        if reward_per_unit <= 0:
            return _reject("rr_below_min", risk_per_unit, max_risk, costs_unit, Decimal("0"))
        rr = (reward_per_unit / risk_per_unit).quantize(Decimal("0.01"))
        if rr < request.min_reward_risk:
            return _reject("rr_below_min", risk_per_unit, max_risk, costs_unit, rr)

    lot = request.lot_size
    lots = int(max_risk // (risk_per_unit * Decimal(lot)))
    quantity = lots * lot
    if quantity <= 0:
        return _reject("size_below_one_lot", risk_per_unit, max_risk, costs_unit, rr)

    if request.avg_volume is not None:
        cap_qty = int(request.avg_volume * request.liquidity_cap)
        if quantity > cap_qty:
            return _reject("liquidity_cap", risk_per_unit, max_risk, costs_unit, rr)

    max_loss = (Decimal(quantity) * risk_per_unit).quantize(Decimal("0.01"))
    return PositionSize(
        quantity=quantity,
        risk_per_unit=risk_per_unit,
        max_risk_amount=max_risk,
        estimated_costs_per_unit=costs_unit,
        max_loss_inr=max_loss,
        reward_risk=rr,
        rejected_reason=None,
    )


def _reject(
    reason: str,
    risk_per_unit: Decimal = Decimal("0"),
    max_risk: Decimal = Decimal("0"),
    costs_unit: Decimal = Decimal("0"),
    rr: Decimal | None = None,
) -> PositionSize:
    return PositionSize(
        quantity=0,
        risk_per_unit=risk_per_unit,
        max_risk_amount=max_risk,
        estimated_costs_per_unit=costs_unit,
        max_loss_inr=Decimal("0"),
        reward_risk=rr,
        rejected_reason=reason,
    )

