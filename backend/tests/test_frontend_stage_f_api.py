"""Stage F tests: chart drawings API, in-app alerts engine, and journal analytics."""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

import yaml
from app.config import Settings
from app.main import create_app
from app.store import MemoryStore
from fastapi.testclient import TestClient
from market.session import IST
from news.ingest import NewsItemRecord
from paper.blotter import PaperTradeRecord
from paper.journal import JournalEntryRecord, compute_journal_analytics
from providers.base import QuoteRecord
from providers.factory import build_provider
from risk.lockout import DailyRiskState
from setups.engine import RiskConfigData, SetupEvaluation


def _make_client(clock=None):
    settings = Settings(
        _env_file=None,
        app_env="development",
        data_provider="simulated",
        app_secret="test-secret",
    )
    store = MemoryStore()
    provider = build_provider(settings)
    return create_app(settings, store, provider, clock=clock), store


def test_chart_drawings_crud_and_scoping():
    app, _ = _make_client()
    with TestClient(app) as client:
        samples = [
            {
                "id": "draw-horiz-1",
                "exchange": "NSE",
                "tradingsymbol": "NIFTY 50",
                "timeframe": "5m",
                "kind": "horizontal",
                "points": [{"time": 1700000000, "price": 24500.0}],
                "label": "Support 24500",
                "color": "#f59e0b",
            },
            {
                "id": "draw-trend-1",
                "exchange": "NSE",
                "tradingsymbol": "NIFTY 50",
                "timeframe": "5m",
                "kind": "trendline",
                "points": [
                    {"time": 1700000000, "price": 24400.0},
                    {"time": 1700003600, "price": 24620.0},
                ],
                "label": "Up trend",
                "color": "#60a5fa",
            },
            {
                "id": "draw-fib-1",
                "exchange": "NSE",
                "tradingsymbol": "NIFTY 50",
                "timeframe": "5m",
                "kind": "fibonacci",
                "points": [
                    {"time": 1700000000, "price": 24300.0},
                    {"time": 1700003600, "price": 24700.0},
                ],
                "label": "Fib 300-700",
                "color": "#a78bfa",
            },
            {
                "id": "draw-rect-1",
                "exchange": "NSE",
                "tradingsymbol": "NIFTY BANK",
                "timeframe": "1d",
                "kind": "rectangle",
                "points": [
                    {"time": 1700000000, "price": 51000.0},
                    {"time": 1700086400, "price": 52000.0},
                ],
                "label": "Supply zone",
                "color": "#34d399",
            },
        ]
        for payload in samples:
            res = client.post("/api/chart/drawings", json=payload)
            assert res.status_code == 200
            assert res.json()["drawing"]["id"] == payload["id"]

        bad = client.post(
            "/api/chart/drawings",
            json={**samples[0], "id": "draw-bad", "kind": "unknown_shape"},
        )
        assert bad.status_code == 400

        nifty_res = client.get(
            "/api/chart/drawings",
            params={"exchange": "NSE", "tradingsymbol": "NIFTY 50", "timeframe": "5m"},
        )
        assert nifty_res.status_code == 200
        ids = [d["id"] for d in nifty_res.json()["drawings"]]
        assert ids == ["draw-horiz-1", "draw-trend-1", "draw-fib-1"]

        bank_res = client.get(
            "/api/chart/drawings",
            params={"exchange": "NSE", "tradingsymbol": "NIFTY BANK", "timeframe": "1d"},
        )
        assert bank_res.status_code == 200
        assert [d["id"] for d in bank_res.json()["drawings"]] == ["draw-rect-1"]

        deleted = client.delete("/api/chart/drawings/draw-trend-1")
        assert deleted.status_code == 200
        assert deleted.json()["deleted"] is True

        after_del = client.get(
            "/api/chart/drawings",
            params={"exchange": "NSE", "tradingsymbol": "NIFTY 50", "timeframe": "5m"},
        )
        assert [d["id"] for d in after_del.json()["drawings"]] == ["draw-horiz-1", "draw-fib-1"]


def test_in_app_alerts_rules_lockout_news_setup_and_ack(monkeypatch):
    fixed_now = datetime(2026, 11, 27, 10, 15, tzinfo=IST)
    app, store = _make_client(clock=lambda: fixed_now)

    with TestClient(app) as client:
        row = store.get("NSE", "NIFTY 50")
        assert row is not None
        app.state.live_quotes[("NSE", "NIFTY 50")] = QuoteRecord(
            exchange="NSE",
            tradingsymbol="NIFTY 50",
            instrument_token=row.instrument_token,
            last_price=Decimal("24500.00"),
            open=Decimal("24420.00"),
            high=Decimal("24520.00"),
            low=Decimal("24400.00"),
            prev_close=Decimal("24410.00"),
            volume=None,
            source="fixture",
            exchange_timestamp=fixed_now,
            received_at=fixed_now,
        )

        # Invalid rule inputs rejected cleanly
        assert (
            client.post(
                "/api/alerts/rules",
                json={
                    "exchange": "NSE",
                    "tradingsymbol": "NIFTY 50",
                    "condition": "invalid",
                    "target_price": "24500",
                },
            ).status_code
            == 400
        )
        assert (
            client.post(
                "/api/alerts/rules",
                json={
                    "exchange": "NSE",
                    "tradingsymbol": "NIFTY 50",
                    "condition": "above",
                    "target_price": "-10",
                },
            ).status_code
            == 400
        )

        # Rule 1 triggers immediately (24500 >= 24450); Rule 2 stays armed (24500 > 24000)
        r_hit = client.post(
            "/api/alerts/rules",
            json={
                "exchange": "NSE",
                "tradingsymbol": "NIFTY 50",
                "condition": "above",
                "target_price": "24450",
            },
        )
        r_idle = client.post(
            "/api/alerts/rules",
            json={
                "exchange": "NSE",
                "tradingsymbol": "NIFTY 50",
                "condition": "below",
                "target_price": "24000",
            },
        )
        assert r_hit.status_code == 200 and r_idle.status_code == 200
        idle_id = r_idle.json()["rule"]["id"]

        # Daily lockout triggers critical risk_lockout alert
        store.save_daily_risk_state(
            DailyRiskState(
                session_date=fixed_now.date(),
                realized_loss_inr=Decimal("2500.00"),
                closed_trades_count=1,
                state="LOCKED_DAILY_LOSS",
                locked_at=fixed_now,
                reason="Daily loss limit reached",
            )
        )

        # Official breaking FACT news within 2h triggers info news alert
        store.save_news_items(
            [
                NewsItemRecord(
                    source="RBI_PRESS",
                    source_tier="official",
                    classification="FACT",
                    url="https://www.rbi.org.in/press-release-test",
                    title="RBI holds repo rate steady in MPC meeting",
                    body="Monetary Policy Committee kept policy repo rate unchanged.",
                    published_at=fixed_now - timedelta(minutes=25),
                    fetched_at=fixed_now,
                    content_hash="hash-rbi-breaking-1",
                )
            ]
        )

        # Actionable setup triggers setup_triggered alert
        def _fake_actionable_eval(**kwargs):
            return SetupEvaluation(
                exchange=kwargs["exchange"],
                tradingsymbol=kwargs["tradingsymbol"],
                style=kwargs["style"],
                setup_type=kwargs["setup_type"],
                status="actionable",
                no_trade_reason=None,
                direction="long",
                entry_low=Decimal("24480.00"),
                entry_high=Decimal("24510.00"),
                stop_loss=Decimal("24400.00"),
                target_1=Decimal("24630.00"),
                target_2=Decimal("24710.00"),
                target_3=Decimal("24790.00"),
                reward_risk=Decimal("1.80"),
                quantity=5,
                max_loss_inr=Decimal("400.00"),
                holding_period=kwargs["holding_period"],
                confidence_note="Test actionable setup",
                supporting_indicators=["ema20"],
                invalidation="Close below 24400",
                gap_risk=False,
                facts={},
                data_freshness="LIVE",
                analysis_at=fixed_now,
                backtest_sample_size=35,
                validation_status="VERIFIED",
            )

        monkeypatch.setattr("app.main.evaluate_setup", _fake_actionable_eval)
        setup_res = client.post(
            "/api/setups/evaluate",
            json={
                "exchange": "NSE",
                "tradingsymbol": "NIFTY 50",
                "style": "intraday",
                "setup_type": "opening_range_breakout",
            },
        )
        assert setup_res.status_code == 200
        assert setup_res.json()["status"] == "actionable"

        alerts_res = client.get("/api/alerts")
        assert alerts_res.status_code == 200
        body = alerts_res.json()
        assert body["channel"] == "IN_APP_ONLY"
        categories = {a["category"] for a in body["alerts"]}
        assert {"price_level", "risk_lockout", "news", "setup_triggered"} <= categories
        assert body["unread_count"] == 4

        # Polling /api/alerts again must dedupe existing alerts (no duplicates)
        alerts_res_2 = client.get("/api/alerts")
        assert alerts_res_2.json()["unread_count"] == 4

        # Acknowledge first alert and verify unread_count decreases
        first_id = body["alerts"][0]["id"]
        ack = client.post(f"/api/alerts/{first_id}/ack")
        assert ack.status_code == 200 and ack.json()["ok"] is True
        assert client.get("/api/alerts").json()["unread_count"] == 3
        assert client.post("/api/alerts/999999/ack").status_code == 404

        # Delete idle price rule
        del_rule = client.delete(f"/api/alerts/rules/{idle_id}")
        assert del_rule.status_code == 200 and del_rule.json()["deleted"] is True


def test_journal_analytics_reports_and_behavior_metrics():
    day1 = datetime(2026, 11, 2, 10, 0, tzinfo=IST)
    day2 = datetime(2026, 11, 10, 10, 0, tzinfo=IST)

    def _trade(
        tid: int,
        opened: datetime,
        pnl: str,
        entry: str = "100",
        exit_p: str = "103",
        stop: str = "98",
        target: str | None = "104",
        setup: str = "sr_breakout",
    ) -> PaperTradeRecord:
        return PaperTradeRecord(
            id=tid,
            setup_id=None,
            instrument_id=1,
            exchange="NSE",
            tradingsymbol="NIFTY 50",
            style="intraday",
            setup_type=setup,
            status="closed",
            direction="long",
            quantity=10,
            entry_price=Decimal(entry),
            exit_price=Decimal(exit_p),
            stop_loss=Decimal(stop),
            target=Decimal(target) if target else None,
            opened_at=opened,
            closed_at=opened + timedelta(minutes=30),
            pnl_inr=Decimal(pnl),
            charges_inr=Decimal("10.00"),
            price_source="SIMULATED",
        )

    trades = [
        # 4 trades on day1 (> max_trades_per_day=3 => overtrading day)
        _trade(1, day1, "300.00", setup="sr_breakout"),
        # Stop violation: risk=2, exit=97 (unit move = -3 < -2*1.05=-2.1)
        _trade(2, day1 + timedelta(hours=1), "-300.00", exit_p="97", setup="momentum"),
        # Poor planned R:R: target=102 => (102-100)/2 = 1.0 < 1.5
        _trade(
            3,
            day1 + timedelta(hours=2),
            "150.00",
            exit_p="101.5",
            target="102",
            setup="momentum",
        ),
        _trade(4, day1 + timedelta(hours=3), "250.00", setup="sr_breakout"),
        # 1 trade in following week on day2
        _trade(5, day2, "500.00", setup="pullback"),
    ]
    entries = [
        JournalEntryRecord(
            id=1,
            paper_trade_id=1,
            session_date=day1.date(),
            instrument_id=1,
            tradingsymbol="NIFTY 50",
            strategy="sr_breakout",
            notes="Followed plan",
            market_conditions="trending",
            emotional_notes="Calm",
            created_at=day1,
        ),
        JournalEntryRecord(
            id=2,
            paper_trade_id=2,
            session_date=day1.date(),
            instrument_id=1,
            tradingsymbol="NIFTY 50",
            strategy="momentum",
            notes="Entered late",
            market_conditions="choppy",
            emotional_notes="FOMO",
            created_at=day1 + timedelta(hours=1),
        ),
        JournalEntryRecord(
            id=3,
            paper_trade_id=5,
            session_date=day2.date(),
            instrument_id=1,
            tradingsymbol="NIFTY 50",
            strategy="pullback",
            notes="Patient",
            market_conditions="trending",
            emotional_notes="calm",
            created_at=day2,
        ),
    ]

    analytics = compute_journal_analytics(trades, entries, RiskConfigData(max_trades_per_day=3))
    assert analytics["total_journal_entries"] == 3
    assert analytics["total_closed_trades"] == 5
    assert analytics["overtrading_days"] == ["2026-11-02"]
    assert analytics["stop_violations"] == 1
    assert analytics["poor_rr_trades"] == 1
    assert analytics["discipline_score_pct"] == "60.0"

    assert len(analytics["daily_pnl"]) == 2
    assert analytics["daily_pnl"][0]["day"] == "2026-11-02"
    assert analytics["daily_pnl"][0]["trades"] == 4
    assert analytics["daily_pnl"][0]["wins"] == 3
    assert analytics["daily_pnl"][0]["net_pnl_inr"] == "400.00"

    assert len(analytics["weekly_pnl"]) == 2
    assert len(analytics["monthly_pnl"]) == 1
    assert analytics["monthly_pnl"][0]["month"] == "2026-11"
    assert analytics["monthly_pnl"][0]["net_pnl_inr"] == "900.00"

    assert analytics["emotion_breakdown"] == [
        {"emotion": "calm", "entries": 2},
        {"emotion": "fomo", "entries": 1},
    ]
    assert analytics["best_strategies"][0]["strategy"] == "sr_breakout"
    assert analytics["best_strategies"][0]["net_pnl_inr"] == "550.00"


def test_root_endpoint_and_docker_config_files():
    app, _ = _make_client()
    with TestClient(app) as client:
        root_res = client.get("/")
        assert root_res.status_code == 200
        payload = root_res.json()
        assert payload["service"] == "market-terminal"
        assert payload["health"] == "/health"
        assert payload["docs"] == "/docs"

    repo_root = Path(__file__).resolve().parents[2]
    compose = yaml.safe_load((repo_root / "docker-compose.yml").read_text(encoding="utf-8"))
    assert {"timescaledb", "redis", "backend", "worker", "frontend"} <= set(compose["services"])
    assert compose["services"]["backend"]["build"]["context"] == "."
    assert compose["services"]["backend"]["build"]["dockerfile"] == "backend/Dockerfile"
    assert compose["services"]["frontend"]["build"]["dockerfile"] == "frontend/Dockerfile"

    backend_df = (repo_root / "backend" / "Dockerfile").read_text(encoding="utf-8")
    assert "COPY config ./config" in backend_df
    assert "COPY data ./data" in backend_df
    assert "pip install --no-cache-dir -e ./backend" in backend_df

    frontend_df = (repo_root / "frontend" / "Dockerfile").read_text(encoding="utf-8")
    assert "NEXT_PUBLIC_API_URL" in frontend_df
    assert "./node_modules/.bin/next start" in frontend_df

    render_cfg = yaml.safe_load((repo_root / "render.yaml").read_text(encoding="utf-8"))
    service_names = {svc["name"] for svc in render_cfg["services"]}
    assert {"market-terminal-backend", "market-terminal-frontend"} <= service_names

    dockerignore = (repo_root / ".dockerignore").read_text(encoding="utf-8")
    assert ".env" in dockerignore
    assert ".kite_token.json" in dockerignore
    assert "backups/" in dockerignore

