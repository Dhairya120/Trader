"""Rule-based setup generator. All prices come from candles/indicators + risk sizer."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal

from indicators.structure import analyze_structure
from indicators.ta import atr, ema, rsi, session_vwap, valid_bars
from ingest.candles import Bar, series_volume_freshness
from market.session import IST
from risk.costs import CostSchedule
from risk.lockout import DailyRiskState, evaluate_lockout
from risk.sizer import SizeRequest, size_position

INTRADAY_SETUPS = (
    "opening_range_breakout",
    "first_15m_range",
    "vwap_breakout",
    "sr_breakout",
    "trend_continuation",
    "pullback",
    "momentum",
    "volume_breakout",
    "reversal",
    "gap_up_down",
)

SWING_SETUPS = (
    "sr_breakout",
    "trend_continuation",
    "pullback",
    "momentum",
    "reversal",
)

SWING_HORIZONS = ("1 day", "2-3 days", "1 week", "2 weeks", "1 month")


@dataclass(frozen=True)
class RiskConfigData:
    capital: Decimal = Decimal("100000")
    risk_per_trade_pct: Decimal = Decimal("1.0")
    risk_per_trade_inr: Decimal | None = Decimal("1000")
    max_daily_loss_inr: Decimal = Decimal("2000")
    max_trades_per_day: int = 3
    max_open_positions: int = 3
    min_reward_risk: Decimal = Decimal("1.5")
    style: str = "intraday"  # intraday | swing
    preferred_mode: str = "both"  # intraday | swing | both
    loss_measure: str = "realized_only"


@dataclass(frozen=True)
class SetupEvaluation:
    exchange: str
    tradingsymbol: str
    style: str
    setup_type: str
    status: str  # actionable | NO_TRADE | locked_daily_loss
    no_trade_reason: str | None
    direction: str | None
    entry_low: Decimal | None
    entry_high: Decimal | None
    stop_loss: Decimal | None
    target_1: Decimal | None
    target_2: Decimal | None
    target_3: Decimal | None
    reward_risk: Decimal | None
    quantity: int | None
    max_loss_inr: Decimal | None
    holding_period: str | None
    confidence_note: str
    supporting_indicators: list[str]
    invalidation: str | None
    gap_risk: bool
    facts: dict
    data_freshness: str
    analysis_at: datetime
    backtest_sample_size: int | None = None
    validation_status: str = "NOT VERIFIED"


def evaluate_setup(
    *,
    exchange: str,
    tradingsymbol: str,
    bars: Sequence[Bar],
    style: str,
    setup_type: str,
    holding_period: str | None,
    lot_size: int,
    freshness: str,
    session_state: str,
    risk_config: RiskConfigData,
    daily_risk_state: DailyRiskState,
    open_positions_count: int,
    costs: CostSchedule,
    now: datetime | None = None,
    backtest_sample_size: int | None = None,
    min_sample_size: int = 30,
    rule_validation_report: dict | None = None,
    allow_unproven: bool = False,
) -> SetupEvaluation:
    """Evaluate a single setup type deterministically without falling through on failure."""
    from setups.validation import get_rule_validation_entry

    stamp = (now or datetime.now(IST)).astimezone(IST)
    clean = valid_bars(bars)
    val_entry = get_rule_validation_entry(style, setup_type, report=rule_validation_report)
    if val_entry is not None:
        v_status = str(val_entry.get("status") or "NOT VERIFIED")
        v_reason = str(val_entry.get("reason") or "")
        effective_n = (
            val_entry.get("oos_sample_size")
            if val_entry.get("oos_sample_size") is not None
            else backtest_sample_size
        )
    else:
        v_status = "NOT VERIFIED" if style == "intraday" else "RULE_DISABLED_UNPROVEN"
        v_reason = (
            "Intraday rules NOT VERIFIED pending ~3m real intraday history"
            if style == "intraday"
            else "No validation report proving positive out-of-sample expectancy"
        )
        effective_n = backtest_sample_size
    sample_note = _confidence_note(effective_n, min_sample_size)
    if v_status == "NOT VERIFIED":
        sample_note = f"NOT VERIFIED — {v_reason}"
    elif v_status == "RULE_DISABLED_UNPROVEN":
        sample_note = f"RULE_DISABLED_UNPROVEN — {v_reason}"

    def _no_trade(reason: str, status: str = "NO_TRADE") -> SetupEvaluation:
        reason_msg = (
            reason
            if reason.startswith("RULE_DISABLED_UNPROVEN")
            else f"NO TRADE — {reason}"
        )
        return SetupEvaluation(
            exchange=exchange,
            tradingsymbol=tradingsymbol,
            style=style,
            setup_type=setup_type,
            status=status,
            no_trade_reason=reason_msg,
            direction=None,
            entry_low=None,
            entry_high=None,
            stop_loss=None,
            target_1=None,
            target_2=None,
            target_3=None,
            reward_risk=None,
            quantity=None,
            max_loss_inr=None,
            holding_period=holding_period,
            confidence_note=sample_note,
            supporting_indicators=[],
            invalidation=None,
            gap_risk=False,
            facts={
                "session_state": session_state,
                "freshness": freshness,
                "bars": len(clean),
                "validation_status": v_status,
            },
            data_freshness=freshness,
            analysis_at=stamp,
            backtest_sample_size=effective_n,
            validation_status=v_status,
        )

    lock = evaluate_lockout(
        daily_risk_state,
        today=stamp.date(),
        max_daily_loss_inr=risk_config.max_daily_loss_inr,
        max_trades_per_day=risk_config.max_trades_per_day,
    )
    if not lock.can_trade:
        return _no_trade(
            f"Daily lockout active ({lock.reason})",
            status="locked_daily_loss",
        )

    if open_positions_count >= risk_config.max_open_positions:
        return _no_trade(f"Max open positions ({risk_config.max_open_positions}) reached")

    valid_setups = INTRADAY_SETUPS if style == "intraday" else SWING_SETUPS
    if setup_type not in valid_setups:
        return _no_trade(f"Unsupported {style} setup type '{setup_type}'")

    if not allow_unproven and style == "swing" and v_status == "RULE_DISABLED_UNPROVEN":
        return _no_trade(f"RULE_DISABLED_UNPROVEN — {v_reason}")

    if session_state not in {"OPEN", "SPECIAL_SESSION"}:
        return _no_trade(f"Session is {session_state}; actionable setups require OPEN session")

    if freshness != "LIVE":
        return _no_trade(f"Market conditions/data not LIVE (freshness={freshness})")

    if len(clean) < 25:
        return _no_trade("Market conditions are not favorable (insufficient bar history)")

    candidate = _evaluate_rule(clean, setup_type)
    if candidate is None:
        return _no_trade(
            f"Market conditions are not favorable ({setup_type} rule conditions did not pass)"
        )

    direction, entry, stop, reasons, invalidation = candidate
    stop_dist = abs(entry - stop)
    if stop_dist <= 0:
        return _no_trade("Zero stop distance")

    # Targets derived strictly from rule entry & stop distance
    sign = Decimal("1") if direction == "long" else Decimal("-1")
    t1 = _q(entry + sign * stop_dist * Decimal("1.5"))
    t2 = _q(entry + sign * stop_dist * Decimal("2.0"))
    t3 = _q(entry + sign * stop_dist * Decimal("3.0"))

    # Gap risk check (informational flag only; NEVER widens stop)
    gap_risk = _has_gap_risk(clean, stop_dist)

    atr_vals = [v for v in atr(clean, 14) if v is not None]
    last_atr = _q(Decimal(str(atr_vals[-1]))) if atr_vals else None
    vols = [float(b.volume) for b in clean[-20:] if b.volume is not None]
    avg_vol = Decimal(str(sum(vols) / len(vols))) if vols else None

    sized = size_position(
        SizeRequest(
            entry=entry,
            stop=stop,
            side=direction,
            capital=risk_config.capital,
            risk_pct=risk_config.risk_per_trade_pct / Decimal("100"),
            risk_inr_cap=risk_config.risk_per_trade_inr,
            lot_size=max(1, lot_size),
            costs=costs,
            freshness=freshness,
            target=t2,
            min_reward_risk=risk_config.min_reward_risk,
            style=style,
            exchange=exchange,
            avg_volume=avg_vol,
            atr=last_atr,
            as_of_date=stamp.date(),
        )
    )
    if sized.rejected_reason is not None or sized.quantity <= 0:
        return _no_trade(f"Risk engine rejected setup ({sized.rejected_reason})")

    band = max(Decimal("0.05"), _q(stop_dist * Decimal("0.1")))
    entry_low = _q(entry - band)
    entry_high = _q(entry + band)
    hold = holding_period or ("Intraday close <= 15:20 IST" if style == "intraday" else "2-3 days")
    vol_freshness = series_volume_freshness(clean)
    reasons_out = list(reasons)
    if setup_type in {"volume_breakout", "vwap_breakout"}:
        reasons_out.append(f"Volume source freshness: {vol_freshness}")
    return SetupEvaluation(
        exchange=exchange,
        tradingsymbol=tradingsymbol,
        style=style,
        setup_type=setup_type,
        status="actionable",
        no_trade_reason=None,
        direction=direction,
        entry_low=entry_low,
        entry_high=entry_high,
        stop_loss=_q(stop),
        target_1=t1,
        target_2=t2,
        target_3=t3,
        reward_risk=sized.reward_risk,
        quantity=sized.quantity,
        max_loss_inr=sized.max_loss_inr,
        holding_period=hold,
        confidence_note=sample_note,
        supporting_indicators=reasons_out,
        invalidation=invalidation,
        gap_risk=gap_risk,
        facts={
            "entry": str(entry),
            "stop": str(_q(stop)),
            "t1": str(t1),
            "t2": str(t2),
            "t3": str(t3),
            "quantity": sized.quantity,
            "max_loss_inr": str(sized.max_loss_inr),
            "gap_risk": gap_risk,
            "volume_freshness": vol_freshness,
            "validation_status": v_status,
        },
        data_freshness=freshness,
        analysis_at=stamp,
        backtest_sample_size=effective_n,
        validation_status=v_status,
    )


def _evaluate_rule(
    bars: Sequence[Bar], setup_type: str
) -> tuple[str, Decimal, Decimal, list[str], str] | None:
    """Evaluate exact rule conditions. Returns (direction, entry, stop, reasons, invalidation)."""
    last = bars[-1]
    prev = bars[-2]
    entry = last.close or Decimal("0")
    closes = [float(b.close or 0) for b in bars]
    ema20 = ema(closes, 20)[-1]
    ema50 = ema(closes, 50)[-1]
    rsi14 = rsi(closes, 14)[-1]
    atr_vals = atr(bars, 14)
    last_atr = Decimal(str(atr_vals[-1])) if atr_vals[-1] is not None else Decimal("0")
    if entry <= 0 or last_atr <= 0:
        return None

    struct = analyze_structure(bars)

    if setup_type in {"opening_range_breakout", "first_15m_range"}:
        today = last.open_time.astimezone(IST).date()
        session_bars = [b for b in bars if b.open_time.astimezone(IST).date() == today]
        if len(session_bars) < 4:
            return None
        or_bars = session_bars[:3]
        or_hi = max(b.high or entry for b in or_bars)
        or_lo = min(b.low or entry for b in or_bars)
        if entry > or_hi and (prev.close or entry) <= or_hi:
            stop = max(or_lo, entry - last_atr * Decimal("1.5"))
            return (
                "long",
                entry,
                stop,
                [f"Closed above opening range high {or_hi:.2f}"],
                f"Close back below {stop:.2f}",
            )
        if entry < or_lo and (prev.close or entry) >= or_lo:
            stop = min(or_hi, entry + last_atr * Decimal("1.5"))
            return (
                "short",
                entry,
                stop,
                [f"Closed below opening range low {or_lo:.2f}"],
                f"Close back above {stop:.2f}",
            )
        return None

    if setup_type == "vwap_breakout":
        vwap_vals = session_vwap(bars)
        vwap_now = vwap_vals[-1]
        vwap_prev = vwap_vals[-2]
        if vwap_now is None or vwap_prev is None:
            return None
        v_now = Decimal(str(round(vwap_now, 2)))
        v_prev = Decimal(str(round(vwap_prev, 2)))
        if (prev.close or entry) <= v_prev and entry > v_now:
            stop = min(last.low or entry, v_now) - last_atr * Decimal("0.5")
            return (
                "long",
                entry,
                stop,
                [f"Crossed above session VWAP {v_now:.2f}"],
                f"Break below VWAP / {stop:.2f}",
            )
        if (prev.close or entry) >= v_prev and entry < v_now:
            stop = max(last.high or entry, v_now) + last_atr * Decimal("0.5")
            return (
                "short",
                entry,
                stop,
                [f"Crossed below session VWAP {v_now:.2f}"],
                f"Reclaim above VWAP / {stop:.2f}",
            )
        return None

    if setup_type == "sr_breakout":
        for sig in struct.signals:
            if sig["kind"] == "breakout":
                stop = min(last.low or entry, entry - last_atr)
                return (
                    "long",
                    entry,
                    stop,
                    [f"Breakout above resistance {sig['level']}"],
                    f"Close back below {sig['level']}",
                )
            if sig["kind"] == "breakdown":
                stop = max(last.high or entry, entry + last_atr)
                return (
                    "short",
                    entry,
                    stop,
                    [f"Breakdown below support {sig['level']}"],
                    f"Close back above {sig['level']}",
                )
        return None

    if setup_type == "volume_breakout":
        if not struct.volume_spike.get("is_spike"):
            return None
        prev_hi = max(b.high or entry for b in bars[-10:-1])
        prev_lo = min(b.low or entry for b in bars[-10:-1])
        if entry > prev_hi:
            stop = max(last.low or entry, entry - last_atr)
            return (
                "long",
                entry,
                stop,
                [f"Volume spike {struct.volume_spike.get('ratio')}x above 10-bar high"],
                f"Close below {stop:.2f}",
            )
        if entry < prev_lo:
            stop = min(last.high or entry, entry + last_atr)
            return (
                "short",
                entry,
                stop,
                [f"Volume spike {struct.volume_spike.get('ratio')}x below 10-bar low"],
                f"Close above {stop:.2f}",
            )
        return None

    if setup_type == "trend_continuation":
        if ema20 is None or ema50 is None:
            return None
        if struct.trend == "bullish" and float(entry) > ema20 > ema50:
            stop = min(last.low or entry, Decimal(str(round(ema20, 2))) - last_atr * Decimal("0.5"))
            return (
                "long",
                entry,
                stop,
                [f"HH/HL trend with price > EMA20 ({ema20:.2f}) > EMA50 ({ema50:.2f})"],
                f"Loss of EMA20 / {stop:.2f}",
            )
        if struct.trend == "bearish" and float(entry) < ema20 < ema50:
            e20_dec = Decimal(str(round(ema20, 2)))
            stop = max(last.high or entry, e20_dec + last_atr * Decimal("0.5"))
            return (
                "short",
                entry,
                stop,
                [f"LH/LL trend with price < EMA20 ({ema20:.2f}) < EMA50 ({ema50:.2f})"],
                f"Reclaim EMA20 / {stop:.2f}",
            )
        return None

    if setup_type == "pullback":
        if ema20 is None:
            return None
        e20 = Decimal(str(round(ema20, 2)))
        if struct.trend == "bullish" and (last.low or entry) <= e20 <= entry:
            stop = (last.low or entry) - last_atr * Decimal("0.5")
            return (
                "long",
                entry,
                stop,
                [f"Bullish pullback bounce off EMA20 ({e20:.2f})"],
                f"Close below swing low {stop:.2f}",
            )
        if struct.trend == "bearish" and (last.high or entry) >= e20 >= entry:
            stop = (last.high or entry) + last_atr * Decimal("0.5")
            return (
                "short",
                entry,
                stop,
                [f"Bearish pullback rejection at EMA20 ({e20:.2f})"],
                f"Close above swing high {stop:.2f}",
            )
        return None

    if setup_type == "momentum":
        if rsi14 is None or ema20 is None:
            return None
        if rsi14 >= 60 and float(entry) > ema20 and entry > (prev.high or entry):
            stop = entry - last_atr * Decimal("1.2")
            return (
                "long",
                entry,
                stop,
                [f"Momentum RSI={rsi14:.1f} breaking prior high"],
                f"Close below {stop:.2f}",
            )
        if rsi14 <= 40 and float(entry) < ema20 and entry < (prev.low or entry):
            stop = entry + last_atr * Decimal("1.2")
            return (
                "short",
                entry,
                stop,
                [f"Bearish momentum RSI={rsi14:.1f} breaking prior low"],
                f"Close above {stop:.2f}",
            )
        return None

    if setup_type == "reversal":
        for sig in struct.signals:
            if sig["kind"] in {"reversal", "false_breakout", "false_breakdown"}:
                if sig["direction"] == "bullish":
                    stop = (last.low or entry) - last_atr * Decimal("0.5")
                    return (
                        "long",
                        entry,
                        stop,
                        [f"Bullish {sig['kind']} signal"],
                        f"Break below {stop:.2f}",
                    )
                stop = (last.high or entry) + last_atr * Decimal("0.5")
                return (
                    "short",
                    entry,
                    stop,
                    [f"Bearish {sig['kind']} signal"],
                    f"Break above {stop:.2f}",
                )
        return None

    if setup_type == "gap_up_down":
        prev_close = prev.close or entry
        open_p = last.open or entry
        gap_pct = (open_p - prev_close) / prev_close * Decimal("100")
        if gap_pct >= Decimal("0.5") and entry > open_p:
            stop = min(open_p, entry - last_atr)
            return (
                "long",
                entry,
                stop,
                [f"Gap up {gap_pct:.2f}% holding above open"],
                f"Fill gap below {stop:.2f}",
            )
        if gap_pct <= Decimal("-0.5") and entry < open_p:
            stop = max(open_p, entry + last_atr)
            return (
                "short",
                entry,
                stop,
                [f"Gap down {gap_pct:.2f}% holding below open"],
                f"Reclaim gap above {stop:.2f}",
            )
        return None

    return None


def _has_gap_risk(bars: Sequence[Bar], stop_dist: Decimal) -> bool:
    last = bars[-1]
    bar_range = (last.high or Decimal("0")) - (last.low or Decimal("0"))
    if bar_range > 0 and stop_dist < bar_range * Decimal("0.5"):
        return True
    for idx in range(max(1, len(bars) - 5), len(bars)):
        prev_c = bars[idx - 1].close
        cur_o = bars[idx].open
        if prev_c is not None and cur_o is not None and abs(cur_o - prev_c) > stop_dist:
            return True
    return False


def _confidence_note(sample_size: int | None, min_sample_size: int) -> str:
    if sample_size is None or sample_size < min_sample_size:
        n = 0 if sample_size is None else sample_size
        return f"INSUFFICIENT DATA (sample_size={n} < {min_sample_size})"
    return f"Empirical sample_size={sample_size} (>= {min_sample_size})"


def _q(val: Decimal) -> Decimal:
    return val.quantize(Decimal("0.05"), rounding=ROUND_HALF_UP)
