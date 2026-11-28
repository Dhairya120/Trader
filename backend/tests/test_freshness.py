"""Freshness never calls a closed market LIVE, and fixtures stay labelled."""

from datetime import datetime, timedelta
from decimal import Decimal

from ingest.freshness import LIVE, SIMULATED, STALE, UNAVAILABLE, classify, value_label
from market.session import IST, SessionSnapshot, SessionState
from providers.base import QuoteRecord


def _session(allows: bool) -> SessionSnapshot:
    state = SessionState.OPEN if allows else SessionState.POST_CLOSE
    return SessionSnapshot(state, state.value, allows)


def _classify(age: float, *, kind: str = "index", allows: bool = True, source: str = "kite"):
    now = datetime(2026, 1, 27, 10, 0, tzinfo=IST)
    stamp = now - timedelta(seconds=age)
    return classify(
        now,
        stamp,
        session=_session(allows),
        kind=kind,
        provider_connected=True,
        source=source,
        stale_index_seconds=5,
        stale_equity_seconds=15,
        unavailable_seconds=30,
    )


def test_index_windows():
    assert _classify(4) == LIVE
    assert _classify(6) == STALE
    assert _classify(31) == UNAVAILABLE


def test_equity_is_more_tolerant():
    assert _classify(10, kind="equity") == LIVE
    assert _classify(16, kind="equity") == STALE


def test_closed_market_is_not_live():
    freshness = _classify(1, allows=False)
    assert freshness != LIVE
    assert value_label(_session(False), freshness) == "last_known"


def test_simulated_stays_simulated():
    freshness = _classify(1, source="simulated")
    assert freshness == SIMULATED
    assert value_label(_session(True), freshness) == "simulated"
    assert value_label(_session(False), freshness) == "last_known"


def test_fixture_quote_is_labelled_and_not_a_live_feed():
    now = datetime(2026, 1, 27, 10, 0, tzinfo=IST)
    quote = QuoteRecord(
        exchange="NSE",
        tradingsymbol="FIXTURE",
        instrument_token=1,
        last_price=Decimal("100"),
        open=Decimal("100"),
        high=Decimal("101"),
        low=Decimal("99"),
        prev_close=Decimal("100"),
        volume=None,
        source="fixture",
        exchange_timestamp=now,
        received_at=now,
    )
    assert quote.source == "fixture"
    assert "live" not in quote.source
    freshness = classify(
        now,
        quote.exchange_timestamp,
        session=_session(True),
        kind="equity",
        provider_connected=True,
        source=quote.source,
        stale_index_seconds=5,
        stale_equity_seconds=15,
        unavailable_seconds=30,
    )
    assert freshness == STALE
