"""Trading journal entries and behavioral analytics (PRD §12)."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from market.session import IST
from setups.engine import RiskConfigData

from paper.blotter import PaperTradeRecord


@dataclass(frozen=True)
class JournalEntryRecord:
    id: int
    paper_trade_id: int | None
    session_date: date
    instrument_id: int | None
    tradingsymbol: str | None
    strategy: str | None
    notes: str | None
    market_conditions: str | None
    emotional_notes: str | None
    created_at: datetime


def compute_journal_analytics(
    trades: Sequence[PaperTradeRecord],
    entries: Sequence[JournalEntryRecord],
    risk_config: RiskConfigData,
) -> dict:
    closed = [t for t in trades if t.status == "closed" and t.pnl_inr is not None]
    by_day: dict[date, list[PaperTradeRecord]] = defaultdict(list)
    by_week: dict[str, list[PaperTradeRecord]] = defaultdict(list)
    by_strategy: dict[str, list[PaperTradeRecord]] = defaultdict(list)
    by_month_trades: dict[str, list[PaperTradeRecord]] = defaultdict(list)
    stop_violations = 0
    poor_rr_count = 0

    for trade in closed:
        day = (trade.closed_at or trade.opened_at).astimezone(IST).date()
        iso_year, iso_week, _ = day.isocalendar()
        week_key = f"{iso_year}-W{iso_week:02d}"
        month_key = day.strftime("%Y-%m")
        by_day[day].append(trade)
        by_week[week_key].append(trade)
        by_strategy[trade.setup_type].append(trade)
        by_month_trades[month_key].append(trade)

        risk_per_unit = abs(trade.entry_price - trade.stop_loss)
        if risk_per_unit > 0 and trade.exit_price is not None:
            sign = Decimal("1") if trade.direction == "long" else Decimal("-1")
            unit_move = (trade.exit_price - trade.entry_price) * sign
            # Exceeding planned stop distance by >5% signals a stop violation / slippage breach
            if unit_move < -risk_per_unit * Decimal("1.05"):
                stop_violations += 1
        if trade.target is not None and risk_per_unit > 0:
            planned_rr = abs(trade.target - trade.entry_price) / risk_per_unit
            if planned_rr < risk_config.min_reward_risk:
                poor_rr_count += 1

    overtrading_days = [
        day.isoformat()
        for day, day_trades in sorted(by_day.items())
        if len(day_trades) > risk_config.max_trades_per_day
    ]

    strategy_stats = []
    for strat, group in sorted(by_strategy.items()):
        net = sum((t.pnl_inr or Decimal("0") for t in group), Decimal("0"))
        wins = sum(1 for t in group if (t.pnl_inr or Decimal("0")) > 0)
        strategy_stats.append(
            {
                "strategy": strat,
                "trades": len(group),
                "win_rate": f"{(wins / len(group) * 100):.1f}",
                "net_pnl_inr": f"{net:.2f}",
            }
        )
    strategy_stats.sort(key=lambda item: Decimal(item["net_pnl_inr"]), reverse=True)

    emotion_counts: dict[str, int] = defaultdict(int)
    for entry in entries:
        emo = (entry.emotional_notes or "").strip().lower()
        if emo:
            emotion_counts[emo] += 1

    emotion_breakdown = [
        {"emotion": k, "entries": v}
        for k, v in sorted(emotion_counts.items(), key=lambda kv: kv[1], reverse=True)
    ]

    def _period_rows(groups: dict[Any, list[PaperTradeRecord]], key_name: str) -> list[dict]:
        rows: list[dict] = []
        for k, group in sorted(groups.items()):
            net = sum((t.pnl_inr or Decimal("0") for t in group), Decimal("0"))
            wins = sum(1 for t in group if (t.pnl_inr or Decimal("0")) > 0)
            k_str = k.isoformat() if isinstance(k, date) else str(k)
            rows.append(
                {
                    key_name: k_str,
                    "trades": len(group),
                    "wins": wins,
                    "win_rate": f"{(wins / len(group) * 100):.1f}",
                    "net_pnl_inr": f"{net:.2f}",
                }
            )
        return rows

    n_closed = len(closed)
    clean_count = max(0, n_closed - stop_violations - poor_rr_count)
    discipline_pct = f"{(clean_count / n_closed * 100):.1f}" if n_closed > 0 else None

    return {
        "total_journal_entries": len(entries),
        "total_closed_trades": n_closed,
        "overtrading_days": overtrading_days,
        "poor_rr_trades": poor_rr_count,
        "stop_violations": stop_violations,
        "discipline_score_pct": discipline_pct,
        "best_strategies": strategy_stats,
        "emotion_breakdown": emotion_breakdown,
        "daily_pnl": _period_rows(by_day, "day"),
        "weekly_pnl": _period_rows(by_week, "week"),
        "monthly_pnl": _period_rows(by_month_trades, "month"),
    }
