"""Paper trading blotter. Uses real market prices, zero broker order calls."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal

from market.session import IST
from risk.costs import CostSchedule, estimate_trade_charges
from risk.lockout import DailyRiskState, evaluate_lockout, record_closed_trade
from setups.engine import RiskConfigData


@dataclass(frozen=True)
class PaperTradeRecord:
    id: int
    setup_id: int | None
    instrument_id: int
    exchange: str
    tradingsymbol: str
    style: str
    setup_type: str
    status: str  # open | closed | cancelled
    direction: str  # long | short
    quantity: int
    entry_price: Decimal
    exit_price: Decimal | None
    stop_loss: Decimal
    target: Decimal | None
    opened_at: datetime
    closed_at: datetime | None
    pnl_inr: Decimal | None
    charges_inr: Decimal | None
    price_source: str


def open_paper_trade(
    *,
    trade_id: int,
    setup_id: int | None,
    instrument_id: int,
    exchange: str,
    tradingsymbol: str,
    style: str,
    setup_type: str,
    direction: str,
    quantity: int,
    entry_price: Decimal,
    stop_loss: Decimal,
    target: Decimal | None,
    price_source: str,
    freshness: str,
    risk_config: RiskConfigData,
    daily_risk_state: DailyRiskState,
    open_positions_count: int,
    now: datetime | None = None,
) -> PaperTradeRecord:
    stamp = (now or datetime.now(IST)).astimezone(IST)
    if quantity <= 0:
        raise ValueError("Quantity must be positive")
    if entry_price <= 0 or stop_loss <= 0:
        raise ValueError("Entry and stop prices must be positive")
    if direction == "long" and stop_loss >= entry_price:
        raise ValueError("Long stop must be below entry")
    if direction == "short" and stop_loss <= entry_price:
        raise ValueError("Short stop must be above entry")
    if freshness != "LIVE":
        raise ValueError(f"Paper trading requires LIVE market prices (got {freshness})")

    lock = evaluate_lockout(
        daily_risk_state,
        today=stamp.date(),
        max_daily_loss_inr=risk_config.max_daily_loss_inr,
        max_trades_per_day=risk_config.max_trades_per_day,
    )
    if not lock.can_trade:
        raise ValueError(f"Daily risk lockout active ({lock.reason})")
    if open_positions_count >= risk_config.max_open_positions:
        raise ValueError("Max open positions reached")

    return PaperTradeRecord(
        id=trade_id,
        setup_id=setup_id,
        instrument_id=instrument_id,
        exchange=exchange,
        tradingsymbol=tradingsymbol,
        style=style,
        setup_type=setup_type,
        status="open",
        direction=direction,
        quantity=quantity,
        entry_price=entry_price,
        exit_price=None,
        stop_loss=stop_loss,
        target=target,
        opened_at=stamp,
        closed_at=None,
        pnl_inr=None,
        charges_inr=None,
        price_source=price_source,
    )


def close_paper_trade(
    trade: PaperTradeRecord,
    *,
    exit_price: Decimal,
    costs: CostSchedule,
    risk_config: RiskConfigData,
    daily_risk_state: DailyRiskState,
    now: datetime | None = None,
) -> tuple[PaperTradeRecord, DailyRiskState]:
    if trade.status != "open":
        raise ValueError(f"Cannot close trade with status '{trade.status}'")
    if exit_price <= 0:
        raise ValueError("Exit price must be positive")

    stamp = (now or datetime.now(IST)).astimezone(IST)
    sign = Decimal("1") if trade.direction == "long" else Decimal("-1")
    gross = (exit_price - trade.entry_price) * Decimal(trade.quantity) * sign
    charges = estimate_trade_charges(
        entry=trade.entry_price,
        exit_price=exit_price,
        quantity=trade.quantity,
        style=trade.style,
        exchange=trade.exchange,
        costs=costs,
        include_slippage=False,
    )
    net_pnl = (gross - charges).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    closed = PaperTradeRecord(
        id=trade.id,
        setup_id=trade.setup_id,
        instrument_id=trade.instrument_id,
        exchange=trade.exchange,
        tradingsymbol=trade.tradingsymbol,
        style=trade.style,
        setup_type=trade.setup_type,
        status="closed",
        direction=trade.direction,
        quantity=trade.quantity,
        entry_price=trade.entry_price,
        exit_price=exit_price,
        stop_loss=trade.stop_loss,
        target=trade.target,
        opened_at=trade.opened_at,
        closed_at=stamp,
        pnl_inr=net_pnl,
        charges_inr=charges,
        price_source=trade.price_source,
    )
    next_state = record_closed_trade(
        daily_risk_state,
        today=stamp.date(),
        net_pnl_inr=net_pnl,
        max_daily_loss_inr=risk_config.max_daily_loss_inr,
        max_trades_per_day=risk_config.max_trades_per_day,
        now=stamp,
    )
    return closed, next_state


def compute_unrealized_pnl(
    trade: PaperTradeRecord, current_price: Decimal | None
) -> Decimal | None:
    if trade.status != "open" or current_price is None:
        return None
    sign = Decimal("1") if trade.direction == "long" else Decimal("-1")
    return ((current_price - trade.entry_price) * Decimal(trade.quantity) * sign).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )


def compute_paper_stats(
    trades: Sequence[PaperTradeRecord],
    *,
    min_trusted_trades: int = 30,
) -> dict:
    """PRD §12 gate: show count & results before any setup type is labelled 'trusted'."""
    closed = [t for t in trades if t.status == "closed" and t.pnl_inr is not None]
    wins = [t for t in closed if (t.pnl_inr or Decimal("0")) > 0]
    net_pnl = sum((t.pnl_inr or Decimal("0") for t in closed), Decimal("0"))

    by_setup: dict[str, list[PaperTradeRecord]] = {}
    for trade in closed:
        by_setup.setdefault(trade.setup_type, []).append(trade)

    setup_breakdown: list[dict] = []
    for setup_type, group in sorted(by_setup.items()):
        w = sum(1 for t in group if (t.pnl_inr or Decimal("0")) > 0)
        pnl = sum((t.pnl_inr or Decimal("0") for t in group), Decimal("0"))
        trusted = len(group) >= min_trusted_trades and pnl > 0
        setup_breakdown.append(
            {
                "setup_type": setup_type,
                "closed_count": len(group),
                "win_rate": f"{(w / len(group) * 100):.1f}",
                "net_pnl_inr": f"{pnl:.2f}",
                "trusted": trusted,
                "gate_label": (
                    "TRUSTED"
                    if trusted
                    else f"UNPROVEN ({len(group)}/{min_trusted_trades} paper trades)"
                ),
            }
        )

    return {
        "open_count": sum(1 for t in trades if t.status == "open"),
        "closed_count": len(closed),
        "min_trusted_trades": min_trusted_trades,
        "overall_trusted": len(closed) >= min_trusted_trades and net_pnl > 0,
        "win_rate": f"{(len(wins) / len(closed) * 100):.1f}" if closed else None,
        "net_pnl_inr": f"{net_pnl:.2f}",
        "by_setup": setup_breakdown,
    }
