"""Pure in-house technical indicators. Insufficient history returns insufficient data."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal

from ingest.candles import Bar, series_volume_freshness
from market.session import IST


@dataclass(frozen=True)
class BollingerPoint:
    upper: float
    middle: float
    lower: float
    bandwidth: float
    pct_b: float | None


@dataclass(frozen=True)
class MacdPoint:
    macd: float
    signal: float | None
    histogram: float | None


@dataclass(frozen=True)
class SupertrendPoint:
    value: float
    direction: str  # bullish | bearish


@dataclass(frozen=True)
class AdxPoint:
    adx: float | None
    plus_di: float
    minus_di: float


@dataclass(frozen=True)
class StochRsiPoint:
    k: float
    d: float | None


def valid_bars(bars: Sequence[Bar]) -> list[Bar]:
    return [
        bar
        for bar in bars
        if not bar.is_gap
        and bar.open is not None
        and bar.high is not None
        and bar.low is not None
        and bar.close is not None
    ]


def _f(value: Decimal | float | None) -> float:
    return float(value) if value is not None else 0.0


def sma(values: Sequence[float], period: int) -> list[float | None]:
    if period <= 0:
        raise ValueError("period must be positive")
    out: list[float | None] = [None] * len(values)
    if len(values) < period:
        return out
    window_sum = sum(values[:period])
    out[period - 1] = window_sum / period
    for idx in range(period, len(values)):
        window_sum += values[idx] - values[idx - period]
        out[idx] = window_sum / period
    return out


def ema(values: Sequence[float], period: int) -> list[float | None]:
    if period <= 0:
        raise ValueError("period must be positive")
    out: list[float | None] = [None] * len(values)
    if len(values) < period:
        return out
    k = 2.0 / (period + 1)
    prev = sum(values[:period]) / period
    out[period - 1] = prev
    for idx in range(period, len(values)):
        prev = values[idx] * k + prev * (1.0 - k)
        out[idx] = prev
    return out


def rsi(closes: Sequence[float], period: int = 14) -> list[float | None]:
    if period <= 0:
        raise ValueError("period must be positive")
    out: list[float | None] = [None] * len(closes)
    if len(closes) <= period:
        return out
    gains = [max(0.0, closes[i] - closes[i - 1]) for i in range(1, period + 1)]
    losses = [max(0.0, closes[i - 1] - closes[i]) for i in range(1, period + 1)]
    avg_gain = sum(gains) / period
    avg_loss = sum(losses) / period
    out[period] = _rsi_value(avg_gain, avg_loss)
    for idx in range(period + 1, len(closes)):
        delta = closes[idx] - closes[idx - 1]
        gain = max(0.0, delta)
        loss = max(0.0, -delta)
        avg_gain = (avg_gain * (period - 1) + gain) / period
        avg_loss = (avg_loss * (period - 1) + loss) / period
        out[idx] = _rsi_value(avg_gain, avg_loss)
    return out


def _rsi_value(avg_gain: float, avg_loss: float) -> float:
    if avg_loss == 0.0:
        return 100.0 if avg_gain > 0.0 else 50.0
    if avg_gain == 0.0:
        return 0.0
    rs = avg_gain / avg_loss
    return 100.0 - (100.0 / (1.0 + rs))


def macd(
    closes: Sequence[float],
    fast: int = 12,
    slow: int = 26,
    signal: int = 9,
) -> list[MacdPoint | None]:
    ema_fast = ema(closes, fast)
    ema_slow = ema(closes, slow)
    line: list[float | None] = [
        (f - s) if f is not None and s is not None else None
        for f, s in zip(ema_fast, ema_slow, strict=True)
    ]
    valid_indices = [i for i, v in enumerate(line) if v is not None]
    valid_vals = [line[i] for i in valid_indices if line[i] is not None]
    sig_vals = ema([v for v in valid_vals if v is not None], signal)
    sig_map = {idx: sig for idx, sig in zip(valid_indices, sig_vals, strict=True)}
    out: list[MacdPoint | None] = [None] * len(closes)
    for i, m in enumerate(line):
        if m is None:
            continue
        s = sig_map.get(i)
        out[i] = MacdPoint(macd=m, signal=s, histogram=(m - s) if s is not None else None)
    return out


def session_vwap(bars: Sequence[Bar]) -> list[float | None]:
    """Session-anchored VWAP resetting each IST trading date.

    Returns None when volume is unavailable (e.g. indices) rather than estimating.
    """
    out: list[float | None] = [None] * len(bars)
    current_day = None
    cum_pv = 0.0
    cum_vol = 0.0
    for idx, bar in enumerate(bars):
        if bar.is_gap or bar.high is None or bar.low is None or bar.close is None:
            continue
        day = bar.open_time.astimezone(IST).date()
        if day != current_day:
            current_day = day
            cum_pv = 0.0
            cum_vol = 0.0
        if bar.volume is None:
            continue
        vol = _f(bar.volume)
        if vol < 0:
            continue
        typical = (_f(bar.high) + _f(bar.low) + _f(bar.close)) / 3.0
        cum_pv += typical * vol
        cum_vol += vol
        if cum_vol > 0:
            out[idx] = cum_pv / cum_vol
    return out


def bollinger(
    closes: Sequence[float],
    period: int = 20,
    num_std: float = 2.0,
) -> list[BollingerPoint | None]:
    out: list[BollingerPoint | None] = [None] * len(closes)
    if len(closes) < period:
        return out
    for idx in range(period - 1, len(closes)):
        window = closes[idx - period + 1 : idx + 1]
        mean = sum(window) / period
        var = sum((x - mean) ** 2 for x in window) / period
        std = math.sqrt(var)
        upper = mean + num_std * std
        lower = mean - num_std * std
        bw = (upper - lower) / mean if mean != 0 else 0.0
        pct_b = (closes[idx] - lower) / (upper - lower) if upper != lower else None
        out[idx] = BollingerPoint(
            upper=upper,
            middle=mean,
            lower=lower,
            bandwidth=bw,
            pct_b=pct_b,
        )
    return out


def atr(bars: Sequence[Bar], period: int = 14) -> list[float | None]:
    out: list[float | None] = [None] * len(bars)
    if len(bars) <= period:
        return out
    trs: list[float] = []
    for idx in range(1, len(bars)):
        cur = bars[idx]
        prev = bars[idx - 1]
        high = _f(cur.high)
        low = _f(cur.low)
        prev_close = _f(prev.close)
        tr = max(high - low, abs(high - prev_close), abs(low - prev_close))
        trs.append(tr)
    if len(trs) < period:
        return out
    prev_atr = sum(trs[:period]) / period
    out[period] = prev_atr
    for idx in range(period, len(trs)):
        prev_atr = (prev_atr * (period - 1) + trs[idx]) / period
        out[idx + 1] = prev_atr
    return out


def supertrend(
    bars: Sequence[Bar],
    period: int = 10,
    multiplier: float = 3.0,
) -> list[SupertrendPoint | None]:
    atr_vals = atr(bars, period)
    out: list[SupertrendPoint | None] = [None] * len(bars)
    final_upper: float | None = None
    final_lower: float | None = None
    direction = "bullish"
    for idx, bar in enumerate(bars):
        a = atr_vals[idx]
        if a is None:
            continue
        hl2 = (_f(bar.high) + _f(bar.low)) / 2.0
        basic_upper = hl2 + multiplier * a
        basic_lower = hl2 - multiplier * a
        close = _f(bar.close)
        if final_upper is None or final_lower is None:
            final_upper = basic_upper
            final_lower = basic_lower
            direction = "bullish" if close >= final_lower else "bearish"
            val = final_lower if direction == "bullish" else final_upper
            out[idx] = SupertrendPoint(value=val, direction=direction)
            continue
        prev_close = _f(bars[idx - 1].close)
        final_upper = (
            basic_upper
            if basic_upper < final_upper or prev_close > final_upper
            else final_upper
        )
        final_lower = (
            basic_lower
            if basic_lower > final_lower or prev_close < final_lower
            else final_lower
        )
        if direction == "bullish" and close < final_lower:
            direction = "bearish"
        elif direction == "bearish" and close > final_upper:
            direction = "bullish"
        val = final_lower if direction == "bullish" else final_upper
        out[idx] = SupertrendPoint(value=val, direction=direction)
    return out


def adx(bars: Sequence[Bar], period: int = 14) -> list[AdxPoint | None]:
    out: list[AdxPoint | None] = [None] * len(bars)
    if len(bars) <= period * 2:
        return out
    tr_list: list[float] = []
    pdm_list: list[float] = []
    mdm_list: list[float] = []
    for i in range(1, len(bars)):
        cur, prev = bars[i], bars[i - 1]
        up_move = _f(cur.high) - _f(prev.high)
        down_move = _f(prev.low) - _f(cur.low)
        pdm = up_move if up_move > down_move and up_move > 0 else 0.0
        mdm = down_move if down_move > up_move and down_move > 0 else 0.0
        tr = max(
            _f(cur.high) - _f(cur.low),
            abs(_f(cur.high) - _f(prev.close)),
            abs(_f(cur.low) - _f(prev.close)),
        )
        tr_list.append(tr)
        pdm_list.append(pdm)
        mdm_list.append(mdm)
    sm_tr = sum(tr_list[:period])
    sm_pdm = sum(pdm_list[:period])
    sm_mdm = sum(mdm_list[:period])
    dx_vals: list[tuple[int, float, float, float]] = []
    for idx in range(period - 1, len(tr_list)):
        if idx > period - 1:
            sm_tr = sm_tr - (sm_tr / period) + tr_list[idx]
            sm_pdm = sm_pdm - (sm_pdm / period) + pdm_list[idx]
            sm_mdm = sm_mdm - (sm_mdm / period) + mdm_list[idx]
        pdi = 100.0 * (sm_pdm / sm_tr) if sm_tr > 0 else 0.0
        mdi = 100.0 * (sm_mdm / sm_tr) if sm_tr > 0 else 0.0
        dx = 100.0 * abs(pdi - mdi) / (pdi + mdi) if (pdi + mdi) > 0 else 0.0
        bar_idx = idx + 1
        dx_vals.append((bar_idx, pdi, mdi, dx))
        if len(dx_vals) < period:
            out[bar_idx] = AdxPoint(adx=None, plus_di=pdi, minus_di=mdi)
        elif len(dx_vals) == period:
            adx_val = sum(item[3] for item in dx_vals) / period
            out[bar_idx] = AdxPoint(adx=adx_val, plus_di=pdi, minus_di=mdi)
        else:
            prev_adx = out[bar_idx - 1].adx if out[bar_idx - 1] is not None else 0.0
            adx_val = ((prev_adx or 0.0) * (period - 1) + dx) / period
            out[bar_idx] = AdxPoint(adx=adx_val, plus_di=pdi, minus_di=mdi)
    return out


def stoch_rsi(
    closes: Sequence[float],
    rsi_period: int = 14,
    stoch_period: int = 14,
    k_smooth: int = 3,
    d_smooth: int = 3,
) -> list[StochRsiPoint | None]:
    rsi_vals = rsi(closes, rsi_period)
    raw_indices = [i for i, v in enumerate(rsi_vals) if v is not None]
    raw_rsi = [rsi_vals[i] for i in raw_indices if rsi_vals[i] is not None]
    raw_stoch: list[float] = []
    stoch_indices: list[int] = []
    for pos in range(stoch_period - 1, len(raw_rsi)):
        win = raw_rsi[pos - stoch_period + 1 : pos + 1]
        lo = min(win)
        hi = max(win)
        val = 50.0 if hi == lo else ((raw_rsi[pos] - lo) / (hi - lo)) * 100.0
        raw_stoch.append(val)
        stoch_indices.append(raw_indices[pos])
    k_vals = sma(raw_stoch, k_smooth)
    k_clean = [(idx, k) for idx, k in zip(stoch_indices, k_vals, strict=True) if k is not None]
    d_vals = sma([item[1] for item in k_clean], d_smooth)
    out: list[StochRsiPoint | None] = [None] * len(closes)
    for (idx, k), d in zip(k_clean, d_vals, strict=True):
        out[idx] = StochRsiPoint(k=k, d=d)
    return out


def fibonacci_retracement(bars: Sequence[Bar], lookback: int = 50) -> dict | None:
    clean = valid_bars(bars)[-lookback:]
    if len(clean) < 5:
        return None
    hi_idx = max(range(len(clean)), key=lambda i: _f(clean[i].high))
    lo_idx = min(range(len(clean)), key=lambda i: _f(clean[i].low))
    high = _f(clean[hi_idx].high)
    low = _f(clean[lo_idx].low)
    if high <= low:
        return None
    span = high - low
    trend = "uptrend" if lo_idx < hi_idx else "downtrend"
    ratios = ("0.0", "0.236", "0.382", "0.5", "0.618", "0.786", "1.0")
    levels: dict[str, str] = {}
    for ratio in ratios:
        r = float(ratio)
        price = high - span * r if trend == "uptrend" else low + span * r
        levels[ratio] = f"{price:.2f}"
    return {
        "status": "ok",
        "trend": trend,
        "swing_high": f"{high:.2f}",
        "swing_low": f"{low:.2f}",
        "lookback": len(clean),
        "levels": levels,
    }


def _fmt(val: float | None, decimals: int = 2) -> str | None:
    if val is None or math.isnan(val) or math.isinf(val):
        return None
    return f"{val:.{decimals}f}"


def compute_indicators(
    bars: Sequence[Bar],
    *,
    sma_period: int = 20,
) -> dict[str, dict]:
    """Compute all PRD §6 indicators with explicit 'insufficient data' status."""
    clean = valid_bars(bars)
    closes = [_f(bar.close) for bar in clean]
    n = len(clean)
    as_of = clean[-1].open_time.isoformat() if clean else None

    def _scalar(
        name: str,
        val: float | None,
        required: int,
        extra: dict | None = None,
    ) -> dict:
        if val is None:
            return {
                "name": name,
                "status": "insufficient data",
                "value": None,
                "required_bars": required,
                "available_bars": n,
                "as_of": as_of,
            }
        payload: dict = {
            "name": name,
            "status": "ok",
            "value": _fmt(val),
            "available_bars": n,
            "as_of": as_of,
        }
        if extra:
            payload.update(extra)
        return payload

    out: dict[str, dict] = {}
    for period in (9, 20, 50, 100, 200):
        series = ema(closes, period)
        out[f"ema_{period}"] = _scalar(f"EMA {period}", series[-1] if series else None, period)

    sma_series = sma(closes, sma_period)
    out[f"sma_{sma_period}"] = _scalar(
        f"SMA {sma_period}", sma_series[-1] if sma_series else None, sma_period
    )

    rsi_series = rsi(closes, 14)
    out["rsi_14"] = _scalar("RSI 14", rsi_series[-1] if rsi_series else None, 15)

    macd_series = macd(closes)
    last_macd = macd_series[-1] if macd_series else None
    if last_macd is None or last_macd.signal is None or last_macd.histogram is None:
        out["macd"] = {
            "name": "MACD (12,26,9)",
            "status": "insufficient data",
            "value": None,
            "required_bars": 34,
            "available_bars": n,
            "as_of": as_of,
        }
    else:
        out["macd"] = {
            "name": "MACD (12,26,9)",
            "status": "ok",
            "value": _fmt(last_macd.macd),
            "signal": _fmt(last_macd.signal),
            "histogram": _fmt(last_macd.histogram),
            "available_bars": n,
            "as_of": as_of,
        }

    vwap_series = session_vwap(clean)
    vwap_freshness = series_volume_freshness(clean)
    last_vwap = vwap_series[-1] if vwap_series else None
    if last_vwap is None:
        out["vwap"] = {
            "name": "Session VWAP",
            "status": "insufficient data",
            "reason": "Volume unavailable or no session bars",
            "value": None,
            "volume_freshness": vwap_freshness,
            "available_bars": n,
            "as_of": as_of,
        }
    else:
        out["vwap"] = {
            "name": "Session VWAP",
            "status": "ok",
            "value": _fmt(last_vwap),
            "volume_freshness": vwap_freshness,
            "available_bars": n,
            "as_of": as_of,
        }

    bb_series = bollinger(closes, 20, 2.0)
    last_bb = bb_series[-1] if bb_series else None
    if last_bb is None:
        out["bollinger_20"] = {
            "name": "Bollinger Bands (20,2)",
            "status": "insufficient data",
            "value": None,
            "required_bars": 20,
            "available_bars": n,
            "as_of": as_of,
        }
    else:
        out["bollinger_20"] = {
            "name": "Bollinger Bands (20,2)",
            "status": "ok",
            "upper": _fmt(last_bb.upper),
            "middle": _fmt(last_bb.middle),
            "lower": _fmt(last_bb.lower),
            "bandwidth": _fmt(last_bb.bandwidth, 4),
            "pct_b": _fmt(last_bb.pct_b, 4),
            "available_bars": n,
            "as_of": as_of,
        }

    atr_series = atr(clean, 14)
    out["atr_14"] = _scalar("ATR 14", atr_series[-1] if atr_series else None, 15)

    st_series = supertrend(clean, 10, 3.0)
    last_st = st_series[-1] if st_series else None
    if last_st is None:
        out["supertrend"] = {
            "name": "Supertrend (10,3)",
            "status": "insufficient data",
            "value": None,
            "required_bars": 11,
            "available_bars": n,
            "as_of": as_of,
        }
    else:
        out["supertrend"] = {
            "name": "Supertrend (10,3)",
            "status": "ok",
            "value": _fmt(last_st.value),
            "direction": last_st.direction,
            "available_bars": n,
            "as_of": as_of,
        }

    adx_series = adx(clean, 14)
    last_adx = adx_series[-1] if adx_series else None
    if last_adx is None or last_adx.adx is None:
        out["adx_14"] = {
            "name": "ADX 14",
            "status": "insufficient data",
            "value": None,
            "required_bars": 29,
            "available_bars": n,
            "as_of": as_of,
        }
    else:
        out["adx_14"] = {
            "name": "ADX 14",
            "status": "ok",
            "value": _fmt(last_adx.adx),
            "plus_di": _fmt(last_adx.plus_di),
            "minus_di": _fmt(last_adx.minus_di),
            "available_bars": n,
            "as_of": as_of,
        }

    srsi_series = stoch_rsi(closes)
    last_srsi = srsi_series[-1] if srsi_series else None
    if last_srsi is None or last_srsi.d is None:
        out["stoch_rsi"] = {
            "name": "Stochastic RSI",
            "status": "insufficient data",
            "value": None,
            "required_bars": 33,
            "available_bars": n,
            "as_of": as_of,
        }
    else:
        out["stoch_rsi"] = {
            "name": "Stochastic RSI",
            "status": "ok",
            "k": _fmt(last_srsi.k),
            "d": _fmt(last_srsi.d),
            "available_bars": n,
            "as_of": as_of,
        }

    fib = fibonacci_retracement(clean)
    if fib is None:
        out["fibonacci"] = {
            "name": "Fibonacci Retracement",
            "status": "insufficient data",
            "required_bars": 5,
            "available_bars": n,
            "as_of": as_of,
        }
    else:
        out["fibonacci"] = {"name": "Fibonacci Retracement", **fib, "as_of": as_of}

    return out


def compute_overlays(bars: Sequence[Bar]) -> dict[str, list[dict]]:
    """Compute time-aligned indicator overlay series for charting."""
    clean = valid_bars(bars)
    if not clean:
        return {}
    closes = [_f(bar.close) for bar in clean]
    times = [int(bar.open_time.timestamp()) for bar in clean]

    def _pts(values: Sequence[float | None]) -> list[dict]:
        return [
            {"time": t, "value": round(v, 2)}
            for t, v in zip(times, values, strict=True)
            if v is not None
        ]

    bb = bollinger(closes, 20, 2.0)
    return {
        "ema_9": _pts(ema(closes, 9)),
        "ema_20": _pts(ema(closes, 20)),
        "ema_50": _pts(ema(closes, 50)),
        "ema_200": _pts(ema(closes, 200)),
        "vwap": _pts(session_vwap(clean)),
        "bb_upper": _pts([p.upper if p is not None else None for p in bb]),
        "bb_lower": _pts([p.lower if p is not None else None for p in bb]),
    }
