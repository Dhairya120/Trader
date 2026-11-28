"""Charge schedule loader and deterministic transaction-cost estimator."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

import yaml

_HUNDRED = Decimal("100")
_BPS_DIV = Decimal("10000")


@dataclass(frozen=True)
class CostSchedule:
    verified_on: date | None
    max_age_days: int
    source_url: str
    delivery_brokerage_pct: Decimal
    delivery_brokerage_cap_inr: Decimal
    intraday_brokerage_pct: Decimal
    intraday_brokerage_cap_inr: Decimal
    stt_delivery_buy_pct: Decimal
    stt_delivery_sell_pct: Decimal
    stt_intraday_buy_pct: Decimal
    stt_intraday_sell_pct: Decimal
    exchange_txn_pct: dict[str, Decimal]
    sebi_pct: Decimal
    gst_pct: Decimal
    stamp_delivery_buy_pct: Decimal
    stamp_intraday_buy_pct: Decimal
    dp_charge_delivery_sell_inr: Decimal
    slippage_bps: Decimal
    max_fraction_of_avg_volume: Decimal

    def is_verified(self, as_of: date) -> bool:
        if self.verified_on is None:
            return False
        age = (as_of - self.verified_on).days
        return 0 <= age <= self.max_age_days


def load_cost_schedule(path: Path) -> CostSchedule:
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    verified_raw = raw.get("verified_on")
    verified_on = (
        date.fromisoformat(str(verified_raw))
        if verified_raw not in (None, "", "null")
        else None
    )
    brok = raw.get("brokerage") or {}
    stt = raw.get("stt") or {}
    ex_raw = raw.get("exchange_txn_pct") or {}
    stamp = raw.get("stamp_duty") or {}
    slip = raw.get("slippage") or {}
    liq = raw.get("liquidity") or {}

    if isinstance(ex_raw, dict):
        ex_map = {str(k).upper(): _dec(v) for k, v in ex_raw.items() if v is not None}
    else:
        ex_val = _dec(ex_raw)
        ex_map = {"NSE": ex_val, "BSE": ex_val}

    return CostSchedule(
        verified_on=verified_on,
        max_age_days=int(raw.get("max_age_days") or 180),
        source_url=str(raw.get("source_url") or ""),
        delivery_brokerage_pct=_dec(brok.get("delivery_pct")),
        delivery_brokerage_cap_inr=_dec(brok.get("delivery_cap_inr")),
        intraday_brokerage_pct=_dec(brok.get("intraday_pct")),
        intraday_brokerage_cap_inr=_dec(brok.get("intraday_cap_inr")),
        stt_delivery_buy_pct=_dec(stt.get("delivery_buy_pct")),
        stt_delivery_sell_pct=_dec(stt.get("delivery_sell_pct")),
        stt_intraday_buy_pct=_dec(stt.get("intraday_buy_pct")),
        stt_intraday_sell_pct=_dec(stt.get("intraday_sell_pct")),
        exchange_txn_pct=ex_map,
        sebi_pct=_dec(raw.get("sebi_pct")),
        gst_pct=_dec(raw.get("gst_pct_on_taxable_charges")),
        stamp_delivery_buy_pct=_dec(stamp.get("delivery_buy_pct")),
        stamp_intraday_buy_pct=_dec(stamp.get("intraday_buy_pct") or stamp.get("intraday_pct")),
        dp_charge_delivery_sell_inr=_dec(raw.get("dp_charge_delivery_sell_inr")),
        slippage_bps=_dec(slip.get("bps")),
        max_fraction_of_avg_volume=_dec(liq.get("max_fraction_of_avg_volume") or "0.01"),
    )


def estimate_unit_cost(
    *,
    entry: Decimal,
    exit_price: Decimal,
    style: str,
    exchange: str,
    costs: CostSchedule,
    reference_qty: int = 100,
) -> Decimal:
    """Estimate round-trip per-unit statutory, brokerage, and slippage cost."""
    qty = max(1, reference_qty)
    total = estimate_trade_charges(
        entry=entry,
        exit_price=exit_price,
        quantity=qty,
        style=style,
        exchange=exchange,
        costs=costs,
        include_slippage=True,
    )
    return (total / Decimal(qty)).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)


def estimate_trade_charges(
    *,
    entry: Decimal,
    exit_price: Decimal,
    quantity: int,
    style: str,
    exchange: str,
    costs: CostSchedule,
    include_slippage: bool = True,
) -> Decimal:
    """Round-trip statutory charges + brokerage + optional slippage in INR."""
    qty = Decimal(max(0, quantity))
    if qty <= 0:
        return Decimal("0")
    buy_val = entry * qty
    sell_val = exit_price * qty
    turnover = buy_val + sell_val

    if style == "intraday":
        brok_buy = _capped_pct(
            buy_val, costs.intraday_brokerage_pct, costs.intraday_brokerage_cap_inr
        )
        brok_sell = _capped_pct(
            sell_val, costs.intraday_brokerage_pct, costs.intraday_brokerage_cap_inr
        )
        stt = (
            buy_val * costs.stt_intraday_buy_pct / _HUNDRED
            + sell_val * costs.stt_intraday_sell_pct / _HUNDRED
        )
        stamp = buy_val * costs.stamp_intraday_buy_pct / _HUNDRED
        dp = Decimal("0")
    else:
        brok_buy = _capped_pct(
            buy_val, costs.delivery_brokerage_pct, costs.delivery_brokerage_cap_inr
        )
        brok_sell = _capped_pct(
            sell_val, costs.delivery_brokerage_pct, costs.delivery_brokerage_cap_inr
        )
        stt = (
            buy_val * costs.stt_delivery_buy_pct / _HUNDRED
            + sell_val * costs.stt_delivery_sell_pct / _HUNDRED
        )
        stamp = buy_val * costs.stamp_delivery_buy_pct / _HUNDRED
        dp = costs.dp_charge_delivery_sell_inr

    ex_rate = costs.exchange_txn_pct.get(exchange.upper(), Decimal("0"))
    ex_txn = turnover * ex_rate / _HUNDRED
    sebi = turnover * costs.sebi_pct / _HUNDRED
    taxable = brok_buy + brok_sell + ex_txn + sebi + dp
    gst = taxable * costs.gst_pct / _HUNDRED
    slippage = (turnover * costs.slippage_bps / _BPS_DIV) if include_slippage else Decimal("0")
    return (brok_buy + brok_sell + stt + ex_txn + sebi + stamp + dp + gst + slippage).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )


def _capped_pct(value: Decimal, pct: Decimal, cap_inr: Decimal) -> Decimal:
    raw = value * pct / _HUNDRED
    if cap_inr > 0:
        return min(raw, cap_inr)
    return raw


def _dec(value: object) -> Decimal:
    if value is None or value == "":
        return Decimal("0")
    return Decimal(str(value))

