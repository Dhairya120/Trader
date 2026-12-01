"""Strict multi-factor tip verification engine.

Refuses to issue a tip ('NO_CALL') whenever market data is not live (unless
practice mode is explicitly requested), market is closed, trend is sideways,
ADX is below threshold, indicators conflict, an unknown catalyst event is near,
or nearby S/R leaves insufficient Risk:Reward room.
"""

from __future__ import annotations

import calendar
import math
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from typing import Any

from options.analytics import bsm_price

HEADLINE_INDICES: tuple[tuple[str, str], ...] = (
    ("NSE", "NIFTY 50"),
    ("NSE", "NIFTY BANK"),
    ("BSE", "SENSEX"),
)

HIGHER_TIMEFRAME_MAP: dict[str, str] = {
    "1m": "5m",
    "3m": "15m",
    "5m": "15m",
    "15m": "1h",
    "30m": "4h",
    "1h": "1d",
    "4h": "1d",
    "1d": "1w",
}

MIN_ADX_STRENGTH = 20.0
MIN_BARS_REQUIRED = 50
MIN_CONFLUENCE_REQUIRED = 4
MIN_RISK_REWARD_RATIO = 1.5

DISCLAIMER = (
    "Verified mathematical & multi-indicator levels for research/simulation only — "
    "never guaranteed profit or SEBI-registered investment advice."
)


@dataclass(frozen=True)
class VerificationCheck:
    id: str
    label: str
    passed: bool
    detail: str


def _num(value: Any) -> float | None:
    if value is None:
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None


def _short_label(symbol: str) -> str:
    upper = symbol.strip().upper()
    if upper == "NIFTY 50":
        return "NIFTY"
    if upper == "NIFTY BANK":
        return "BANKNIFTY"
    return upper


def _strike_step(symbol: str) -> int:
    upper = symbol.strip().upper()
    if "BANK" in upper or "SENSEX" in upper:
        return 100
    if "NIFTY" in upper:
        return 50
    return 10


def _round_level(value: float, step: float = 0.05) -> float:
    return round(round(value / step) * step, 2)


def _last_weekday_of_month(year: int, month: int, weekday: int) -> datetime.date:
    last_day = calendar.monthrange(year, month)[1]
    d = datetime(year, month, last_day).date()
    while d.weekday() != weekday:
        d -= timedelta(days=1)
    return d


def next_index_expiry(tradingsymbol: str, now: datetime | None = None) -> dict[str, Any]:
    """Compute the upcoming F&O expiry date and DTE for NIFTY 50, NIFTY BANK, SENSEX, or stocks.

    Schedule (SEBI/NSE/BSE):
    - NIFTY 50: Weekly every Tuesday (weekday=1)
    - SENSEX: Weekly every Thursday (weekday=3)
    - NIFTY BANK & stocks: Monthly on last Tuesday of month (weekday=1)
    Rolls to the next expiry after 14:30 IST on expiry day to avoid late 0-DTE crush.
    """
    ref = now if now is not None else datetime.now()
    today = ref.date()
    upper = tradingsymbol.strip().upper()
    late_expiry_cutoff = ref.hour > 14 or (ref.hour == 14 and ref.minute >= 30)

    if "SENSEX" in upper:
        target_wd = 3  # Thursday
        expiry_type = "WEEKLY"
        delta = (target_wd - today.weekday()) % 7
        exp_date = today + timedelta(days=delta)
        rolled = False
        if delta == 0 and late_expiry_cutoff:
            exp_date = exp_date + timedelta(days=7)
            rolled = True
    elif "NIFTY" in upper and "BANK" not in upper:
        target_wd = 1  # Tuesday
        expiry_type = "WEEKLY"
        delta = (target_wd - today.weekday()) % 7
        exp_date = today + timedelta(days=delta)
        rolled = False
        if delta == 0 and late_expiry_cutoff:
            exp_date = exp_date + timedelta(days=7)
            rolled = True
    else:
        target_wd = 1  # Last Tuesday (NIFTY BANK / equities)
        expiry_type = "MONTHLY"
        exp_date = _last_weekday_of_month(today.year, today.month, target_wd)
        rolled = False
        if exp_date < today or (exp_date == today and late_expiry_cutoff):
            next_month = 1 if today.month == 12 else today.month + 1
            next_year = today.year + 1 if today.month == 12 else today.year
            exp_date = _last_weekday_of_month(next_year, next_month, target_wd)
            if exp_date == today:
                rolled = True

    dte_days = max(0, (exp_date - today).days)
    is_expiry_day = dte_days == 0
    if is_expiry_day:
        # Approximate remaining session fraction down to 0.25d for BSM stability
        close_dt = ref.replace(hour=15, minute=30, second=0, microsecond=0)
        rem_hours = max(0.5, (close_dt - ref).total_seconds() / 3600.0)
        bsm_dte = max(0.25, rem_hours / 24.0)
        dte_tag = "0 DTE · EXPIRY TODAY"
    else:
        bsm_dte = float(dte_days)
        dte_tag = f"{dte_days}d left"

    date_short = exp_date.strftime("%d %b")
    return {
        "expiry_date": exp_date.isoformat(),
        "expiry_short": date_short,
        "expiry_label": f"{date_short} ({expiry_type.title()} · {dte_tag})",
        "expiry_type": expiry_type,
        "days_to_expiry": round(bsm_dte, 2),
        "dte_days": dte_days,
        "is_expiry_day": is_expiry_day,
        "rolled_next": rolled,
    }


def _nearest_barrier(
    spot: float,
    zones: list[dict[str, Any]],
    direction: str,
    min_gap: float = 0.0,
) -> float | None:
    """Return nearest support (for SELL/PE) or resistance (for BUY/CE) level ahead of entry."""
    candidates: list[float] = []
    for z in zones:
        lvl = _num(z.get("level"))
        if lvl is None:
            continue
        if direction == "BUY" and lvl > spot + min_gap:
            candidates.append(lvl)
        elif direction == "SELL" and lvl < spot - min_gap:
            candidates.append(lvl)
    if not candidates:
        return None
    return min(candidates) if direction == "BUY" else max(candidates)


def verify_tip_candidate(
    *,
    exchange: str,
    tradingsymbol: str,
    timeframe: str,
    mode: str,
    spot: float | None,
    freshness: str,
    session_state: str,
    bar_count: int,
    indicators: dict[str, Any],
    structure: dict[str, Any],
    higher_tf_trend: str | None = None,
    events: dict[str, Any] | None = None,
    news_tilt: dict[str, Any] | None = None,
    option_rate: float = 0.065,
    option_vol: float = 0.14,
    days_to_expiry: float | None = None,
    allow_simulated: bool = False,
    allow_moderate_risk: bool = False,
    now: datetime | None = None,
    option_chain_lookup: Callable[[str, str, str, int, str], dict[str, Any] | None] | None = None,
) -> dict[str, Any]:
    """Run all market & technical verification gates before permitting a tip card."""
    ex_clean = exchange.strip().upper()
    sym_clean = tradingsymbol.strip().upper()
    mode_clean = "SPOT" if mode.strip().upper() == "SPOT" else "FNO"
    expiry_info = next_index_expiry(sym_clean, now=now)
    effective_dte = (
        days_to_expiry if days_to_expiry is not None else float(expiry_info["days_to_expiry"])
    )
    checks: list[VerificationCheck] = []

    # 1. Data freshness gate (refuse simulated/stale unless explicit practice mode)
    is_practice = allow_simulated and freshness == "SIMULATED"
    live_ok = freshness == "LIVE" or is_practice
    checks.append(
        VerificationCheck(
            id="live_data",
            label="Live Market Feed",
            passed=live_ok,
            detail=(
                "LIVE market quote verified"
                if freshness == "LIVE"
                else (
                    "SIMULATED practice feed (not real money)"
                    if is_practice
                    else f"Feed is {freshness} — live NSE/BSE quote required to prevent bad fills"
                )
            ),
        )
    )

    # 2. Session open gate (only required when not in explicit practice mode)
    session_ok = is_practice or session_state in ("OPEN", "SPECIAL_SESSION")
    checks.append(
        VerificationCheck(
            id="market_session",
            label="Market Session",
            passed=session_ok,
            detail=(
                f"Session {session_state}"
                if session_ok
                else f"Market is {session_state} — no intraday calls outside trading hours"
            ),
        )
    )

    # 3. History & indicator readiness
    ema20_entry = indicators.get("ema_20", {})
    ema50_entry = indicators.get("ema_50", {})
    rsi_entry = indicators.get("rsi_14", {})
    macd_entry = indicators.get("macd", {})
    st_entry = indicators.get("supertrend", {})
    adx_entry = indicators.get("adx_14", {})
    atr_entry = indicators.get("atr_14", {})

    ema20 = _num(ema20_entry.get("value")) if ema20_entry.get("status") == "ok" else None
    ema50 = _num(ema50_entry.get("value")) if ema50_entry.get("status") == "ok" else None
    rsi = _num(rsi_entry.get("value")) if rsi_entry.get("status") == "ok" else None
    macd_val = _num(macd_entry.get("value")) if macd_entry.get("status") == "ok" else None
    macd_sig = _num(macd_entry.get("signal")) if macd_entry.get("status") == "ok" else None
    macd_hist = _num(macd_entry.get("histogram")) if macd_entry.get("status") == "ok" else None
    st_dir = st_entry.get("direction") if st_entry.get("status") == "ok" else None
    adx_val = _num(adx_entry.get("value")) if adx_entry.get("status") == "ok" else None
    plus_di = _num(adx_entry.get("plus_di")) if adx_entry.get("status") == "ok" else None
    minus_di = _num(adx_entry.get("minus_di")) if adx_entry.get("status") == "ok" else None
    atr_val = _num(atr_entry.get("value")) if atr_entry.get("status") == "ok" else None

    history_ok = (
        spot is not None
        and math.isfinite(spot)
        and spot > 0
        and bar_count >= MIN_BARS_REQUIRED
        and all(
            v is not None
            for v in (ema20, ema50, rsi, macd_val, macd_sig, macd_hist, adx_val, atr_val)
        )
        and st_dir in ("bullish", "bearish")
    )
    checks.append(
        VerificationCheck(
            id="candle_history",
            label="Indicator History",
            passed=history_ok,
            detail=(
                f"{bar_count} bars & all 7 core indicators ready"
                if history_ok
                else (
                    f"Need >= {MIN_BARS_REQUIRED} bars & valid EMA/RSI/MACD/Supertrend/ADX/ATR "
                    f"(got {bar_count} bars)"
                )
            ),
        )
    )

    # 4. Trend direction & higher-timeframe alignment
    trend = str(structure.get("trend") or "sideways").lower()
    expected_dir: str | None = (
        "BUY"
        if trend in ("uptrend", "bullish")
        else ("SELL" if trend in ("downtrend", "bearish") else None)
    )
    htf_norm = str(higher_tf_trend or "").lower()
    htf_is_bull = htf_norm in ("uptrend", "bullish")
    htf_is_bear = htf_norm in ("downtrend", "bearish")
    htf_conflict = (expected_dir == "BUY" and htf_is_bear) or (
        expected_dir == "SELL" and htf_is_bull
    )
    trend_ok = expected_dir is not None and not htf_conflict
    checks.append(
        VerificationCheck(
            id="trend_direction",
            label="Trend & Higher-TF",
            passed=trend_ok,
            detail=(
                f"{trend} confirmed" + (f" (higher TF: {htf_norm})" if htf_norm else "")
                if trend_ok
                else (
                    f"Higher timeframe ({htf_norm}) opposes {trend} — conflict"
                    if htf_conflict
                    else "Market structure is sideways — do not force a directional call"
                )
            ),
        )
    )

    # 5. ADX trend strength
    adx_ok = adx_val is not None and adx_val >= MIN_ADX_STRENGTH
    checks.append(
        VerificationCheck(
            id="trend_strength_adx",
            label="Trend Strength (ADX)",
            passed=adx_ok,
            detail=(
                f"ADX {adx_val:.1f} >= {MIN_ADX_STRENGTH:.0f}"
                if adx_val is not None and adx_ok
                else (
                    f"ADX {adx_val:.1f} < {MIN_ADX_STRENGTH:.0f} "
                    "(choppy/weak trend — high false-breakout risk)"
                    if adx_val is not None
                    else "ADX unavailable"
                )
            ),
        )
    )

    # 6. Multi-indicator confluence (needs >= 4 of 5 checks aligned)
    confluence_hits = 0
    confluence_notes: list[str] = []
    macd_bull = (
        macd_val is not None
        and macd_sig is not None
        and macd_hist is not None
        and macd_val > macd_sig
        and macd_hist > 0
    )
    macd_bear = (
        macd_val is not None
        and macd_sig is not None
        and macd_hist is not None
        and macd_val < macd_sig
        and macd_hist < 0
    )
    if expected_dir and spot is not None and ema20 is not None and ema50 is not None:
        if expected_dir == "BUY":
            if spot > ema20 > ema50:
                confluence_hits += 1
                confluence_notes.append("EMA20>EMA50")
            if st_dir == "bullish":
                confluence_hits += 1
                confluence_notes.append("Supertrend+")
            if macd_bull:
                confluence_hits += 1
                confluence_notes.append("MACD+")
            if rsi is not None and 48.0 <= rsi <= 72.0:
                confluence_hits += 1
                confluence_notes.append(f"RSI {rsi:.1f}")
            if plus_di is not None and minus_di is not None and plus_di > minus_di:
                confluence_hits += 1
                confluence_notes.append("+DI>-DI")
        else:
            if spot < ema20 < ema50:
                confluence_hits += 1
                confluence_notes.append("EMA20<EMA50")
            if st_dir == "bearish":
                confluence_hits += 1
                confluence_notes.append("Supertrend-")
            if macd_bear:
                confluence_hits += 1
                confluence_notes.append("MACD-")
            if rsi is not None and 28.0 <= rsi <= 52.0:
                confluence_hits += 1
                confluence_notes.append(f"RSI {rsi:.1f}")
            if plus_di is not None and minus_di is not None and minus_di > plus_di:
                confluence_hits += 1
                confluence_notes.append("-DI>+DI")

    confluence_ok = expected_dir is not None and confluence_hits >= MIN_CONFLUENCE_REQUIRED
    checks.append(
        VerificationCheck(
            id="indicator_confluence",
            label="Indicator Confluence",
            passed=confluence_ok,
            detail=(
                f"{confluence_hits}/5 aligned ({', '.join(confluence_notes) or 'none'})"
                if expected_dir
                else "Cannot score alignment without clear trend"
            ),
        )
    )

    # 7. Event catalyst & breaking news conflict gate
    # Only block for an actual event inside the intraday horizon window
    ev = events or {}
    event_window = bool(ev.get("event_in_horizon_window"))
    tilt_val = _num((news_tilt or {}).get("tilt"))
    news_conflict = tilt_val is not None and (
        (expected_dir == "BUY" and tilt_val <= -0.35)
        or (expected_dir == "SELL" and tilt_val >= 0.35)
    )
    catalyst_ok = not event_window and not news_conflict
    checks.append(
        VerificationCheck(
            id="event_catalyst_safety",
            label="Event & News Safety",
            passed=catalyst_ok,
            detail=(
                "No conflicting macro event or opposing breaking news"
                if catalyst_ok
                else (
                    f"Active news tilt ({tilt_val:+.2f}) conflicts with {expected_dir}"
                    if news_conflict and tilt_val is not None
                    else (
                        "Major / unverified catalyst inside trading window — "
                        "avoid surprise gap/spike risk"
                    )
                )
            ),
        )
    )

    # 8. Risk-Reward & S/R room gate
    rr_ok = False
    rr_ratio: float | None = None
    barrier_detail = "Need clear trend and ATR to measure S/R room"
    if expected_dir and spot is not None and atr_val is not None and atr_val > 0:
        stop_dist = atr_val * 1.2
        t1_dist = atr_val * 1.8
        zones = (
            structure.get("resistance_zones", [])
            if expected_dir == "BUY"
            else structure.get("support_zones", [])
        )
        barrier = _nearest_barrier(spot, zones, expected_dir, min_gap=atr_val * 0.35)
        room = abs(barrier - spot) if barrier is not None else t1_dist * 1.5
        effective_target_dist = min(t1_dist, room) if barrier is not None else t1_dist
        rr_ratio = round(effective_target_dist / stop_dist, 2) if stop_dist > 0 else 0.0
        rr_ok = rr_ratio >= MIN_RISK_REWARD_RATIO
        barrier_detail = (
            f"R:R 1:{rr_ratio:.2f} (next S/R @ {barrier:.2f})"
            if barrier is not None
            else f"R:R 1:{rr_ratio:.2f} (no immediate S/R barrier)"
        )
        if not rr_ok:
            barrier_detail = (
                f"Low R:R 1:{rr_ratio:.2f} < 1:{MIN_RISK_REWARD_RATIO:.1f} — "
                "nearest S/R barrier too close"
            )
    checks.append(
        VerificationCheck(
            id="risk_reward_room",
            label="S/R Room & R:R",
            passed=rr_ok,
            detail=barrier_detail,
        )
    )

    all_passed = all(c.passed for c in checks)
    failed = [c for c in checks if not c.passed]

    # Moderate-risk allowance: all 6 hard safety gates pass, and soft gates
    # (ADX >= 15 and R:R >= 1.2) are borderline rather than broken.
    hard_gate_ids = {
        "live_data",
        "market_session",
        "candle_history",
        "trend_direction",
        "indicator_confluence",
        "event_catalyst_safety",
    }
    hard_ok = all(c.passed for c in checks if c.id in hard_gate_ids)
    adx_soft_ok = adx_val is not None and adx_val >= 15.0
    rr_soft_ok = rr_ratio is not None and rr_ratio >= 1.2
    moderate_ok = (
        not all_passed
        and allow_moderate_risk
        and hard_ok
        and adx_soft_ok
        and rr_soft_ok
    )

    risk_notes: list[str] = []
    if moderate_ok:
        for c in failed:
            risk_notes.append(f"{c.label}: {c.detail}")
    risk_note = "; ".join(risk_notes)

    if (
        (not all_passed and not moderate_ok)
        or spot is None
        or atr_val is None
        or expected_dir is None
    ):
        reason_text = "; ".join(f"{c.label}: {c.detail}" for c in failed[:3])
        return {
            "exchange": ex_clean,
            "tradingsymbol": sym_clean,
            "short_name": _short_label(sym_clean),
            "timeframe": timeframe,
            "mode": mode_clean,
            "verdict": "NO_CALL",
            "is_verified": False,
            "is_practice": is_practice,
            "risk_level": "BLOCKED",
            "risk_note": reason_text,
            "spot": spot,
            "freshness": freshness,
            "session_state": session_state,
            "confluence_score": f"{confluence_hits}/5",
            "risk_reward": rr_ratio,
            "expiry_date": expiry_info["expiry_date"],
            "expiry_label": expiry_info["expiry_label"],
            "expiry_type": expiry_info["expiry_type"],
            "dte_days": expiry_info["dte_days"],
            "is_expiry_day": expiry_info["is_expiry_day"],
            "summary": (
                f"NO TIP on {_short_label(sym_clean)} — "
                f"verification failed ({len(failed)}/{len(checks)} gates blocked). "
                "Wait and protect capital."
            ),
            "reason": reason_text,
            "checks": [asdict(c) for c in checks],
            "tip": None,
            "disclaimer": DISCLAIMER,
        }

    created_ist = (
        now.strftime("%I:%M %p").lstrip("0")
        if now is not None
        else datetime.now().strftime("%I:%M %p").lstrip("0")
    )
    expiry_note = " · 0-DTE Expiry Day" if expiry_info["is_expiry_day"] else ""
    basis = (
        f"{confluence_hits}/5 aligned ({', '.join(confluence_notes[:3])}) · "
        f"ADX {adx_val:.1f} · R:R 1:{rr_ratio:.1f}{expiry_note}"
    )

    if mode_clean == "FNO":
        opt_type = "CE" if expected_dir == "BUY" else "PE"
        step = _strike_step(sym_clean)
        strike = int(round(spot / step) * step)
        live_opt = (
            option_chain_lookup(
                ex_clean,
                sym_clean,
                str(expiry_info["expiry_date"]),
                strike,
                opt_type,
            )
            if option_chain_lookup is not None
            else None
        )
        live_ltp = _num(live_opt.get("ltp")) if isinstance(live_opt, dict) else None
        live_delta = _num(live_opt.get("delta")) if isinstance(live_opt, dict) else None
        delta_abs = abs(live_delta) if live_delta is not None and abs(live_delta) > 0.1 else 0.52

        if live_ltp is not None and live_ltp > 0:
            fair_prem = live_ltp
            price_source = "LIVE_OPTION_CHAIN"
        else:
            ttm = max(effective_dte, 0.25) / 365.0
            fair_prem = bsm_price(
                spot=spot,
                strike=float(strike),
                ttm_years=ttm,
                rate=option_rate,
                vol=option_vol,
                option_type=opt_type,
            )
            price_source = "BSM_ESTIMATE"

        # Scale option entry band, target & SL from real delta * ATR move around live LTP
        prem_atr = max(fair_prem * 0.12, atr_val * delta_abs)
        entry_low = round(max(5.0, fair_prem - prem_atr * 0.12), 1)
        entry_high = round(fair_prem + max(2.0, prem_atr * 0.18), 1)
        targets = [
            round(entry_high + prem_atr * 1.4, 1),
            round(entry_high + prem_atr * 2.2, 1),
            round(entry_high + prem_atr * 3.2, 1),
        ]
        sl = round(max(2.0, entry_low - prem_atr * 0.85), 1)
        tip_specific = {
            "contractLabel": f"{_short_label(sym_clean)} {strike} {opt_type}",
            "optionType": opt_type,
            "strike": strike,
            "direction": "BUY",
            "priceSource": price_source,
        }
    else:
        sign = 1.0 if expected_dir == "BUY" else -1.0
        entry_low = _round_level(spot)
        entry_high = _round_level(spot + sign * atr_val * 0.15)
        targets = [
            _round_level(spot + sign * atr_val * 1.8),
            _round_level(spot + sign * atr_val * 2.6),
            _round_level(spot + sign * atr_val * 3.5),
        ]
        sl = _round_level(spot - sign * atr_val * 1.2)
        tip_specific = {
            "contractLabel": f"{_short_label(sym_clean)} {expected_dir}",
            "optionType": "SPOT",
            "direction": expected_dir,
        }

    tip_payload = {
        "exchange": ex_clean,
        "tradingsymbol": sym_clean,
        **tip_specific,
        "entryLow": entry_low,
        "entryHigh": entry_high,
        "targets": targets,
        "stopLoss": sl,
        "createdAtIst": created_ist,
        "timeframe": timeframe,
        "basis": basis,
        "confluenceScore": f"{confluence_hits}/5",
        "riskReward": rr_ratio,
        "expiryDate": expiry_info["expiry_date"],
        "expiryLabel": expiry_info["expiry_label"],
        "expiryType": expiry_info["expiry_type"],
        "dteDays": expiry_info["dte_days"],
        "isExpiryDay": expiry_info["is_expiry_day"],
        "riskLevel": "MODERATE" if moderate_ok else "LOW",
        "riskNote": risk_note,
        "isSimulated": freshness == "SIMULATED",
    }

    verdict = (
        "PRACTICE_TIP"
        if is_practice
        else ("MODERATE_RISK_TIP" if moderate_ok else "VERIFIED_TIP")
    )
    risk_level = "MODERATE" if moderate_ok else "LOW"
    if is_practice:
        summary_msg = (
            f"PRACTICE SETUP on {_short_label(sym_clean)} "
            "(simulated price, technical gates passed)"
        )
    elif moderate_ok:
        summary_msg = (
            f"MODERATE RISK SETUP on {_short_label(sym_clean)} — "
            f"{len(checks) - len(failed)}/{len(checks)} gates passed (use smaller lot & strict SL)"
        )
    else:
        summary_msg = (
            f"VERIFIED SETUP on {_short_label(sym_clean)} — "
            f"all {len(checks)}/{len(checks)} gates passed"
        )

    return {
        "exchange": ex_clean,
        "tradingsymbol": sym_clean,
        "short_name": _short_label(sym_clean),
        "timeframe": timeframe,
        "mode": mode_clean,
        "verdict": verdict,
        "is_verified": not is_practice and not moderate_ok,
        "is_practice": is_practice,
        "risk_level": risk_level,
        "risk_note": risk_note,
        "spot": spot,
        "freshness": freshness,
        "session_state": session_state,
        "confluence_score": f"{confluence_hits}/5",
        "risk_reward": rr_ratio,
        "expiry_date": expiry_info["expiry_date"],
        "expiry_label": expiry_info["expiry_label"],
        "expiry_type": expiry_info["expiry_type"],
        "dte_days": expiry_info["dte_days"],
        "is_expiry_day": expiry_info["is_expiry_day"],
        "summary": summary_msg,
        "reason": "",
        "checks": [asdict(c) for c in checks],
        "tip": tip_payload,
        "disclaimer": DISCLAIMER,
    }
