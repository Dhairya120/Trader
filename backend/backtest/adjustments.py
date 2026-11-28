"""Corporate action adjustment helpers for backtesting (PRD §3.5, SCHEMA §15)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from ingest.candles import Bar
from market.session import IST


@dataclass(frozen=True)
class CorporateActionRecord:
    instrument_id: int
    action_type: str  # split | bonus | dividend
    ex_date: date
    ratio_numerator: Decimal | None
    ratio_denominator: Decimal | None
    cash_amount: Decimal | None
    source: str


def adjust_bars(
    bars: Sequence[Bar],
    actions: Sequence[CorporateActionRecord],
) -> tuple[list[Bar], str]:
    """Adjust pre-ex_date OHLCV bars for splits/bonuses.

    Returns (adjusted_bars, adjustment_basis).
    If no corporate actions are provided, returns bars unchanged with basis='unknown'.
    """
    relevant = [
        a
        for a in actions
        if a.action_type in {"split", "bonus"}
        and a.ratio_numerator
        and a.ratio_denominator
        and a.ratio_numerator > 0
        and a.ratio_denominator > 0
    ]
    if not relevant:
        return list(bars), "unknown"

    out: list[Bar] = []
    for bar in bars:
        bar_date = bar.open_time.astimezone(IST).date()
        factor = Decimal("1")
        for action in relevant:
            if bar_date < action.ex_date:
                # e.g. 2-for-1 split (num=2, den=1) scales prior prices by 1/2
                # 1-for-1 bonus (num=1, den=1 -> 2 total shares) scales by 1/(1+1)=0.5
                if action.action_type == "split":
                    factor *= action.ratio_denominator / action.ratio_numerator
                elif action.action_type == "bonus":
                    factor *= action.ratio_denominator / (
                        action.ratio_numerator + action.ratio_denominator
                    )
        if factor == Decimal("1") or bar.is_gap:
            out.append(bar)
            continue
        out.append(
            Bar(
                open_time=bar.open_time,
                open=_scale(bar.open, factor),
                high=_scale(bar.high, factor),
                low=_scale(bar.low, factor),
                close=_scale(bar.close, factor),
                volume=(
                    (bar.volume / factor).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
                    if bar.volume is not None
                    else None
                ),
                is_gap=bar.is_gap,
                has_gap=bar.has_gap,
                source=bar.source,
            )
        )
    return out, "adjusted"


def _scale(val: Decimal | None, factor: Decimal) -> Decimal | None:
    if val is None:
        return None
    return (val * factor).quantize(Decimal("0.05"), rounding=ROUND_HALF_UP)

