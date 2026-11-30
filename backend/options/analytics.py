from __future__ import annotations

import math
from pathlib import Path
from typing import Any, Literal

import yaml

OptionType = Literal["CE", "PE"]

_DEFAULT_DISCLOSURES = [
    (
        "Options analytics are mathematical estimates only — not investment advice "
        "or guaranteed F&O signals."
    ),
    (
        "Time decay (Theta) erodes long option value daily and accelerates sharply "
        "into weekly/monthly expiry."
    ),
    (
        "Open Interest (OI), PCR, and Max Pain reflect historical/current positioning "
        "and do not guarantee future price direction."
    ),
    (
        "BSM assumes constant volatility and log-normal returns; real NSE/BSE options "
        "exhibit volatility skew, gap risk, and STT/impact costs."
    ),
]


def load_options_config(path: Path | None = None) -> dict[str, Any]:
    cfg_path = path or Path(__file__).resolve().parents[2] / "config" / "options.yaml"
    defaults: dict[str, Any] = {
        "risk_free_rate": 0.068,
        "dividend_yield": 0.012,
        "day_count_basis": 365,
        "expiry_close_ist": "15:30:00",
        "iv_solver": {
            "min_vol": 1e-4,
            "max_vol": 5.0,
            "tolerance": 1e-6,
            "max_iterations": 100,
        },
        "disclosures": list(_DEFAULT_DISCLOSURES),
    }
    if not cfg_path.exists():
        return defaults
    loaded = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
    merged = {**defaults, **loaded}
    if not merged.get("disclosures"):
        merged["disclosures"] = list(_DEFAULT_DISCLOSURES)
    return merged


def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _norm_pdf(x: float) -> float:
    return math.exp(-0.5 * x * x) / math.sqrt(2.0 * math.pi)


def _validate_inputs(spot: float, strike: float, option_type: str) -> OptionType:
    if spot <= 0 or not math.isfinite(spot):
        raise ValueError("spot must be a positive finite number")
    if strike <= 0 or not math.isfinite(strike):
        raise ValueError("strike must be a positive finite number")
    norm_type = option_type.upper()
    if norm_type not in ("CE", "PE"):
        raise ValueError("option_type must be 'CE' or 'PE'")
    return norm_type  # type: ignore[return-value]


def bsm_price(
    spot: float,
    strike: float,
    ttm_years: float,
    rate: float,
    vol: float,
    option_type: OptionType,
    dividend_yield: float = 0.0,
) -> float:
    """European Black-Scholes-Merton option price (NSE CE/PE)."""
    opt = _validate_inputs(spot, strike, option_type)
    intrinsic = max(spot - strike, 0.0) if opt == "CE" else max(strike - spot, 0.0)
    if ttm_years <= 0 or vol <= 0:
        return intrinsic

    sqrt_t = math.sqrt(ttm_years)
    d1 = (math.log(spot / strike) + (rate - dividend_yield + 0.5 * vol * vol) * ttm_years) / (
        vol * sqrt_t
    )
    d2 = d1 - vol * sqrt_t
    disc_q = math.exp(-dividend_yield * ttm_years)
    disc_r = math.exp(-rate * ttm_years)

    if opt == "CE":
        return spot * disc_q * _norm_cdf(d1) - strike * disc_r * _norm_cdf(d2)
    return strike * disc_r * _norm_cdf(-d2) - spot * disc_q * _norm_cdf(-d1)


def bsm_greeks(
    spot: float,
    strike: float,
    ttm_years: float,
    rate: float,
    vol: float,
    option_type: OptionType,
    dividend_yield: float = 0.0,
    day_count_basis: int = 365,
) -> dict[str, float]:
    """Compute BSM price and first/second-order Greeks for European CE/PE."""
    opt = _validate_inputs(spot, strike, option_type)
    intrinsic = max(spot - strike, 0.0) if opt == "CE" else max(strike - spot, 0.0)
    if ttm_years <= 0 or vol <= 0:
        if opt == "CE":
            delta = 1.0 if spot > strike else (0.5 if spot == strike else 0.0)
        else:
            delta = -1.0 if spot < strike else (-0.5 if spot == strike else 0.0)
        return {
            "price": round(intrinsic, 6),
            "intrinsic_value": round(intrinsic, 6),
            "extrinsic_value": 0.0,
            "delta": round(delta, 6),
            "gamma": 0.0,
            "theta_per_day": 0.0,
            "vega_per_1pct": 0.0,
            "rho_per_1pct": 0.0,
        }

    sqrt_t = math.sqrt(ttm_years)
    d1 = (math.log(spot / strike) + (rate - dividend_yield + 0.5 * vol * vol) * ttm_years) / (
        vol * sqrt_t
    )
    d2 = d1 - vol * sqrt_t
    disc_q = math.exp(-dividend_yield * ttm_years)
    disc_r = math.exp(-rate * ttm_years)
    pdf_d1 = _norm_pdf(d1)

    if opt == "CE":
        price = spot * disc_q * _norm_cdf(d1) - strike * disc_r * _norm_cdf(d2)
        delta = disc_q * _norm_cdf(d1)
        theta_annual = (
            -(spot * disc_q * pdf_d1 * vol) / (2.0 * sqrt_t)
            - rate * strike * disc_r * _norm_cdf(d2)
            + dividend_yield * spot * disc_q * _norm_cdf(d1)
        )
        rho = strike * ttm_years * disc_r * _norm_cdf(d2)
    else:
        price = strike * disc_r * _norm_cdf(-d2) - spot * disc_q * _norm_cdf(-d1)
        delta = disc_q * (_norm_cdf(d1) - 1.0)
        theta_annual = (
            -(spot * disc_q * pdf_d1 * vol) / (2.0 * sqrt_t)
            + rate * strike * disc_r * _norm_cdf(-d2)
            - dividend_yield * spot * disc_q * _norm_cdf(-d1)
        )
        rho = -strike * ttm_years * disc_r * _norm_cdf(-d2)

    gamma = (disc_q * pdf_d1) / (spot * vol * sqrt_t)
    vega = spot * disc_q * pdf_d1 * sqrt_t

    return {
        "price": round(price, 6),
        "intrinsic_value": round(intrinsic, 6),
        "extrinsic_value": round(max(price - intrinsic, 0.0), 6),
        "delta": round(delta, 6),
        "gamma": round(gamma, 6),
        "theta_per_day": round(theta_annual / float(day_count_basis), 6),
        "vega_per_1pct": round(vega / 100.0, 6),
        "rho_per_1pct": round(rho / 100.0, 6),
    }


def implied_volatility(
    market_price: float,
    spot: float,
    strike: float,
    ttm_years: float,
    rate: float,
    option_type: OptionType,
    dividend_yield: float = 0.0,
    min_vol: float = 1e-4,
    max_vol: float = 5.0,
    tol: float = 1e-6,
    max_iter: int = 100,
) -> dict[str, Any]:
    """Solve implied volatility via Newton-Raphson with bisection fallback."""
    opt = _validate_inputs(spot, strike, option_type)
    if market_price <= 0 or not math.isfinite(market_price):
        return {
            "status": "UNAVAILABLE",
            "iv": None,
            "iv_pct": None,
            "iterations": 0,
            "method": "none",
            "reason": "market_price must be positive",
        }
    if ttm_years <= 0:
        return {
            "status": "UNAVAILABLE",
            "iv": None,
            "iv_pct": None,
            "iterations": 0,
            "method": "none",
            "reason": "ttm_years must be positive to solve IV",
        }

    disc_q = math.exp(-dividend_yield * ttm_years)
    disc_r = math.exp(-rate * ttm_years)
    if opt == "CE":
        lower_bound = max(spot * disc_q - strike * disc_r, 0.0)
        upper_bound = spot * disc_q
    else:
        lower_bound = max(strike * disc_r - spot * disc_q, 0.0)
        upper_bound = strike * disc_r

    if market_price < lower_bound - 1e-6:
        return {
            "status": "UNAVAILABLE",
            "iv": None,
            "iv_pct": None,
            "iterations": 0,
            "method": "none",
            "reason": "market_price below discounted intrinsic lower bound",
        }
    if market_price >= upper_bound:
        return {
            "status": "UNAVAILABLE",
            "iv": None,
            "iv_pct": None,
            "iterations": 0,
            "method": "none",
            "reason": "market_price exceeds theoretical upper bound",
        }

    low_v = min_vol
    high_v = max_vol
    f_low = bsm_price(spot, strike, ttm_years, rate, low_v, opt, dividend_yield) - market_price
    f_high = bsm_price(spot, strike, ttm_years, rate, high_v, opt, dividend_yield) - market_price
    if f_low > 0 or f_high < 0:
        return {
            "status": "UNAVAILABLE",
            "iv": None,
            "iv_pct": None,
            "iterations": 0,
            "method": "none",
            "reason": "price outside solvable volatility bracket",
        }

    sigma = 0.20
    sqrt_t = math.sqrt(ttm_years)
    for idx in range(1, max_iter + 1):
        price = bsm_price(spot, strike, ttm_years, rate, sigma, opt, dividend_yield)
        diff = price - market_price
        if abs(diff) <= tol:
            return {
                "status": "OK",
                "iv": round(sigma, 6),
                "iv_pct": round(sigma * 100.0, 4),
                "iterations": idx,
                "method": "newton_raphson",
                "reason": None,
            }

        if diff < 0:
            low_v = max(low_v, sigma)
        else:
            high_v = min(high_v, sigma)

        d1 = (
            math.log(spot / strike) + (rate - dividend_yield + 0.5 * sigma * sigma) * ttm_years
        ) / (sigma * sqrt_t)
        vega = spot * disc_q * _norm_pdf(d1) * sqrt_t
        if vega > 1e-8:
            candidate = sigma - diff / vega
            if low_v < candidate < high_v:
                sigma = candidate
                continue
        sigma = 0.5 * (low_v + high_v)
        if high_v - low_v <= tol:
            return {
                "status": "OK",
                "iv": round(sigma, 6),
                "iv_pct": round(sigma * 100.0, 4),
                "iterations": idx,
                "method": "bisection_fallback",
                "reason": None,
            }

    return {
        "status": "OK",
        "iv": round(sigma, 6),
        "iv_pct": round(sigma * 100.0, 4),
        "iterations": max_iter,
        "method": "bisection_fallback",
        "reason": "converged to max_iter bracket midpoint",
    }


def merge_greek_provenance(
    computed: dict[str, float] | None,
    provider_greeks: dict[str, float] | None = None,
    provider_name: str | None = None,
) -> dict[str, Any]:
    """Attach explicit COMPUTED_BSM / PROVIDER / DUAL_COMPARE provenance labels."""
    if computed and provider_greeks:
        diffs: dict[str, float] = {}
        for key in ("delta", "gamma", "theta_per_day", "vega_per_1pct", "rho_per_1pct", "iv"):
            if key in computed and key in provider_greeks:
                diffs[f"{key}_diff"] = round(float(computed[key]) - float(provider_greeks[key]), 6)
        return {
            "provenance": "DUAL_COMPARE",
            "provider_name": provider_name or "external",
            "computed_bsm": computed,
            "provider": provider_greeks,
            "diffs": diffs,
        }
    if provider_greeks:
        return {
            "provenance": "PROVIDER",
            "provider_name": provider_name or "external",
            "computed_bsm": None,
            "provider": provider_greeks,
            "diffs": {},
        }
    return {
        "provenance": "COMPUTED_BSM",
        "provider_name": None,
        "computed_bsm": computed,
        "provider": None,
        "diffs": {},
    }


def compute_pcr(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Compute Put-Call Ratio by Open Interest and Volume."""
    if not rows:
        return {
            "status": "UNAVAILABLE",
            "pcr_oi": None,
            "pcr_volume": None,
            "total_call_oi": 0,
            "total_put_oi": 0,
            "total_call_volume": 0,
            "total_put_volume": 0,
        }
    call_oi = sum(int(r.get("call_oi") or 0) for r in rows)
    put_oi = sum(int(r.get("put_oi") or 0) for r in rows)
    call_vol = sum(int(r.get("call_volume") or 0) for r in rows)
    put_vol = sum(int(r.get("put_volume") or 0) for r in rows)
    return {
        "status": "OK" if call_oi > 0 else "UNAVAILABLE",
        "pcr_oi": round(put_oi / call_oi, 4) if call_oi > 0 else None,
        "pcr_volume": round(put_vol / call_vol, 4) if call_vol > 0 else None,
        "total_call_oi": call_oi,
        "total_put_oi": put_oi,
        "total_call_volume": call_vol,
        "total_put_volume": put_vol,
    }


def compute_oi_change(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Summarize net OI change across strikes (descriptive positioning only)."""
    if not rows:
        return {
            "status": "UNAVAILABLE",
            "net_call_oi_change": 0,
            "net_put_oi_change": 0,
            "top_call_oi_strike": None,
            "top_put_oi_strike": None,
        }
    net_call_chg = sum(int(r.get("call_oi_change") or 0) for r in rows)
    net_put_chg = sum(int(r.get("put_oi_change") or 0) for r in rows)
    top_call = max(rows, key=lambda r: int(r.get("call_oi") or 0))
    top_put = max(rows, key=lambda r: int(r.get("put_oi") or 0))
    return {
        "status": "OK",
        "net_call_oi_change": net_call_chg,
        "net_put_oi_change": net_put_chg,
        "top_call_oi_strike": (
            float(top_call["strike"]) if int(top_call.get("call_oi") or 0) > 0 else None
        ),
        "top_put_oi_strike": (
            float(top_put["strike"]) if int(top_put.get("put_oi") or 0) > 0 else None
        ),
    }


def compute_max_pain(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Compute Max Pain strike where aggregate option buyer intrinsic payout is minimized."""
    if not rows:
        return {"status": "UNAVAILABLE", "max_pain_strike": None, "min_payout": None}
    strikes = sorted({float(r["strike"]) for r in rows})
    if not strikes:
        return {"status": "UNAVAILABLE", "max_pain_strike": None, "min_payout": None}

    best_strike = strikes[0]
    min_payout: float | None = None
    for settle in strikes:
        payout = 0.0
        for r in rows:
            k = float(r["strike"])
            c_oi = float(r.get("call_oi") or 0)
            p_oi = float(r.get("put_oi") or 0)
            if settle > k:
                payout += (settle - k) * c_oi
            elif settle < k:
                payout += (k - settle) * p_oi
        if min_payout is None or payout < min_payout:
            min_payout = payout
            best_strike = settle

    return {
        "status": "OK",
        "max_pain_strike": best_strike,
        "min_payout": round(min_payout or 0.0, 2),
    }


def compute_payoff_summary(
    legs: list[dict[str, Any]],
    spot: float,
    lot_size: int = 1,
    spot_range_pct: float = 0.1,
) -> dict[str, Any]:
    """Compute expiry payoff curve, breakevens, max profit/loss, and risk disclosures."""
    cfg = load_options_config()
    if spot <= 0 or not legs:
        return {
            "status": "UNAVAILABLE",
            "net_cashflow_inr": 0.0,
            "max_profit_inr": None,
            "max_loss_inr": None,
            "breakevens": [],
            "curve": [],
            "disclosures": cfg["disclosures"],
        }

    net_cashflow = 0.0
    net_call_qty = 0
    for leg in legs:
        opt = _validate_inputs(spot, float(leg["strike"]), str(leg["option_type"]))
        side = str(leg["side"]).upper()
        if side not in ("BUY", "SELL"):
            raise ValueError("leg side must be 'BUY' or 'SELL'")
        qty = int(leg.get("quantity", 1)) * max(1, int(lot_size))
        prem = float(leg["premium"])
        sign = -1.0 if side == "BUY" else 1.0
        net_cashflow += sign * prem * qty
        if opt == "CE":
            net_call_qty += qty if side == "BUY" else -qty

    def payoff_at(px: float) -> float:
        total = net_cashflow
        for leg in legs:
            opt = str(leg["option_type"]).upper()
            side = str(leg["side"]).upper()
            k = float(leg["strike"])
            qty = int(leg.get("quantity", 1)) * max(1, int(lot_size))
            intrinsic = max(px - k, 0.0) if opt == "CE" else max(k - px, 0.0)
            total += intrinsic * qty if side == "BUY" else -intrinsic * qty
        return total

    low_px = max(1.0, spot * (1.0 - spot_range_pct))
    high_px = spot * (1.0 + spot_range_pct)
    steps = 40
    step_sz = (high_px - low_px) / steps
    grid_prices = {round(low_px + i * step_sz, 2) for i in range(steps + 1)}
    strike_prices = {round(float(leg["strike"]), 2) for leg in legs}
    sample_prices = sorted(grid_prices | strike_prices)

    curve = [{"spot": px, "pnl": round(payoff_at(px), 2)} for px in sample_prices]
    pnls = [pt["pnl"] for pt in curve]

    breakevens: list[float] = []
    for idx in range(len(curve) - 1):
        p0, y0 = curve[idx]["spot"], curve[idx]["pnl"]
        p1, y1 = curve[idx + 1]["spot"], curve[idx + 1]["pnl"]
        if y0 == 0:
            breakevens.append(p0)
        elif (y0 < 0 < y1) or (y0 > 0 > y1):
            frac = abs(y0) / (abs(y0) + abs(y1))
            breakevens.append(round(p0 + frac * (p1 - p0), 2))

    max_profit: float | str = "UNLIMITED" if net_call_qty > 0 else round(max(pnls), 2)
    max_loss: float | str = "UNLIMITED" if net_call_qty < 0 else round(min(pnls), 2)

    return {
        "status": "OK",
        "net_cashflow_inr": round(net_cashflow, 2),
        "max_profit_inr": max_profit,
        "max_loss_inr": max_loss,
        "breakevens": sorted(set(breakevens)),
        "curve": curve,
        "disclosures": cfg["disclosures"],
    }

