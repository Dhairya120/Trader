from __future__ import annotations

import asyncio
import math

import httpx
import pytest
from app.config import Settings
from app.main import create_app
from app.store import MemoryStore
from options.analytics import (
    bsm_greeks,
    bsm_price,
    compute_max_pain,
    compute_oi_change,
    compute_payoff_summary,
    compute_pcr,
    implied_volatility,
    load_options_config,
    merge_greek_provenance,
)
from providers.factory import build_provider


def test_bsm_reference_and_put_call_parity():
    spot = 24000.0
    strike = 24000.0
    ttm = 30.0 / 365.0
    rate = 0.068
    div = 0.012
    vol = 0.16

    call_px = bsm_price(spot, strike, ttm, rate, vol, "CE", dividend_yield=div)
    put_px = bsm_price(spot, strike, ttm, rate, vol, "PE", dividend_yield=div)

    # Put-call parity: C - P = S*exp(-qT) - K*exp(-rT)
    lhs = call_px - put_px
    rhs = spot * math.exp(-div * ttm) - strike * math.exp(-rate * ttm)
    assert lhs == pytest.approx(rhs, rel=1e-6, abs=1e-4)
    assert call_px > 0
    assert put_px > 0


def test_bsm_greeks_signs_and_zero_ttm_edge_case():
    ce = bsm_greeks(24000.0, 24000.0, 14.0 / 365.0, 0.068, 0.16, "CE", dividend_yield=0.012)
    pe = bsm_greeks(24000.0, 24000.0, 14.0 / 365.0, 0.068, 0.16, "PE", dividend_yield=0.012)

    assert 0.4 < ce["delta"] < 0.7
    assert -0.6 < pe["delta"] < -0.3
    assert ce["gamma"] > 0
    assert ce["gamma"] == pytest.approx(pe["gamma"], abs=1e-6)
    assert ce["vega_per_1pct"] > 0
    assert ce["theta_per_day"] < 0
    assert pe["theta_per_day"] < 0

    # Zero time to expiry collapses to intrinsic value
    itm_ce = bsm_greeks(24250.0, 24000.0, 0.0, 0.068, 0.16, "CE")
    otm_pe = bsm_greeks(24250.0, 24000.0, 0.0, 0.068, 0.16, "PE")
    assert itm_ce["price"] == 250.0
    assert itm_ce["extrinsic_value"] == 0.0
    assert itm_ce["delta"] == 1.0
    assert otm_pe["price"] == 0.0
    assert otm_pe["delta"] == 0.0


def test_iv_solver_roundtrip_and_unavailable_cases():
    spot, strike, ttm, rate, div, true_vol = 24000.0, 24200.0, 21.0 / 365.0, 0.068, 0.012, 0.185
    mkt_px = bsm_price(spot, strike, ttm, rate, true_vol, "CE", dividend_yield=div)
    res = implied_volatility(mkt_px, spot, strike, ttm, rate, "CE", dividend_yield=div)
    assert res["status"] == "OK"
    assert res["iv"] == pytest.approx(true_vol, abs=1e-4)

    # Arbitrage violation (below intrinsic) -> UNAVAILABLE, never fabricated
    bad = implied_volatility(10.0, 24500.0, 24000.0, ttm, rate, "CE", dividend_yield=0.0)
    assert bad["status"] == "UNAVAILABLE"
    assert bad["iv"] is None

    # Expired -> UNAVAILABLE
    expired = implied_volatility(100.0, 24000.0, 24000.0, 0.0, rate, "CE")
    assert expired["status"] == "UNAVAILABLE"


def test_dual_greek_provenance_labels():
    computed = bsm_greeks(24000.0, 24000.0, 7.0 / 365.0, 0.068, 0.15, "CE")
    only_comp = merge_greek_provenance(computed, None)
    assert only_comp["provenance"] == "COMPUTED_BSM"

    only_prov = merge_greek_provenance(None, {"delta": 0.52}, provider_name="kite")
    assert only_prov["provenance"] == "PROVIDER"
    assert only_prov["provider_name"] == "kite"

    dual = merge_greek_provenance(
        computed,
        {"delta": round(computed["delta"] - 0.02, 6), "gamma": computed["gamma"]},
        provider_name="nse_chain",
    )
    assert dual["provenance"] == "DUAL_COMPARE"
    assert dual["diffs"]["delta_diff"] == pytest.approx(0.02, abs=1e-5)


def test_pcr_oi_change_and_max_pain():
    rows = [
        {
            "strike": 23800,
            "call_oi": 10000,
            "put_oi": 60000,
            "call_volume": 2000,
            "put_volume": 9000,
            "call_oi_change": 500,
            "put_oi_change": 8000,
        },
        {
            "strike": 24000,
            "call_oi": 50000,
            "put_oi": 50000,
            "call_volume": 10000,
            "put_volume": 11000,
            "call_oi_change": 4000,
            "put_oi_change": 5000,
        },
        {
            "strike": 24200,
            "call_oi": 70000,
            "put_oi": 15000,
            "call_volume": 12000,
            "put_volume": 3000,
            "call_oi_change": 9000,
            "put_oi_change": -1000,
        },
    ]
    pcr = compute_pcr(rows)
    assert pcr["status"] == "OK"
    assert pcr["pcr_oi"] == pytest.approx(125000 / 130000, abs=1e-4)

    oi_chg = compute_oi_change(rows)
    assert oi_chg["top_call_oi_strike"] == 24200.0
    assert oi_chg["top_put_oi_strike"] == 23800.0

    mp = compute_max_pain(rows)
    assert mp["status"] == "OK"
    assert mp["max_pain_strike"] == 24000.0

    empty_pcr = compute_pcr([])
    assert empty_pcr["status"] == "UNAVAILABLE"


def test_payoff_summary_bull_call_spread_and_disclosures():
    payoff = compute_payoff_summary(
        legs=[
            {"option_type": "CE", "side": "BUY", "strike": 24000, "premium": 180, "quantity": 1},
            {"option_type": "CE", "side": "SELL", "strike": 24200, "premium": 90, "quantity": 1},
        ],
        spot=24000.0,
        lot_size=25,
    )
    assert payoff["status"] == "OK"
    assert payoff["net_cashflow_inr"] == -2250.0  # (90 - 180) * 25
    assert payoff["max_loss_inr"] == -2250.0
    assert payoff["max_profit_inr"] == 2750.0  # (200 - 90) * 25
    assert 24090.0 in payoff["breakevens"]
    assert len(payoff["disclosures"]) >= 3


def test_options_api_routes_and_config():
    cfg = load_options_config()
    assert cfg["day_count_basis"] == 365

    settings = Settings(
        _env_file=None,
        app_env="development",
        data_provider="simulated",
        app_secret="test-secret",
    )
    app = create_app(settings, MemoryStore(), build_provider(settings))

    async def _exercise():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            cfg_res = await client.get("/api/options/config")
            assert cfg_res.status_code == 200
            assert cfg_res.json()["chain_feed_status"] == "UNAVAILABLE"

            an_res = await client.post(
                "/api/options/analyze",
                json={
                    "spot": 24000,
                    "strike": 24000,
                    "days_to_expiry": 14,
                    "option_type": "CE",
                    "market_price": 320.0,
                    "lot_size": 25,
                    "legs": [
                        {
                            "option_type": "CE",
                            "side": "BUY",
                            "strike": 24000,
                            "premium": 320,
                            "quantity": 1,
                        }
                    ],
                },
            )
            assert an_res.status_code == 200
            body = an_res.json()
            assert body["exercise_style"] == "EUROPEAN"
            assert body["iv"]["status"] == "OK"
            assert body["provenance"]["provenance"] == "COMPUTED_BSM"
            assert body["payoff"]["max_profit_inr"] == "UNLIMITED"
            assert len(body["disclosures"]) >= 3

            chain_res = await client.post("/api/options/chain/summary", json={"rows": []})
            assert chain_res.status_code == 200
            assert chain_res.json()["status"] == "UNAVAILABLE"

    asyncio.run(_exercise())

