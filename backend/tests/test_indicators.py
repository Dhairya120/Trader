"""Unit tests for Phase 2 indicators, structure detection, breadth, and resampling."""

from datetime import date, datetime, timedelta
from decimal import Decimal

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
