from __future__ import annotations

import json
from datetime import datetime
from decimal import Decimal

import httpx
from app.config import Settings
from market.session import IST
from providers.factory import build_provider
from providers.groww.provider import GrowwProvider, _stable_token


def test_build_provider_groww():
    settings = Settings(
        _env_file=None,
        data_provider="groww",
        groww_api_key="g-key",
        groww_api_secret="g-secret",
        groww_access_token="g-token",
    )
    prov = build_provider(settings)
    assert isinstance(prov, GrowwProvider)
    assert prov.name == "groww"
    st = prov.status()
    assert st.connected is True
    assert prov.volatility_index_symbol() == ("NSE", "INDIA VIX")


def test_groww_authenticate_quotes_and_historical():
    seen_requests: list[tuple[str, str, dict[str, str]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_requests.append((request.method, request.url.path, dict(request.url.params)))
        if request.url.path == "/v1/token/api/access":
            body = json.loads(request.content.decode())
            assert body["key_type"] == "approval"
            assert len(body["checksum"]) == 64
            return httpx.Response(200, json={"payload": {"token": "daily-groww-jwt"}})
        if request.url.path == "/v1/live-data/ltp":
            return httpx.Response(
                200,
                json={"payload": {"NSE_NIFTY": 24310.5, "NSE_BANKNIFTY": 52120.0}},
            )
        if request.url.path == "/v1/live-data/ohlc":
            return httpx.Response(
                200,
                json={
                    "payload": {
                        "NSE_NIFTY": {
                            "open": 24180.0,
                            "high": 24340.0,
                            "low": 24150.0,
                            "close": 24200.0,
                        },
                        "NSE_BANKNIFTY": {
                            "open": 52000.0,
                            "high": 52200.0,
                            "low": 51900.0,
                            "close": 52010.0,
                        },
                    }
                },
            )
        if request.url.path == "/v1/live-data/quote":
            return httpx.Response(
                200,
                json={
                    "payload": {
                        "last_price": 24310.5,
                        "volume": 125000,
                        "ohlc": {
                            "open": 24180.0,
                            "high": 24340.0,
                            "low": 24150.0,
                            "close": 24200.0,
                        },
                    }
                },
            )
        if request.url.path == "/v1/historical/candle/range":
            return httpx.Response(
                200,
                json={
                    "payload": {
                        "candles": [
                            [1733024700, 24200.0, 24250.0, 24190.0, 24240.0, 10000],
                            [1733025000, 24240.0, 24310.5, 24235.0, 24305.0, 14500],
                        ]
                    }
                },
            )
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    prov = GrowwProvider(
        api_key="my-api-key",
        api_secret="my-api-secret",
        http_client=client,
    )

    assert prov.status().connected is False
    token, _expiry = prov.authenticate(datetime(2026, 12, 1, 9, 10, tzinfo=IST))
    assert token == "daily-groww-jwt"
    assert prov.status(datetime(2026, 12, 1, 9, 15, tzinfo=IST)).connected is True

    quotes = prov.quotes([("NSE", "NIFTY 50"), ("NSE", "NIFTY BANK")])
    assert len(quotes) == 2
    assert quotes[0].last_price == Decimal("24310.5")
    assert quotes[0].source == "groww"
    assert seen_requests[1][1] == "/v1/live-data/ltp"
    assert "NSE_NIFTY" in seen_requests[1][2]["exchange_symbols"]
    assert "NSE_BANKNIFTY" in seen_requests[1][2]["exchange_symbols"]

    tok = _stable_token("NSE", "NIFTY 50")
    candles = prov.historical(
        tok,
        datetime(2026, 12, 1, 9, 15, tzinfo=IST),
        datetime(2026, 12, 1, 9, 30, tzinfo=IST),
        "5minute",
    )
    assert len(candles) == 2
    assert candles[1].close == Decimal("24305.0")
    assert candles[1].volume == Decimal("14500")
