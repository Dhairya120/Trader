from __future__ import annotations

import asyncio
from datetime import datetime

import httpx
from app.config import Settings
from app.main import create_app
from app.store import MemoryStore
from market.session import IST
from providers.factory import build_provider
from tips.verifier import next_index_expiry, verify_tip_candidate


def test_next_index_expiry_schedule():
    # Monday 2026-11-30 10:00 IST -> NIFTY Tuesday (1d), SENSEX Thursday (3d),
    # NIFTY BANK last Tuesday of Dec 2026 (29 Dec)
    mon = datetime(2026, 11, 30, 10, 0, tzinfo=IST)
    nifty_exp = next_index_expiry("NIFTY 50", now=mon)
    sensex_exp = next_index_expiry("SENSEX", now=mon)
    bank_exp = next_index_expiry("NIFTY BANK", now=mon)
    assert nifty_exp["expiry_date"] == "2026-12-01"
    assert nifty_exp["expiry_type"] == "WEEKLY"
    assert nifty_exp["dte_days"] == 1
    assert sensex_exp["expiry_date"] == "2026-12-03"
    assert sensex_exp["dte_days"] == 3
    assert bank_exp["expiry_date"] == "2026-12-29"
    assert bank_exp["expiry_type"] == "MONTHLY"

    # On NIFTY expiry day (Tuesday 2026-12-01) at 11:00 IST -> 0 DTE same day
    tue_morning = datetime(2026, 12, 1, 11, 0, tzinfo=IST)
    same_day = next_index_expiry("NIFTY 50", now=tue_morning)
    assert same_day["is_expiry_day"] is True
    assert same_day["expiry_date"] == "2026-12-01"

    # After 14:30 IST on expiry day -> rolls to next week (2026-12-08)
    tue_late = datetime(2026, 12, 1, 14, 45, tzinfo=IST)
    rolled = next_index_expiry("NIFTY 50", now=tue_late)
    assert rolled["expiry_date"] == "2026-12-08"
    assert rolled["rolled_next"] is True


def _strong_bullish_indicators(spot: float = 24250.0) -> dict:
    return {
        "ema_20": {"status": "ok", "value": f"{spot - 40:.2f}"},
        "ema_50": {"status": "ok", "value": f"{spot - 120:.2f}"},
        "rsi_14": {"status": "ok", "value": "59.5"},
        "macd": {"status": "ok", "value": "18.4", "signal": "12.1", "histogram": "6.3"},
        "supertrend": {"status": "ok", "direction": "bullish", "value": f"{spot - 90:.2f}"},
        "adx_14": {"status": "ok", "value": "27.4", "plus_di": "31.0", "minus_di": "14.2"},
        "atr_14": {"status": "ok", "value": "45.0"},
    }


def _strong_bearish_indicators(spot: float = 52100.0) -> dict:
    return {
        "ema_20": {"status": "ok", "value": f"{spot + 75:.2f}"},
        "ema_50": {"status": "ok", "value": f"{spot + 190:.2f}"},
        "rsi_14": {"status": "ok", "value": "41.2"},
        "macd": {"status": "ok", "value": "-32.0", "signal": "-19.5", "histogram": "-12.5"},
        "supertrend": {"status": "ok", "direction": "bearish", "value": f"{spot + 150:.2f}"},
        "adx_14": {"status": "ok", "value": "29.1", "plus_di": "12.0", "minus_di": "33.5"},
        "atr_14": {"status": "ok", "value": "110.0"},
    }


def _structure(
    trend: str,
    resistances: list[float] | None = None,
    supports: list[float] | None = None,
) -> dict:
    return {
        "trend": trend,
        "structure_label": "HH/HL" if trend == "uptrend" else "LH/LL",
        "resistance_zones": [{"level": str(lvl)} for lvl in (resistances or [])],
        "support_zones": [{"level": str(lvl)} for lvl in (supports or [])],
    }


def test_refuses_simulated_or_closed_market_by_default():
    res = verify_tip_candidate(
        exchange="NSE",
        tradingsymbol="NIFTY 50",
        timeframe="5m",
        mode="FNO",
        spot=24250.0,
        freshness="SIMULATED",
        session_state="CLOSED",
        bar_count=120,
        indicators=_strong_bullish_indicators(24250.0),
        structure=_structure("uptrend", resistances=[24600.0]),
        higher_tf_trend="uptrend",
        allow_simulated=False,
    )
    assert res["verdict"] == "NO_CALL"
    assert res["tip"] is None
    failed_ids = {c["id"] for c in res["checks"] if not c["passed"]}
    assert "live_data" in failed_ids
    assert "market_session" in failed_ids


def test_refuses_sideways_and_low_adx_even_in_practice_mode():
    ind = _strong_bullish_indicators(24000.0)
    ind["adx_14"] = {"status": "ok", "value": "12.4", "plus_di": "18.0", "minus_di": "16.5"}
    res = verify_tip_candidate(
        exchange="NSE",
        tradingsymbol="NIFTY 50",
        timeframe="5m",
        mode="FNO",
        spot=24000.0,
        freshness="SIMULATED",
        session_state="CLOSED",
        bar_count=120,
        indicators=ind,
        structure=_structure("sideways"),
        allow_simulated=True,
    )
    assert res["verdict"] == "NO_CALL"
    assert res["tip"] is None
    failed_ids = {c["id"] for c in res["checks"] if not c["passed"]}
    assert "trend_direction" in failed_ids
    assert "trend_strength_adx" in failed_ids
    assert "indicator_confluence" in failed_ids


def test_refuses_htf_conflict_event_risk_and_poor_rr():
    res = verify_tip_candidate(
        exchange="BSE",
        tradingsymbol="SENSEX",
        timeframe="5m",
        mode="FNO",
        spot=79000.0,
        freshness="LIVE",
        session_state="OPEN",
        bar_count=120,
        indicators=_strong_bullish_indicators(79000.0),
        structure=_structure("uptrend", resistances=[79025.0]),  # tight resistance blocks R:R
        higher_tf_trend="downtrend",
        events={"event_in_horizon_window": True, "has_unknown_major_event": True},
    )
    assert res["verdict"] == "NO_CALL"
    assert res["tip"] is None
    failed_ids = {c["id"] for c in res["checks"] if not c["passed"]}
    assert {"trend_direction", "event_catalyst_safety", "risk_reward_room"}.issubset(failed_ids)


def test_issues_verified_fno_tips_for_nifty_banknifty_and_sensex_when_all_gates_pass():
    now = datetime(2026, 11, 30, 11, 15, tzinfo=IST)

    nifty = verify_tip_candidate(
        exchange="NSE",
        tradingsymbol="NIFTY 50",
        timeframe="5m",
        mode="FNO",
        spot=24242.0,
        freshness="LIVE",
        session_state="OPEN",
        bar_count=120,
        indicators=_strong_bullish_indicators(24242.0),
        structure=_structure("uptrend", resistances=[24600.0]),
        higher_tf_trend="uptrend",
        now=now,
    )
    assert nifty["verdict"] == "VERIFIED_TIP"
    assert nifty["is_verified"] is True
    assert nifty["tip"]["contractLabel"] == "NIFTY 24250 CE"
    t1, t2, t3 = nifty["tip"]["targets"]
    assert nifty["tip"]["stopLoss"] < nifty["tip"]["entryLow"] <= nifty["tip"]["entryHigh"]
    assert nifty["tip"]["entryHigh"] < t1 < t2 < t3

    banknifty = verify_tip_candidate(
        exchange="NSE",
        tradingsymbol="NIFTY BANK",
        timeframe="5m",
        mode="FNO",
        spot=52118.0,
        freshness="LIVE",
        session_state="OPEN",
        bar_count=120,
        indicators=_strong_bearish_indicators(52118.0),
        structure=_structure("downtrend", supports=[51200.0]),
        higher_tf_trend="downtrend",
        now=now,
    )
    assert banknifty["verdict"] == "VERIFIED_TIP"
    assert banknifty["tip"]["contractLabel"] == "BANKNIFTY 52100 PE"
    assert banknifty["tip"]["optionType"] == "PE"

    sensex = verify_tip_candidate(
        exchange="BSE",
        tradingsymbol="SENSEX",
        timeframe="5m",
        mode="FNO",
        spot=79040.0,
        freshness="LIVE",
        session_state="OPEN",
        bar_count=120,
        indicators=_strong_bullish_indicators(79040.0),
        structure=_structure("uptrend", resistances=[79800.0]),
        higher_tf_trend="uptrend",
        now=now,
    )
    assert sensex["verdict"] == "VERIFIED_TIP"
    assert sensex["tip"]["contractLabel"] == "SENSEX 79000 CE"


def test_api_tips_verify_and_scan_indices_routes():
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
            verify_res = await client.post(
                "/api/tips/verify",
                json={
                    "exchange": "BSE",
                    "tradingsymbol": "SENSEX",
                    "timeframe": "5m",
                    "mode": "FNO",
                    "allow_simulated": False,
                },
            )
            assert verify_res.status_code == 200
            v_body = verify_res.json()
            assert v_body["verdict"] == "NO_CALL"
            assert v_body["tip"] is None
            assert len(v_body["checks"]) == 8

            scan_res = await client.post(
                "/api/tips/scan-indices",
                json={"timeframe": "5m", "mode": "FNO", "allow_simulated": False},
            )
            assert scan_res.status_code == 200
            s_body = scan_res.json()
            symbols = [item["tradingsymbol"] for item in s_body["results"]]
            assert symbols == ["NIFTY 50", "NIFTY BANK", "SENSEX"]
            assert s_body["verified_count"] == 0
            assert s_body["no_call_count"] == 3

    asyncio.run(_exercise())
