"""Stage B contract tests for the provider-agnostic data layer (fixtures only, zero SDK calls)."""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

from app.config import Settings
from app.main import active_subscription_plan, create_app
from app.store import MemoryStore
from fastapi.testclient import TestClient
from indicators.structure import analyze_structure
from indicators.ta import compute_indicators
from ingest.backfill import BackfillPlanner
from ingest.candles import Bar, LiveCandleBuilder, TickEvent, bar_volume_freshness
from ingest.resample import resample
from market.breadth import compute_breadth_and_movers
from market.holidays import load_calendar
from market.session import IST
from providers.base import CandleRecord, InstrumentRecord, ProviderStatus, QuoteRecord
from providers.budget import RequestBudgetManager, RequestPriority
from providers.capabilities import (
    ProviderCapabilityDescriptor,
    get_capability_descriptor,
    load_provider_capabilities,
)
from providers.caps import SymbolRequest, enforce_symbol_cap
from providers.kite.provider import KiteProvider
from providers.poller import UniverseQuotePoller, load_breadth_universe
from providers.session_state import ProviderSessionState, evaluate_provider_session_state
from risk.costs import load_cost_schedule
from risk.lockout import DailyRiskState
from setups.engine import RiskConfigData, evaluate_setup

_ROOT = Path(__file__).resolve().parents[2]
_COSTS = load_cost_schedule(_ROOT / "config" / "costs.yaml")
_CALENDAR = load_calendar(_ROOT / "config" / "market_holidays.yaml")


class _FixtureProvider:
    """Explicitly labelled offline fixture provider (zero network/SDK calls)."""

    name = "groww_reference"

    def __init__(
        self,
        *,
        descriptor: ProviderCapabilityDescriptor,
        candles_by_token: dict[int, list[CandleRecord]] | None = None,
        fail_quotes: bool = False,
    ) -> None:
        self._desc = descriptor
        self._candles = candles_by_token or {}
        self.fail_quotes = fail_quotes
        self.quote_calls: list[list[tuple[str, str]]] = []
        self.hist_calls: list[tuple[int, datetime, datetime, str]] = []

    def capabilities(self) -> ProviderCapabilityDescriptor:
        return self._desc

    def status(self) -> ProviderStatus:
        return ProviderStatus(
            provider=self.name,
            connected=True,
            message="Fixture provider active",
            session_state=ProviderSessionState.ACTIVE.value,
        )

    def instruments(self) -> list[InstrumentRecord]:
        return []

    def quotes(self, keys: list[tuple[str, str]]) -> list[QuoteRecord]:
        self.quote_calls.append(list(keys))
        if self.fail_quotes:
            raise RuntimeError("rate limit 429 fixture")
        now = datetime(2026, 2, 18, 11, 0, tzinfo=IST)
        return [
            QuoteRecord(
                exchange=ex,
                tradingsymbol=sym,
                instrument_token=idx + 1,
                last_price=Decimal("100.00"),
                open=Decimal("99.00"),
                high=Decimal("101.00"),
                low=Decimal("98.50"),
                prev_close=Decimal("99.50"),
                volume=Decimal("1000"),
                source="fixture",
                exchange_timestamp=now,
                received_at=now,
            )
            for idx, (ex, sym) in enumerate(keys)
        ]

    def historical(
        self,
        instrument_token: int,
        start: datetime,
        end: datetime,
        interval: str,
    ) -> list[CandleRecord]:
        self.hist_calls.append((instrument_token, start, end, interval))
        bars = self._candles.get(instrument_token, [])
        return [b for b in bars if start <= b.open_time <= end]

    def can_stream(self) -> bool:
        return False

    def start_stream(self, subscriptions, on_quotes) -> None:
        del subscriptions, on_quotes

    def subscribe(self, subscriptions) -> None:
        del subscriptions

    def unsubscribe(self, tokens) -> None:
        del tokens

    def stop_stream(self) -> None:
        return None

    def volatility_index_symbol(self) -> tuple[str, str] | None:
        return self._desc.vix_symbol


def test_provider_capability_descriptors_load_from_config():
    catalog = load_provider_capabilities()
    assert {"unconfigured", "simulated", "kite", "groww_reference"} <= set(catalog.keys())

    groww = catalog["groww_reference"]
    assert groww.max_live_symbols == 1000
    assert groww.stream_carries_volume is False
    assert groww.single_instrument_quote_only is True
    assert groww.batch_quote_size == 50
    assert groww.supplies_option_greeks is True
    assert groww.supports_vix is True
    assert groww.vix_symbol == ("NSE", "INDIAVIX")
    assert groww.history_limits["1d"].max_days_per_request == 1095
    assert groww.history_limits["1d"].max_total_days is None
    assert groww.history_limits["1m"].max_total_days == 90
    assert groww.history_limits["4h"].canonical_interval == "240m"

    unconf = get_capability_descriptor("unconfigured")
    assert unconf.max_live_symbols == 0
    assert unconf.rate_limits.per_day == 0


def test_request_budget_manager_buckets_persistence_priority_and_backoff():
    base_desc = get_capability_descriptor("groww_reference")
    tight_desc = ProviderCapabilityDescriptor(
        provider_name="fixture_tight",
        max_live_symbols=10,
        rate_limits=type(base_desc.rate_limits)(per_second=2.0, per_minute=5, per_day=6),
        history_limits=base_desc.history_limits,
        batch_quote_size=50,
        single_instrument_quote_only=True,
        stream_carries_volume=False,
        supplies_option_greeks=True,
        supports_vix=False,
        vix_symbol=None,
        token_lifetime_hours=None,
        token_reset_rule="none",
    )
    store = MemoryStore()
    clock_now = [datetime(2026, 2, 18, 10, 0, tzinfo=IST)]
    mono = [100.0]

    mgr = RequestBudgetManager(
        tight_desc,
        store=store,
        reserve_for_critical_pct=0.20,  # reserves floor(6 * 0.2)=1 daily call for LIVE/WATCHLIST
        base_backoff_seconds=2.0,
        now_fn=lambda: clock_now[0],
        monotonic_fn=lambda: mono[0],
    )

    assert mgr.acquire(RequestPriority.LIVE_CRITICAL).allowed is True
    assert mgr.acquire(RequestPriority.WATCHLIST).allowed is True
    # per_second capacity is 2 -> 3rd immediate call is blocked cleanly
    sec_blocked = mgr.acquire(RequestPriority.BACKFILL)
    assert sec_blocked.allowed is False
    assert sec_blocked.reason == "per_second_rate_limit"

    mono[0] += 1.0  # refill per-second bucket
    assert mgr.acquire(RequestPriority.BREADTH_POLL).allowed is True
    mono[0] += 1.0
    assert mgr.acquire(RequestPriority.BACKFILL).allowed is True
    mono[0] += 1.0
    assert mgr.acquire(RequestPriority.BACKFILL).allowed is True

    # Used 5 of 6: remaining=1 <= reserve(1), so BACKFILL yields while LIVE_CRITICAL succeeds
    low_denied = mgr.acquire(RequestPriority.BACKFILL)
    assert low_denied.allowed is False
    assert low_denied.reason == "reserved_for_high_priority"

    # Re-create manager backed by same store: daily counter must persist across restarts
    mono[0] += 60.0
    reloaded = RequestBudgetManager(
        tight_desc,
        store=store,
        reserve_for_critical_pct=0.20,
        now_fn=lambda: clock_now[0],
        monotonic_fn=lambda: mono[0],
    )
    snap = reloaded.snapshot()
    assert snap["daily_used"] == 5
    assert snap["daily_remaining"] == 1
    assert snap["by_priority"]["LIVE_CRITICAL"] == 1
    assert reloaded.acquire(RequestPriority.LIVE_CRITICAL).allowed is True
    assert reloaded.acquire(RequestPriority.LIVE_CRITICAL).reason == "daily_quota_exhausted"

    # Rate-limit exponential backoff
    delay1 = reloaded.record_rate_limit()
    delay2 = reloaded.record_rate_limit()
    assert delay1 == 2.0 and delay2 == 4.0
    reloaded.record_success()
    assert reloaded.snapshot()["backoff_seconds"] == 0.0


def test_symbol_cap_guard_drops_lowest_priority_and_reports_them():
    reqs = [
        SymbolRequest(1, "NSE", "NIFTY 50", RequestPriority.LIVE_CRITICAL, "headline"),
        SymbolRequest(2, "NSE", "RELIANCE", RequestPriority.WATCHLIST, "watchlist"),
        SymbolRequest(3, "NSE", "TCS", RequestPriority.WATCHLIST, "watchlist"),
        SymbolRequest(4, "NSE", "NIFTY IT", RequestPriority.BREADTH_POLL, "sector"),
        SymbolRequest(5, "NSE", "NIFTY AUTO", RequestPriority.BREADTH_POLL, "sector"),
        SymbolRequest(6, "NSE", "NIFTY 50", RequestPriority.BREADTH_POLL, "dup_lower"),
    ]
    alloc = enforce_symbol_cap(reqs, max_live_symbols=3)
    assert set(alloc.admitted.values()) == {
        ("NSE", "NIFTY 50"),
        ("NSE", "RELIANCE"),
        ("NSE", "TCS"),
    }
    assert len(alloc.dropped) == 2
    assert {d.tradingsymbol for d in alloc.dropped} == {"NIFTY IT", "NIFTY AUTO"}
    assert all(d.drop_reason == "exceeds_max_live_symbols" for d in alloc.dropped)

    zero_cap = enforce_symbol_cap(reqs, max_live_symbols=0)
    assert zero_cap.admitted == {}
    assert all(d.drop_reason == "live_stream_disabled" for d in zero_cap.dropped)


def test_provider_session_state_machine_and_not_configured_hides_prices():
    now = datetime(2026, 2, 18, 12, 0, tzinfo=IST)
    assert (
        evaluate_provider_session_state(has_credentials=False, has_token=False, now=now)
        == ProviderSessionState.NOT_CONFIGURED
    )
    assert (
        evaluate_provider_session_state(has_credentials=True, has_token=False, now=now)
        == ProviderSessionState.LOGGED_OUT
    )
    assert (
        evaluate_provider_session_state(
            has_credentials=True,
            has_token=True,
            expires_at=now + timedelta(hours=2),
            now=now,
        )
        == ProviderSessionState.ACTIVE
    )
    assert (
        evaluate_provider_session_state(
            has_credentials=True,
            has_token=True,
            expires_at=now - timedelta(minutes=1),
            now=now,
        )
        == ProviderSessionState.EXPIRED
    )
    assert (
        evaluate_provider_session_state(
            has_credentials=True,
            has_token=True,
            expires_at=now + timedelta(hours=2),
            last_error="TokenException",
            now=now,
        )
        == ProviderSessionState.ERROR
    )

    store = MemoryStore()
    store.upsert_instruments(
        [
            InstrumentRecord("NSE", "NIFTY 50", "NIFTY 50", 1, None, "INDEX", "NSE", None, 1),
        ]
    )
    store.save_quote(
        1,
        last_price=Decimal("24123.45"),
        open_=Decimal("24000"),
        high=Decimal("24150"),
        low=Decimal("23980"),
        prev_close=Decimal("24050"),
        volume=None,
        change=Decimal("73.45"),
        change_pct=Decimal("0.31"),
        source="stale_cache",
        exchange_timestamp=now,
        received_at=now,
        freshness="STALE",
    )
    unconfigured = KiteProvider(api_key="", api_secret="", access_token=None, expires_at=None)
    settings = Settings(app_env="development", data_provider="kite", app_secret="test-secret")
    app = create_app(settings, store, unconfigured, clock=lambda: now)
    client = TestClient(app)

    status = client.get("/api/provider/status").json()
    assert status["session_state"] == "NOT_CONFIGURED"
    assert status["connected"] is False
    assert status["login_path"] is None
    assert "not configured" in status["message"].lower()

    quotes = client.get("/api/quotes").json()
    assert all(row["freshness"] == "UNAVAILABLE" for row in quotes["indices"])
    assert all(row["value_label"] != "live" for row in quotes["indices"])

    budget_res = client.get("/api/provider/budget")
    assert budget_res.status_code == 200
    assert budget_res.json()["capabilities"]["max_live_symbols"] == 0

    plan = active_subscription_plan(store, unconfigured)
    assert plan.admitted == {}


def test_price_only_tick_candles_merge_polled_volume_and_label_indicators():
    builder = LiveCandleBuilder()
    day = datetime(2026, 11, 30, 9, 15, tzinfo=IST)

    # Price-only stream emits ticks for 25 minutes with volume=None
    for i in range(25):
        t = day + timedelta(minutes=i)
        builder.ingest(1, TickEvent(Decimal(str(100 + i * 0.5)), t, volume=None), source="fixture")
        if i % 5 == 0:
            builder.ingest(
                1, TickEvent(Decimal(str(101 + i * 0.5)), t + timedelta(seconds=20), volume=None)
            )
    # Trigger close for minute 24
    builder.ingest(1, TickEvent(Decimal("112.5"), day + timedelta(minutes=25), volume=None))

    price_only_bars = [builder.current_bar(1, day + timedelta(minutes=i)) for i in range(25)]
    clean_bars = [b for b in price_only_bars if b is not None]
    assert len(clean_bars) == 25
    assert all(b.volume is None for b in clean_bars)
    assert all(bar_volume_freshness(b) == "UNAVAILABLE" for b in clean_bars)

    ind_unavail = compute_indicators(clean_bars)
    assert ind_unavail["vwap"]["status"] == "insufficient data"
    assert ind_unavail["vwap"]["volume_freshness"] == "UNAVAILABLE"
    assert analyze_structure(clean_bars).volume_spike["volume_freshness"] == "UNAVAILABLE"

    # Merge polled 1m candle volumes (leaving tick OHLC untouched, marking volume POLLED)
    polled = [
        Bar(
            open_time=day + timedelta(minutes=i),
            open=Decimal("999"),  # tick OHLC must stay intact!
            high=Decimal("999"),
            low=Decimal("999"),
            close=Decimal("999"),
            volume=Decimal("100000") if i < 24 else Decimal("300000"),
            is_gap=False,
            source="polled_1m",
        )
        for i in range(25)
    ]
    merged = builder.merge_polled_candles(1, polled, volume_freshness="POLLED")
    assert len(merged) == 25
    assert merged[0].open == Decimal("100")  # preserved from price-only tick
    assert merged[0].volume == Decimal("100000")
    assert merged[0].volume_freshness == "POLLED"

    # Also test single-bar quote volume attachment on minute 25
    q_merged = builder.merge_quote_volume(1, day + timedelta(minutes=25), Decimal("150000"))
    assert q_merged is not None and q_merged.volume_freshness == "POLLED"

    # Resample to 5m preserves POLLED volume_freshness
    bars_5m = resample(merged, "5m")
    assert all(b.volume_freshness == "POLLED" for b in bars_5m)

    ind_polled = compute_indicators(merged)
    assert ind_polled["vwap"]["status"] == "ok"
    assert ind_polled["vwap"]["volume_freshness"] == "POLLED"

    struct_polled = analyze_structure(merged)
    assert struct_polled.volume_spike["is_spike"] is True
    assert struct_polled.volume_spike["volume_freshness"] == "POLLED"

    # Volume breakout setup explicitly records POLLED volume freshness in facts & reasons
    breakout_bars = merged[:-1] + [
        Bar(
            open_time=merged[-1].open_time,
            open=Decimal("113.0"),
            high=Decimal("125.0"),
            low=Decimal("112.0"),
            close=Decimal("122.0"),
            volume=Decimal("300000"),
            is_gap=False,
            source="fixture",
            volume_freshness="POLLED",
        )
    ]
    setup = evaluate_setup(
        exchange="NSE",
        tradingsymbol="INFY",
        bars=breakout_bars,
        style="intraday",
        setup_type="volume_breakout",
        holding_period=None,
        lot_size=1,
        freshness="LIVE",
        session_state="OPEN",
        risk_config=RiskConfigData(),
        daily_risk_state=DailyRiskState(session_date=day.date()),
        open_positions_count=0,
        costs=_COSTS,
        now=day + timedelta(minutes=25),
    )
    assert setup.status == "actionable"
    assert setup.facts["volume_freshness"] == "POLLED"
    assert any("POLLED" in r for r in setup.supporting_indicators)


def test_backfill_planner_chunks_skips_stored_and_records_gaps_and_holidays():
    groww = get_capability_descriptor("groww_reference")
    store = MemoryStore()
    now = datetime(2026, 2, 18, 15, 30, tzinfo=IST)
    # 2026-01-26 is Republic Day holiday in market_holidays.yaml; 2026-02-14/15 weekend
    candles = [
        CandleRecord(
            open_time=datetime(2026, 2, 18, 9, 15, tzinfo=IST) + timedelta(minutes=5 * i),
            open=Decimal("100"),
            high=Decimal("101"),
            low=Decimal("99"),
            close=Decimal("100.5"),
            volume=Decimal("500"),
            source="fixture",
        )
        for i in range(5)
    ]
    provider = _FixtureProvider(descriptor=groww, candles_by_token={101: candles})
    mono_t = [100.0]

    def _adv_mono() -> float:
        mono_t[0] += 0.25  # paces chunks so per-second bucket refills cleanly
        return mono_t[0]

    budget = RequestBudgetManager(
        groww,
        store=store,
        now_fn=lambda: now,
        monotonic_fn=_adv_mono,
    )

    # Ask for 120 days of 5m history: groww max_total_days=90, max_days_per_request=15
    start_120d = now - timedelta(days=120)
    progress = BackfillPlanner.run_backfill(
        store=store,
        provider=provider,
        instrument_id=10,
        instrument_token=101,
        interval="5m",
        start=start_120d,
        end=now,
        descriptor=groww,
        budget=budget,
        calendar=_CALENDAR,
        now=now,
    )
    assert progress.status == "COMPLETE"
    assert progress.total_chunks == 6  # 90 / 15 days per request
    assert progress.candles_saved == 5
    gaps = store.list_history_gaps(10, "5m")
    reasons = {g["reason"] for g in gaps}
    assert "provider_history_window_exceeded" in reasons
    assert "CLOSED_WEEKEND" in reasons or "no_bars_returned" in reasons

    # Re-running on exact already-stored day [09:15..09:40] must make zero provider calls
    calls_before = len(provider.hist_calls)
    day_start = datetime(2026, 2, 18, 9, 15, tzinfo=IST)
    day_end = datetime(2026, 2, 18, 9, 36, tzinfo=IST)
    progress_repeat = BackfillPlanner.run_backfill(
        store=store,
        provider=provider,
        instrument_id=10,
        instrument_token=101,
        interval="5m",
        start=day_start,
        end=day_end,
        descriptor=groww,
        budget=budget,
        calendar=_CALENDAR,
        now=now,
    )
    assert len(provider.hist_calls) == calls_before
    assert progress_repeat.total_chunks == 0
    assert progress_repeat.skipped_ranges >= 1


def test_breadth_universe_config_and_poller_batch_vs_single_and_refresh_age():
    univ = load_breadth_universe()
    assert univ.universe_name == "NIFTY 100"
    assert len(univ.symbols) == 100

    groww = get_capability_descriptor("groww_reference")  # batch_quote_size=50
    budget = RequestBudgetManager(groww, monotonic_fn=lambda: 100.0)
    provider = _FixtureProvider(descriptor=groww)
    poller = UniverseQuotePoller(groww, budget)
    poll_time = datetime(2026, 2, 18, 11, 0, tzinfo=IST)

    res = poller.poll(provider, univ.keys(), priority=RequestPriority.BREADTH_POLL, now=poll_time)
    assert res.batches_sent == 2  # 100 symbols / 50 batch size
    assert len(res.quotes) == 100
    assert [len(batch) for batch in provider.quote_calls] == [50, 50]
    assert poller.refresh_age_seconds(now=poll_time + timedelta(seconds=12)) == 12

    # Single-instrument quote descriptor dispatches 1 symbol per call
    single_desc = ProviderCapabilityDescriptor(
        provider_name="single_fixture",
        max_live_symbols=10,
        rate_limits=groww.rate_limits,
        history_limits={},
        batch_quote_size=1,
        single_instrument_quote_only=True,
        stream_carries_volume=False,
        supplies_option_greeks=False,
        supports_vix=False,
        vix_symbol=None,
        token_lifetime_hours=None,
        token_reset_rule="none",
    )
    single_prov = _FixtureProvider(descriptor=single_desc)
    single_poller = UniverseQuotePoller(
        single_desc, RequestBudgetManager(single_desc, monotonic_fn=lambda: 100.0)
    )
    s_res = single_poller.poll(single_prov, univ.keys()[:3], now=poll_time)
    assert s_res.batches_sent == 3
    assert [len(batch) for batch in single_prov.quote_calls] == [1, 1, 1]

    breadth = compute_breadth_and_movers(
        [
            {"exchange": "NSE", "tradingsymbol": "INFY", "last_price": "1500", "change_pct": "1.2"},
            {"exchange": "NSE", "tradingsymbol": "TCS", "last_price": "3900", "change_pct": "-0.4"},
        ],
        universe_name=univ.universe_name,
        refreshed_at=poll_time,
        now=poll_time + timedelta(seconds=15),
    )
    assert breadth["universe_name"] == "NIFTY 100"
    assert breadth["refresh_age_seconds"] == 15
