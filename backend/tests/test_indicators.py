"""Unit tests for Phase 2 indicators, structure detection, breadth, and resampling."""

import math
from datetime import date, datetime, timedelta
from decimal import Decimal

import pytest
from indicators.structure import analyze_structure
from indicators.ta import (
    adx,
    atr,
    bollinger,
    compute_indicators,
    ema,
    macd,
    rsi,
    session_vwap,
    sma,
    stoch_rsi,
    supertrend,
)
from ingest.candles import Bar
from ingest.resample import resample
from market.breadth import compute_breadth_and_movers, compute_sector_performance
from market.session import IST


def _bar(
    open_time: datetime,
    open_p: float,
    high_p: float,
    low_p: float,
    close_p: float,
    vol: float | None = 100.0,
) -> Bar:
    return Bar(
        open_time=open_time,
        open=Decimal(str(open_p)),
        high=Decimal(str(high_p)),
        low=Decimal(str(low_p)),
        close=Decimal(str(close_p)),
        volume=Decimal(str(vol)) if vol is not None else None,
        is_gap=False,
        source="fixture",
    )


def test_sma_and_ema_reference_values():
    vals = [10.0, 12.0, 14.0, 16.0, 18.0]
    assert sma(vals, 3) == [None, None, 12.0, 14.0, 16.0]
    ema3 = ema(vals, 3)
    assert ema3[2] == 12.0
    assert ema3[3] == 14.0  # 16 * 0.5 + 12 * 0.5
    assert ema3[4] == 16.0  # 18 * 0.5 + 14 * 0.5


def test_rsi_monotone_and_insufficient_history():
    assert all(val is None for val in rsi([100.0, 101.0], period=14))
    up = [float(100 + i) for i in range(20)]
    res = rsi(up, period=14)
    assert res[14] == 100.0
    assert res[-1] == 100.0


def test_session_vwap_resets_per_ist_day_and_rejects_missing_volume():
    day1 = datetime(2026, 1, 27, 9, 15, tzinfo=IST)
    day2 = datetime(2026, 1, 28, 9, 15, tzinfo=IST)
    bars = [
        _bar(day1, 100, 100, 100, 100, 10),
        _bar(day1 + timedelta(minutes=1), 110, 110, 110, 110, 30),
        _bar(day2, 200, 200, 200, 200, 5),
    ]
    vals = session_vwap(bars)
    assert vals[0] == 100.0
    assert vals[1] == 107.5  # (100*10 + 110*30) / 40
    assert vals[2] == 200.0  # reset on new IST session day

    no_vol = [_bar(day1, 100, 101, 99, 100, None)]
    assert session_vwap(no_vol) == [None]


def test_bollinger_atr_macd_supertrend_adx_stochrsi_and_insufficient_history():
    base = datetime(2026, 1, 1, 9, 15, tzinfo=IST)
    short_bars = [
        _bar(base + timedelta(days=i), 100 + i, 102 + i, 99 + i, 101 + i) for i in range(5)
    ]
    short_bundle = compute_indicators(short_bars)
    assert short_bundle["rsi_14"]["status"] == "insufficient data"
    assert short_bundle["ema_200"]["status"] == "insufficient data"
    assert short_bundle["fibonacci"]["status"] == "ok"

    long_bars = [
        _bar(
            base + timedelta(days=i),
            100 + i * 0.8,
            103 + i * 0.8,
            98 + i * 0.8,
            102 + i * 0.8,
            1000 + i * 10,
        )
        for i in range(60)
    ]
    closes = [float(b.close or 0) for b in long_bars]
    assert bollinger(closes, 20, 2.0)[-1] is not None
    assert atr(long_bars, 14)[-1] is not None
    assert macd(closes)[-1] is not None
    st = supertrend(long_bars, 10, 3.0)[-1]
    assert st is not None and st.direction == "bullish"
    adx_pt = adx(long_bars, 14)[-1]
    assert adx_pt is not None and adx_pt.adx is not None
    srsi = stoch_rsi(closes)[-1]
    assert srsi is not None and srsi.d is not None


def test_remaining_indicators_exact_reference_values():
    base = datetime(2026, 2, 2, 9, 15, tzinfo=IST)

    # 1. Bollinger Bands (period=3, std=2.0): population std
    bb = bollinger([10.0, 12.0, 14.0, 16.0], period=3, num_std=2.0)
    assert bb[:2] == [None, None]
    exp_std = math.sqrt(8.0 / 3.0)
    assert bb[2] is not None
    assert bb[2].middle == pytest.approx(12.0, abs=1e-9)
    assert bb[2].upper == pytest.approx(12.0 + 2.0 * exp_std, abs=1e-9)
    assert bb[2].lower == pytest.approx(12.0 - 2.0 * exp_std, abs=1e-9)
    assert bb[2].bandwidth == pytest.approx((4.0 * exp_std) / 12.0, abs=1e-9)
    assert bb[2].pct_b == pytest.approx((14.0 - (12.0 - 2.0 * exp_std)) / (4.0 * exp_std), abs=1e-9)
    assert bb[3] is not None
    assert bb[3].middle == pytest.approx(14.0, abs=1e-9)

    # 2. ATR (Wilder smoothing, period=3) with overnight gap TR=[4, 6, 3, 5]
    atr_bars = [
        _bar(base, 100, 102, 98, 100),
        _bar(base + timedelta(days=1), 101, 104, 100, 103),
        _bar(base + timedelta(days=2), 106, 109, 105, 108),
        _bar(base + timedelta(days=3), 107, 109, 106, 107),
        _bar(base + timedelta(days=4), 107, 112, 108, 110),
    ]
    atr_vals = atr(atr_bars, period=3)
    assert atr_vals[:3] == [None, None, None]
    assert atr_vals[3] == pytest.approx(13.0 / 3.0, abs=1e-9)
    assert atr_vals[4] == pytest.approx(41.0 / 9.0, abs=1e-9)

    # 3. MACD (fast=2, slow=4, signal=2) worked EMA chain
    macd_pts = macd([10.0, 12.0, 14.0, 16.0, 22.0], fast=2, slow=4, signal=2)
    assert macd_pts[:3] == [None, None, None]
    assert macd_pts[3] is not None
    assert macd_pts[3].macd == pytest.approx(2.0, abs=1e-9)
    assert macd_pts[3].signal is None
    exp_macd4 = (59.0 / 3.0) - 16.6
    exp_sig4 = (2.0 + exp_macd4) / 2.0
    assert macd_pts[4] is not None
    assert macd_pts[4].macd == pytest.approx(exp_macd4, abs=1e-9)
    assert macd_pts[4].signal == pytest.approx(exp_sig4, abs=1e-9)
    assert macd_pts[4].histogram == pytest.approx(exp_macd4 - exp_sig4, abs=1e-9)

    # 4. Supertrend (period=2, mult=2.0) initial bullish -> ratchet -> flip bearish
    # bar2: ATR=4 -> hl2=104, upper=112, lower=96, close=104 >= 96 => bullish @ 96
    # bar3: ATR=4 -> hl2=106, basic_lower=98 > 96 => final_lower=98 => bullish @ 98
    # bar4: TR=16, ATR=10 -> close=92 < final_lower=98 => flip bearish @ final_upper=112
    st_bars = [
        _bar(base, 100, 102, 98, 100),
        _bar(base + timedelta(days=1), 101, 104, 100, 102),
        _bar(base + timedelta(days=2), 103, 106, 102, 104),
        _bar(base + timedelta(days=3), 105, 108, 104, 106),
        _bar(base + timedelta(days=4), 105, 106, 90, 92),
    ]
    st_pts = supertrend(st_bars, period=2, multiplier=2.0)
    assert st_pts[:2] == [None, None]
    assert st_pts[2] is not None and st_pts[2].direction == "bullish"
    assert st_pts[2].value == pytest.approx(96.0, abs=1e-9)
    assert st_pts[3] is not None and st_pts[3].direction == "bullish"
    assert st_pts[3].value == pytest.approx(98.0, abs=1e-9)
    assert st_pts[4] is not None and st_pts[4].direction == "bearish"
    assert st_pts[4].value == pytest.approx(112.0, abs=1e-9)

    # 5. ADX (Wilder period=2): worked +DI, -DI, DX, ADX check
    adx_bars = [
        _bar(base, 100, 102, 98, 100),
        _bar(base + timedelta(days=1), 101, 105, 100, 104),  # up=3, down=-2 -> pdm=3, mdm=0, TR=5
        _bar(base + timedelta(days=2), 104, 107, 101, 102),  # up=2, down=-1 -> pdm=2, mdm=0, TR=6
        # bar2 (idx=1): sm_tr=11, sm_pdm=5, sm_mdm=0 -> pdi=500/11, mdi=0, dx=100
        _bar(base + timedelta(days=3), 102, 104, 98, 99),    # pdm=0, mdm=3, TR=6
        # bar3 (idx=2): sm_tr=11.5, sm_pdm=2.5, sm_mdm=3 -> pdi=250/11.5, mdi=300/11.5
        _bar(base + timedelta(days=4), 99, 106, 99, 105),    # up=2, down=-1 -> pdm=2, mdm=0, TR=7
    ]
    adx_pts = adx(adx_bars, period=2)
    assert adx_pts[:2] == [None, None]
    assert adx_pts[2] is not None
    assert adx_pts[2].adx is None
    assert adx_pts[2].plus_di == pytest.approx(500.0 / 11.0, abs=1e-9)
    assert adx_pts[2].minus_di == pytest.approx(0.0, abs=1e-9)
    pdi3 = 100.0 * (2.5 / 11.5)
    mdi3 = 100.0 * (3.0 / 11.5)
    dx3 = 100.0 * abs(pdi3 - mdi3) / (pdi3 + mdi3)
    assert adx_pts[3] is not None
    assert adx_pts[3].plus_di == pytest.approx(pdi3, abs=1e-9)
    assert adx_pts[3].minus_di == pytest.approx(mdi3, abs=1e-9)
    assert adx_pts[3].adx == pytest.approx((100.0 + dx3) / 2.0, abs=1e-9)
    sm_tr4 = 11.5 - (11.5 / 2.0) + 7.0
    sm_pdm4 = 2.5 - (2.5 / 2.0) + 2.0
    sm_mdm4 = 3.0 - (3.0 / 2.0) + 0.0
    pdi4 = 100.0 * (sm_pdm4 / sm_tr4)
    mdi4 = 100.0 * (sm_mdm4 / sm_tr4)
    dx4 = 100.0 * abs(pdi4 - mdi4) / (pdi4 + mdi4)
    assert adx_pts[4] is not None
    assert adx_pts[4].adx == pytest.approx((((100.0 + dx3) / 2.0) + dx4) / 2.0, abs=1e-9)

    # 6. StochRSI (rsi_period=3, stoch_period=3, k_smooth=2, d_smooth=2)
    s_closes = [10.0, 11.0, 12.0, 13.0, 12.0, 11.0, 13.0, 14.0, 13.0]
    r_vals = rsi(s_closes, period=3)
    # Explicit RSI checks: first at idx=3 has gains=(1+1+1)/3=1, losses=0 => 100
    assert r_vals[3] == pytest.approx(100.0, abs=1e-9)
    # Raw RSI values from idx 3..8:
    raw_r = [v for v in r_vals if v is not None]
    raw_stoch = []
    for pos in range(2, len(raw_r)):
        win = raw_r[pos - 2 : pos + 1]
        lo, hi = min(win), max(win)
        raw_stoch.append(50.0 if hi == lo else ((raw_r[pos] - lo) / (hi - lo)) * 100.0)
    # With k_smooth=2, d_smooth=2: first valid d occurs at stoch index 2 (bar index 3 + 2 + 2 = 7)
    s_pts = stoch_rsi(s_closes, rsi_period=3, stoch_period=3, k_smooth=2, d_smooth=2)
    assert s_pts[6] is not None
    assert s_pts[6].k == pytest.approx((raw_stoch[0] + raw_stoch[1]) / 2.0, abs=1e-9)
    assert s_pts[6].d is None
    k1 = (raw_stoch[0] + raw_stoch[1]) / 2.0
    k2 = (raw_stoch[1] + raw_stoch[2]) / 2.0
    assert s_pts[7] is not None
    assert s_pts[7].k == pytest.approx(k2, abs=1e-9)
    assert s_pts[7].d == pytest.approx((k1 + k2) / 2.0, abs=1e-9)


def test_structure_hh_hl_and_breakout():
    base = datetime(2026, 1, 1, 9, 15, tzinfo=IST)
    # Construct oscillating higher highs and higher lows
    series = [
        100, 104, 108, 105, 102, 106, 112, 108, 105, 110, 116, 111, 107, 113, 120
    ]
    bars = [
        _bar(base + timedelta(days=i), p - 1, p + 1, p - 2, p, 100.0)
        for i, p in enumerate(series)
    ]
    report = analyze_structure(bars)
    assert report.trend == "bullish"
    assert report.structure_label == "HH/HL"


def test_weekly_and_monthly_resample_from_daily():
    mon = date(2026, 1, 5)  # Monday
    bars = [
        _bar(
            datetime(mon.year, mon.month, mon.day + i, tzinfo=IST),
            100 + i,
            105 + i,
            98,
            102 + i,
            50,
        )
        for i in range(5)
    ]
    next_mon = date(2026, 1, 12)
    bars.append(
        _bar(
            datetime(next_mon.year, next_mon.month, next_mon.day, tzinfo=IST),
            110,
            115,
            109,
            114,
            60,
        )
    )
    weekly = resample(bars, "1w")
    assert len(weekly) == 2
    assert weekly[0].open == Decimal("100")
    assert weekly[0].close == Decimal("106")
    assert weekly[0].volume == Decimal("250")

    feb = datetime(2026, 2, 2, tzinfo=IST)
    monthly = resample(bars + [_bar(feb, 120, 125, 118, 122, 80)], "1mo")
    assert len(monthly) == 2


def test_breadth_returns_unavailable_without_universe_and_ranks_sectors():
    empty_breadth = compute_breadth_and_movers([])
    assert empty_breadth["status"] == "UNAVAILABLE"

    sectors = compute_sector_performance(
        [
            {"exchange": "NSE", "tradingsymbol": "NIFTY IT", "change_pct": "1.25"},
            {"exchange": "NSE", "tradingsymbol": "NIFTY AUTO", "change_pct": "-0.50"},
        ]
    )
    assert sectors[0]["tradingsymbol"] == "NIFTY IT"

    breadth = compute_breadth_and_movers(
        [
            {
                "exchange": "NSE",
                "tradingsymbol": "INFY",
                "last_price": "1500",
                "change_pct": "1.50",
                "volume": "5000",
            },
            {
                "exchange": "NSE",
                "tradingsymbol": "TCS",
                "last_price": "3800",
                "change_pct": "-0.40",
                "volume": "3000",
            },
        ]
    )
    assert breadth["status"] == "OK"
    assert breadth["advances"] == 1
    assert breadth["declines"] == 1
    assert breadth["top_gainers"][0]["tradingsymbol"] == "INFY"
