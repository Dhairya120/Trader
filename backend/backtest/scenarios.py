"""Empirical market scenario frequencies with minimum-sample gate (PRD §10)."""

from __future__ import annotations

import math
from collections.abc import Sequence

from indicators.structure import analyze_structure
from indicators.ta import atr, valid_bars
from ingest.candles import Bar


def compute_scenarios(
    *,
    bars: Sequence[Bar],
    exchange: str,
    tradingsymbol: str,
    horizon_bars: int = 5,
    min_sample_size: int = 30,
) -> dict:
    """Compute historical regime-matched scenario probabilities with Wilson 95% CI.

    Below `min_sample_size`, marks probability status as `INSUFFICIENT DATA`.
    """
    clean = valid_bars(bars)
    if len(clean) < max(35, horizon_bars + 25):
        return {
            "exchange": exchange,
            "tradingsymbol": tradingsymbol,
            "horizon_bars": horizon_bars,
            "status": "INSUFFICIENT DATA",
            "sample_size": 0,
            "min_sample_size": min_sample_size,
            "current_regime": "insufficient data",
            "scenarios": [],
        }

    current_struct = analyze_structure(clean[-60:])
    current_regime = _regime_label(current_struct)
    last_close = float(clean[-1].close or 0)
    atr_series = atr(clean, 14)

    forward_returns: list[float] = []
    high_vol_hits = 0

    # Non-overlapping step by horizon_bars or 1-bar rolling after warmup
    for i in range(25, len(clean) - horizon_bars):
        window_struct = analyze_structure(clean[max(0, i - 40) : i + 1])
        if _regime_label(window_struct) != current_regime:
            continue
        c0 = float(clean[i].close or 0)
        c1 = float(clean[i + horizon_bars].close or 0)
        if c0 <= 0:
            continue
        ret_pct = (c1 - c0) / c0 * 100.0
        forward_returns.append(ret_pct)

        future_slice = clean[i + 1 : i + horizon_bars + 1]
        hi_fut = max(float(b.high or 0) for b in future_slice)
        lo_fut = min(float(b.low or 0) for b in future_slice)
        span_pct = (hi_fut - lo_fut) / c0 * 100.0
        cur_atr = atr_series[i]
        atr_thresh = (cur_atr / c0 * 100.0) * 2.0 * math.sqrt(horizon_bars) if cur_atr else None
        if atr_thresh is not None and atr_thresh < span_pct:
            high_vol_hits += 1

    n = len(forward_returns)
    sufficient = n >= min_sample_size
    supports = [z["level"] for z in current_struct.support_zones[:2]]
    resistances = [z["level"] for z in current_struct.resistance_zones[:2]]
    invalidation = supports[0] if supports else (resistances[0] if resistances else None)

    buckets = {
        "bullish": [r for r in forward_returns if r > 0.5],
        "bearish": [r for r in forward_returns if r < -0.5],
        "sideways": [r for r in forward_returns if -0.5 <= r <= 0.5],
    }

    scenarios: list[dict] = []
    for name in ("bullish", "bearish", "sideways", "high_volatility"):
        if name == "high_volatility":
            k = high_vol_hits
            vals = forward_returns
        else:
            vals = buckets[name]
            k = len(vals)

        if not sufficient or n == 0:
            scenarios.append(
                {
                    "scenario": name,
                    "status": "INSUFFICIENT DATA",
                    "probability_pct": None,
                    "ci_95_low": None,
                    "ci_95_high": None,
                    "sample_size": n,
                    "matched_count": k,
                    "expected_move_pct_range": None,
                    "expected_price_range": None,
                    "horizon_bars": horizon_bars,
                    "supporting_conditions": [
                        f"Regime={current_regime}",
                        f"Samples={n}/{min_sample_size}",
                    ],
                    "key_supports": supports,
                    "key_resistances": resistances,
                    "invalidation_level": invalidation,
                }
            )
            continue

        prob = k / n
        lo_ci, hi_ci = _wilson_ci(k, n)
        sorted_vals = sorted(vals) if vals else sorted(forward_returns)
        p25 = _percentile(sorted_vals, 0.25)
        p75 = _percentile(sorted_vals, 0.75)
        price_lo = last_close * (1.0 + p25 / 100.0) if last_close > 0 else 0.0
        price_hi = last_close * (1.0 + p75 / 100.0) if last_close > 0 else 0.0

        scenarios.append(
            {
                "scenario": name,
                "status": "OK",
                "probability_pct": f"{prob * 100:.1f}",
                "ci_95_low": f"{lo_ci * 100:.1f}",
                "ci_95_high": f"{hi_ci * 100:.1f}",
                "sample_size": n,
                "matched_count": k,
                "expected_move_pct_range": f"{p25:.2f}% to {p75:.2f}%",
                "expected_price_range": f"{price_lo:.2f} – {price_hi:.2f}",
                "horizon_bars": horizon_bars,
                "supporting_conditions": [
                    f"Matched historical {current_regime} regime ({n} observations)",
                    f"Trend={current_struct.trend} ({current_struct.structure_label})",
                ],
                "key_supports": supports,
                "key_resistances": resistances,
                "invalidation_level": invalidation,
            }
        )

    return {
        "exchange": exchange,
        "tradingsymbol": tradingsymbol,
        "horizon_bars": horizon_bars,
        "status": "OK" if sufficient else "INSUFFICIENT DATA",
        "sample_size": n,
        "min_sample_size": min_sample_size,
        "current_regime": current_regime,
        "scenarios": scenarios,
    }


def _regime_label(struct) -> str:
    if struct.volatility.get("is_unusual"):
        return "high_volatility"
    if struct.trend in {"bullish", "bearish", "sideways"}:
        return struct.trend
    return "sideways"


def _wilson_ci(successes: int, total: int, z: float = 1.96) -> tuple[float, float]:
    if total == 0:
        return 0.0, 0.0
    p = successes / total
    denom = 1.0 + (z * z) / total
    center = (p + (z * z) / (2.0 * total)) / denom
    margin = (z * math.sqrt((p * (1.0 - p) + (z * z) / (4.0 * total)) / total)) / denom
    return max(0.0, center - margin), min(1.0, center + margin)


def _percentile(sorted_vals: list[float], q: float) -> float:
    if not sorted_vals:
        return 0.0
    pos = q * (len(sorted_vals) - 1)
    lo = int(math.floor(pos))
    hi = min(len(sorted_vals) - 1, lo + 1)
    frac = pos - lo
    return sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac
