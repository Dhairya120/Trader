"""Provider guard, Kite contract tests using recorded fixtures, and API surface tests."""

from datetime import datetime, timedelta
from decimal import Decimal

from app.config import Settings
from app.main import create_app
from app.store import MemoryStore
from fastapi.testclient import TestClient
from ingest.candles import Bar
from market.session import IST
from providers.base import InstrumentRecord
from providers.factory import build_provider
from providers.kite.provider import KiteProvider, next_6am_ist, normalize_tick


class _RecordedKiteSDK:
    """Recorded KiteConnect client fixture (clearly labelled as fixture, never live)."""

    def __init__(self, *, fail_quote_with: Exception | None = None) -> None:
        self.fail_quote_with = fail_quote_with

    def set_access_token(self, _token: str) -> None:
        return

    def instruments(self, exchange: str) -> list[dict]:
        if exchange == "NSE":
            return [
                {
                    "exchange": "NSE",
                    "tradingsymbol": "NIFTY 50",
                    "name": "NIFTY 50",
                    "instrument_token": 256265,
                    "exchange_token": "1001",
                    "instrument_type": "EQ",
                    "segment": "INDICES",
                    "tick_size": 0.05,
                    "lot_size": 1,
                },
                {
                    "exchange": "NSE",
                    "tradingsymbol": "INFY",
                    "name": "INFOSYS LIMITED",
                    "instrument_token": 408065,
                    "exchange_token": "1594",
                    "instrument_type": "EQ",
                    "segment": "NSE",
                    "tick_size": 0.05,
                    "lot_size": 1,
                },
            ]
        return [
            {
                "exchange": "BSE",
                "tradingsymbol": "SENSEX",
                "name": "SENSEX",
                "instrument_token": 265,
                "exchange_token": "1",
                "instrument_type": "EQ",
                "segment": "INDICES",
                "tick_size": 0.05,
                "lot_size": 1,
            }
        ]

    def quote(self, keys: list[str]) -> dict:
        if self.fail_quote_with is not None:
            raise self.fail_quote_with
        now = datetime(2026, 1, 27, 11, 0, tzinfo=IST)
        out: dict[str, dict] = {}
        for key in keys:
            out[key] = {
                "instrument_token": 256265 if key == "NSE:NIFTY 50" else 408065,
                "last_price": 24510.35,
                "ohlc": {"open": 24400.0, "high": 24520.0, "low": 24380.0, "close": 24390.25},
                "volume": 125000 if "INFY" in key else None,
                "timestamp": now,
            }
        return out

    def historical_data(self, _token: int, _start: datetime, _end: datetime, _interval: str):
        base = datetime(2026, 1, 27, 9, 15, tzinfo=IST)
        return [
            {
                "date": base + timedelta(minutes=idx),
                "open": 100 + idx,
                "high": 102 + idx,
                "low": 99 + idx,
                "close": 101 + idx,
                "volume": 1000 + idx,
            }
            for idx in range(5)
        ]


class _TokenException(Exception):
    pass


_TokenException.__name__ = "TokenException"


def test_simulated_provider_is_refused_outside_development():
    settings = Settings(app_env="production", data_provider="simulated", app_secret="test")
    try:
        build_provider(settings)
    except RuntimeError as exc:
        assert "unreachable" in str(exc)
        return
    raise AssertionError("SimulatedProvider should not construct in production")


def test_kite_without_a_token_is_not_live():
    settings = Settings(
        app_env="development",
        data_provider="kite",
        kite_api_key="",
        kite_api_secret="",
        app_secret="test-secret",
    )
    provider = KiteProvider("", "", None, None)
    with TestClient(create_app(settings, MemoryStore(), provider)) as client:
        status = client.get("/api/provider/status").json()
        assert status["connected"] is False
        assert "log in" in status["message"]
        body = client.get("/api/quotes").json()
        prices = body["indices"] + body["sectors"] + body["watchlist"]
        assert prices
        assert all(row["freshness"] != "LIVE" for row in prices)
        assert all(row["last_price"] is None for row in prices)


def test_token_expiry_is_the_next_0600_ist():
    now = datetime(2026, 1, 27, 10, 0, tzinfo=IST)
    expiry = next_6am_ist(now)
    assert expiry.hour == 6
    assert expiry.date().isoformat() == "2026-01-28"
    early = datetime(2026, 1, 27, 5, 0, tzinfo=IST)
    assert next_6am_ist(early).date().isoformat() == "2026-01-27"


def test_kite_provider_contract_with_recorded_fixtures():
    now = datetime.now(IST)
    sdk = _RecordedKiteSDK()
    provider = KiteProvider("key", "secret", "fixture-token", next_6am_ist(now))
    provider._authed = lambda: sdk  # type: ignore[method-assign]

    instruments = provider.instruments()
    assert {(row.exchange, row.tradingsymbol) for row in instruments} >= {
        ("NSE", "NIFTY 50"),
        ("NSE", "INFY"),
        ("BSE", "SENSEX"),
    }

    quotes = provider.quotes([("NSE", "NIFTY 50"), ("NSE", "INFY")])
    assert len(quotes) == 2
    assert quotes[0].source == "kite"
    assert quotes[0].last_price == Decimal("24510.35")
    assert quotes[0].volume is None
    assert quotes[1].volume == Decimal("125000")

    candles = provider.historical(256265, now - timedelta(days=1), now, "minute")
    assert len(candles) == 5
    assert candles[0].open == Decimal("100")


def test_heartbeat_packet_is_ignored_by_tick_normalizer():
    subs = {256265: ("NSE", "NIFTY 50")}
    received = datetime(2026, 1, 27, 10, 0, tzinfo=IST)
    assert normalize_tick({"instrument_token": 256265}, subs, received) is None
    tick = normalize_tick(
        {
            "instrument_token": 256265,
            "last_price": 24500.5,
            "exchange_timestamp": received,
            "ohlc": {"open": 24400, "high": 24520, "low": 24390, "close": 24410},
        },
        subs,
        received,
    )
    assert tick is not None
    assert tick.last_price == Decimal("24500.5")
    assert tick.source == "kite"


def test_token_exception_invalidates_session_and_marks_unavailable():
    now = datetime.now(IST)
    invalidated = {"count": 0}
    sdk = _RecordedKiteSDK(fail_quote_with=_TokenException("Invalid `api_key` or `access_token`."))
    provider = KiteProvider(
        "key",
        "secret",
        "bad-token",
        next_6am_ist(now),
        on_session_invalid=lambda: invalidated.__setitem__("count", invalidated["count"] + 1),
    )
    provider._authed = lambda: sdk  # type: ignore[method-assign]
    try:
        provider.quotes([("NSE", "NIFTY 50")])
    except Exception:
        pass
    assert invalidated["count"] == 1
    assert provider.status().connected is False
    assert "session expired" in provider.status().message


def test_last_quotes_survive_when_provider_disconnects():
    store = MemoryStore()
    store.upsert_instruments(
        [
            InstrumentRecord(
                exchange="NSE",
                tradingsymbol="NIFTY 50",
                name="NIFTY 50",
                instrument_token=256265,
                exchange_token="1001",
                instrument_type="EQ",
                segment="INDICES",
                tick_size=Decimal("0.05"),
                lot_size=1,
            )
        ]
    )
    row = store.get("NSE", "NIFTY 50")
    assert row is not None
    stamp = datetime(2026, 1, 27, 15, 29, tzinfo=IST)
    store.save_quote(
        row.id,
        last_price=Decimal("24500.00"),
        open_=Decimal("24400.00"),
        high=Decimal("24550.00"),
        low=Decimal("24380.00"),
        prev_close=Decimal("24410.00"),
        volume=None,
        change=Decimal("90.00"),
        change_pct=Decimal("0.37"),
        source="kite",
        exchange_timestamp=stamp,
        received_at=stamp,
        freshness="STALE",
    )
    settings = Settings(app_env="development", data_provider="kite", app_secret="test-secret")
    provider = KiteProvider("", "", None, None)
    with TestClient(create_app(settings, store, provider)) as client:
        body = client.get("/api/quotes").json()
        nifty = next(item for item in body["indices"] if item["tradingsymbol"] == "NIFTY 50")
        assert nifty["last_price"] == "24500.00"
        assert nifty["freshness"] == "UNAVAILABLE"
        assert nifty["value_label"] == "last_known"


def test_watchlist_crud_and_candle_resampling_endpoints():
    settings = Settings(app_env="development", data_provider="simulated", app_secret="test-secret")
    store = MemoryStore()
    provider = build_provider(settings)
    frozen_now = datetime(2026, 11, 27, 11, 0, tzinfo=IST)
    with TestClient(create_app(settings, store, provider, clock=lambda: frozen_now)) as client:
        # Watchlist create, item add, search, delete
        created = client.post("/api/watchlists", json={"name": "Swing"}).json()
        assert created["name"] == "Swing"

        added = client.post(
            f"/api/watchlists/{created['id']}/items",
            json={"exchange": "nse", "tradingsymbol": "infy"},
        )
        assert added.status_code == 200
        assert added.json()["tradingsymbol"] == "INFY"

        matches = client.get("/api/instruments/search?q=INFY").json()
        assert any(item["tradingsymbol"] == "INFY" for item in matches)

        # Seed 1m bars and verify /api/candles resamples 5m anchored at 09:15 IST
        infy = store.get("NSE", "INFY")
        assert infy is not None
        start = frozen_now.replace(hour=9, minute=15, second=0, microsecond=0)
        one_min = [
            Bar(
                open_time=start + timedelta(minutes=idx),
                open=Decimal("1500") + Decimal(idx),
                high=Decimal("1505") + Decimal(idx),
                low=Decimal("1499") + Decimal(idx),
                close=Decimal("1501") + Decimal(idx),
                volume=Decimal("100"),
                is_gap=False,
                source="fixture",
            )
            for idx in range(5)
        ]
        store.save_candles(infy.id, "1m", one_min)
        res = client.get(
            "/api/candles",
            params={"instrument": "NSE:INFY", "timeframe": "5m", "from": start.isoformat()},
        )
        assert res.status_code == 200
        bars = res.json()["candles"]
        assert len(bars) == 1
        assert bars[0]["open"] == "1500"
        assert bars[0]["close"] == "1505"
        assert bars[0]["volume"] == "500"

        # Simulated quotes carry SIMULATED freshness
        quotes = client.get("/api/quotes").json()
        assert quotes["indices"]
        assert all(row["freshness"] == "SIMULATED" for row in quotes["indices"])

        assert client.delete(f"/api/watchlists/{created['id']}").status_code == 200


def test_candles_and_session_at_0026_ist_with_frozen_clock():
    settings = Settings(app_env="development", data_provider="simulated", app_secret="test-secret")
    store = MemoryStore()
    provider = build_provider(settings)
    post_midnight_now = datetime(2026, 11, 29, 0, 26, tzinfo=IST)
    with TestClient(
        create_app(settings, store, provider, clock=lambda: post_midnight_now)
    ) as client:
        sess = client.get("/api/session").json()
        assert sess["state"] == "CLOSED_WEEKEND"

        # Seed prior Friday's 09:15-09:19 IST bars and verify /api/candles finds them at 00:26 IST
        infy = store.get("NSE", "INFY")
        if infy is None:
            client.post(
                "/api/watchlists/1/items",
                json={"exchange": "NSE", "tradingsymbol": "INFY"},
            )
            infy = store.get("NSE", "INFY")
        assert infy is not None
        prev_session_start = datetime(2026, 11, 27, 9, 15, tzinfo=IST)
        one_min = [
            Bar(
                open_time=prev_session_start + timedelta(minutes=idx),
                open=Decimal("1500") + Decimal(idx),
                high=Decimal("1505") + Decimal(idx),
                low=Decimal("1499") + Decimal(idx),
                close=Decimal("1501") + Decimal(idx),
                volume=Decimal("100"),
                is_gap=False,
                source="fixture",
            )
            for idx in range(5)
        ]
        store.save_candles(infy.id, "1m", one_min)
        res = client.get("/api/candles", params={"instrument": "NSE:INFY", "timeframe": "5m"})
        assert res.status_code == 200
        bars = res.json()["candles"]
        assert len(bars) == 1
        assert bars[0]["open"] == "1500"
        assert bars[0]["close"] == "1505"


def test_cors_origins_cover_loopback_and_reject_wildcard():
    settings = Settings(cors_origins="https://terminal.example.com, *")
    origins = settings.allowed_origins
    assert "http://127.0.0.1:3000" in origins
    assert "http://localhost:3000" in origins
    assert "http://[::1]:3000" in origins
    assert "https://terminal.example.com" in origins
    assert "*" not in origins

    app = create_app(settings=settings, store=MemoryStore(), provider=build_provider(settings))
    with TestClient(app) as client:
        res_local = client.get("/health", headers={"Origin": "http://[::1]:3000"})
        assert res_local.headers.get("access-control-allow-origin") == "http://[::1]:3000"
        res_custom = client.get("/health", headers={"Origin": "https://terminal.example.com"})
        assert res_custom.headers.get("access-control-allow-origin") == "https://terminal.example.com"
        res_blocked = client.get("/health", headers={"Origin": "https://untrusted.example.com"})
        assert "access-control-allow-origin" not in res_blocked.headers
