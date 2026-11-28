"""Daily-loss and max-trades lockout state machine (docs/RISK_ARCHITECTURE.md §5)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

TRADING = "TRADING"
LOCKED_DAILY_LOSS = "LOCKED_DAILY_LOSS"
LOCKED_MAX_TRADES = "LOCKED_MAX_TRADES"


@dataclass(frozen=True)
class DailyRiskState:
    session_date: date
    realized_loss_inr: Decimal = Decimal("0")
    closed_trades_count: int = 0
    state: str = TRADING
    locked_at: datetime | None = None
    reason: str | None = None


@dataclass(frozen=True)
class LockoutDecision:
    can_trade: bool
    state: str
    reason: str | None = None


def evaluate_lockout(
    risk_state: DailyRiskState,
    *,
    today: date,
    max_daily_loss_inr: Decimal,
    max_trades_per_day: int,
) -> LockoutDecision:
    """Check whether today's lockout prevents generating actionable setups.

    An already-locked date stays locked until `today` advances past `session_date`,
    even if `max_daily_loss_inr` is increased mid-day.
    """
    if risk_state.session_date != today:
        return LockoutDecision(can_trade=True, state=TRADING, reason=None)

    if risk_state.state in {LOCKED_DAILY_LOSS, LOCKED_MAX_TRADES}:
        return LockoutDecision(
            can_trade=False,
            state=risk_state.state,
            reason=risk_state.reason or risk_state.state,
        )

    if risk_state.realized_loss_inr >= max_daily_loss_inr:
        return LockoutDecision(
            can_trade=False,
            state=LOCKED_DAILY_LOSS,
            reason="daily_loss_limit_reached",
        )

    if risk_state.closed_trades_count >= max_trades_per_day:
        return LockoutDecision(
            can_trade=False,
            state=LOCKED_MAX_TRADES,
            reason="max_trades_per_day_reached",
        )

    return LockoutDecision(can_trade=True, state=TRADING, reason=None)


def record_closed_trade(
    risk_state: DailyRiskState,
    *,
    today: date,
    net_pnl_inr: Decimal,
    max_daily_loss_inr: Decimal,
    max_trades_per_day: int,
    now: datetime,
) -> DailyRiskState:
    """Update daily risk state after a realized paper-trade close."""
    if risk_state.session_date != today:
        risk_state = DailyRiskState(session_date=today)

    # Realized loss amount increases when net_pnl_inr < 0; gains reduce net daily loss down to 0
    new_loss = max(Decimal("0"), risk_state.realized_loss_inr - net_pnl_inr)
    new_count = risk_state.closed_trades_count + 1

    if risk_state.state in {LOCKED_DAILY_LOSS, LOCKED_MAX_TRADES}:
        return DailyRiskState(
            session_date=today,
            realized_loss_inr=new_loss,
            closed_trades_count=new_count,
            state=risk_state.state,
            locked_at=risk_state.locked_at,
            reason=risk_state.reason,
        )

    if new_loss >= max_daily_loss_inr:
        return DailyRiskState(
            session_date=today,
            realized_loss_inr=new_loss,
            closed_trades_count=new_count,
            state=LOCKED_DAILY_LOSS,
            locked_at=now,
            reason=f"Realized daily loss {new_loss} reached limit {max_daily_loss_inr}",
        )

    if new_count >= max_trades_per_day:
        return DailyRiskState(
            session_date=today,
            realized_loss_inr=new_loss,
            closed_trades_count=new_count,
            state=LOCKED_MAX_TRADES,
            locked_at=now,
            reason=f"Closed {new_count} trades (limit {max_trades_per_day})",
        )

    return DailyRiskState(
        session_date=today,
        realized_loss_inr=new_loss,
        closed_trades_count=new_count,
        state=TRADING,
    )

