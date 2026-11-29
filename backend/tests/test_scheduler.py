"""Stage D tests: IST worker schedules, idempotency, holiday/UNKNOWN guards, and diagnostics."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from ai.client import build_llm_router
from ai.config import load_llm_config
from app.config import Settings
from app.main import _bootstrap, create_app
from app.scheduler import WorkerScheduler
from app.store import MemoryStore
from fastapi.testclient import TestClient
from market.holidays import load_calendar
from market.session import IST, Calendar
from news.ingest import NewsItemRecord, compute_content_hash
from providers.factory import build_provider

ROOT = Path(__file__).resolve().parents[2]


def _base_settings(*, llm_provider: str = "") -> Settings:
    return Settings(
        _env_file=None,
        app_env="development",
        data_provider="simulated",
        app_secret="test-secret",
        llm_provider=llm_provider,
        llm_model="mock-deterministic-v1" if llm_provider == "mock" else "",
    )


def test_ist_schedule_windows_and_restart_idempotency():
    settings = _base_settings()
    store = MemoryStore()
    provider = build_provider(settings)
    calendar = load_calendar(ROOT / "config" / "market_holidays.yaml")
    _bootstrap(store, provider)

    counters = {"news": 0, "intraday": 0, "reconcile": 0}
    sample_news = NewsItemRecord(
        source="RBI Press Releases",
        source_tier="official",
        classification="FACT",
        url="https://rbi.org.in/sched/1",
        title="RBI releases weekly statistical supplement",
        body=None,
        published_at=datetime(2026, 11, 30, 8, 30, tzinfo=IST).astimezone(UTC),
        fetched_at=datetime(2026, 11, 30, 8, 40, tzinfo=IST).astimezone(UTC),
        content_hash=compute_content_hash("RBI releases weekly statistical supplement", None),
    )

    def _fetch_news():
        counters["news"] += 1
        return [sample_news], []

    def _intraday(ts: datetime):
        counters["intraday"] += 1
        return {"refreshed_at": ts.isoformat()}

    def _reconcile(ts: datetime):
        counters["reconcile"] += 1
        return {"reconciled_at": ts.isoformat()}

    sched = WorkerScheduler(
        settings=settings,
        store=store,
        provider=provider,
        calendar=calendar,
        fetch_news_fn=_fetch_news,
        intraday_refresh_fn=_intraday,
        reconcile_fn=_reconcile,
    )

    # 1. Pre-market window (08:45 IST, Monday Nov 30, 2026)
    t_pre = datetime(2026, 11, 30, 8, 45, tzinfo=IST)
    res_pre = sched.run_cycle(t_pre)
    assert res_pre["session_state"] == "PRE_OPEN" or res_pre["is_trading_day"] is True
    assert res_pre["jobs"]["pre_market_report"]["status"] == "SUCCESS"
    assert "intraday_refresh" not in res_pre["jobs"]
    assert "post_close_report" not in res_pre["jobs"]
    assert store.load_market_report(kind="pre_market", report_date=t_pre.date()) is not None

    # Idempotency even across a fresh WorkerScheduler instance
    sched_restarted = WorkerScheduler(
        settings=settings,
        store=store,
        provider=provider,
        calendar=calendar,
        fetch_news_fn=_fetch_news,
        intraday_refresh_fn=_intraday,
        reconcile_fn=_reconcile,
    )
    res_pre_dup = sched_restarted.run_cycle(datetime(2026, 11, 30, 8, 55, tzinfo=IST))
    assert res_pre_dup["jobs"]["pre_market_report"]["deduped"] is True
    assert counters["news"] == 1  # same 08:45 15m slot!

    # 2. Intraday OPEN window (10:15 IST + duplicate at 10:20 IST + next slot at 10:30 IST)
    t_open_1 = datetime(2026, 11, 30, 10, 15, tzinfo=IST)
    res_open_1 = sched_restarted.run_cycle(t_open_1)
    assert res_open_1["session_state"] == "OPEN"
    assert res_open_1["jobs"]["intraday_refresh"]["status"] == "SUCCESS"
    assert counters["intraday"] == 1

    res_open_dup = sched_restarted.run_cycle(datetime(2026, 11, 30, 10, 20, tzinfo=IST))
    assert res_open_dup["jobs"]["intraday_refresh"]["deduped"] is True
    assert counters["intraday"] == 1

    res_open_2 = sched_restarted.run_cycle(datetime(2026, 11, 30, 10, 30, tzinfo=IST))
    assert res_open_2["jobs"]["intraday_refresh"]["deduped"] is False
    assert counters["intraday"] == 2

    # 3. Post-close window (15:50 IST -> closing report, reconcile, and next-day prep)
    t_close = datetime(2026, 11, 30, 15, 50, tzinfo=IST)
    res_close = sched_restarted.run_cycle(t_close)
    assert res_close["session_state"] == "POST_CLOSE"
    assert res_close["jobs"]["post_close_report"]["status"] == "SUCCESS"
    assert res_close["jobs"]["next_day_prep"]["status"] == "SUCCESS"
    assert counters["reconcile"] == 1
    assert store.load_market_report(kind="closing", report_date=t_close.date()) is not None
    next_rep = store.load_market_report(kind="next_day_prep", report_date=t_close.date())
    assert next_rep is not None
    assert next_rep["payload"]["checklist"]

    # Second call in post-close dedupes closing & next_day_prep
    res_close_2 = sched_restarted.run_cycle(t_close + timedelta(minutes=20))
    assert res_close_2["jobs"]["post_close_report"]["deduped"] is True
    assert res_close_2["jobs"]["next_day_prep"]["deduped"] is True
    assert counters["reconcile"] == 1


def test_holiday_and_unknown_calendar_block_live_jobs_and_log_failures():
    settings = _base_settings()
    store = MemoryStore()
    provider = build_provider(settings)
    calendar = load_calendar(ROOT / "config" / "market_holidays.yaml")
    calls = {"intraday": 0, "news": 0}

    def _boom_news():
        calls["news"] += 1
        raise RuntimeError("RSS timeout simulated")

    def _intraday(_ts: datetime):
        calls["intraday"] += 1
        return {}

    # 1. Explicit exchange holiday (Dec 25, 2026 in market_holidays.yaml)
    sched = WorkerScheduler(
        settings=settings,
        store=store,
        provider=provider,
        calendar=calendar,
        fetch_news_fn=_boom_news,
        intraday_refresh_fn=_intraday,
    )
    res_hol = sched.run_cycle(datetime(2026, 12, 25, 8, 45, tzinfo=IST))
    assert res_hol["session_state"] == "CLOSED_HOLIDAY"
    assert res_hol["jobs"]["pre_market_report"]["status"] == "SKIPPED_HOLIDAY"
    assert res_hol["jobs"]["news_ingest_label"]["status"] == "FAILED"
    assert "RuntimeError: RSS timeout simulated" in (
        res_hol["jobs"]["news_ingest_label"]["error_message"] or ""
    )
    assert calls["intraday"] == 0
    assert store.load_market_report(kind="pre_market") is None

    # 2. UNKNOWN calendar (outside coverage_years -> NO live jobs executed anywhere)
    empty_cal = Calendar(coverage_years=frozenset({2026}), days={}, source="test_missing_2030")
    unknown_calls = {"news": 0, "intraday": 0, "reconcile": 0}
    sched_unknown = WorkerScheduler(
        settings=settings,
        store=MemoryStore(),
        provider=provider,
        calendar=empty_cal,
        fetch_news_fn=lambda: (unknown_calls.__setitem__("news", 1) or [], []),
        intraday_refresh_fn=lambda _t: unknown_calls.__setitem__("intraday", 1) or {},
        reconcile_fn=lambda _t: unknown_calls.__setitem__("reconcile", 1) or {},
    )
    res_unk = sched_unknown.run_cycle(datetime(2030, 6, 10, 10, 15, tzinfo=IST))
    assert res_unk["session_state"] == "UNKNOWN"
    assert res_unk["is_unknown_calendar"] is True
    assert unknown_calls == {"news": 0, "intraday": 0, "reconcile": 0}
    assert res_unk["jobs"]["intraday_refresh"]["status"] == "SKIPPED_UNKNOWN_CALENDAR"
    assert res_unk["outlook"]["actions"] == ["skipped:UNKNOWN_CALENDAR"]


def test_news_ingest_respects_daily_llm_budget_and_diagnostics_api():
    settings = _base_settings(llm_provider="mock")
    store = MemoryStore()
    provider = build_provider(settings)
    calendar = load_calendar(ROOT / "config" / "market_holidays.yaml")
    cfg = load_llm_config(None)
    router = build_llm_router(settings, store=store, llm_config=cfg)

    now = datetime(2026, 11, 30, 11, 0, tzinfo=IST)
    item = NewsItemRecord(
        source="RBI Press Releases",
        source_tier="official",
        classification="FACT",
        url="https://rbi.org.in/budget-check/1",
        title="RBI announces liquidity surplus measure",
        body=None,
        published_at=(now - timedelta(minutes=20)).astimezone(UTC),
        fetched_at=now.astimezone(UTC),
        content_hash=compute_content_hash("RBI announces liquidity surplus measure", None),
    )

    # Exhaust mock provider daily budget beforehand
    mock_limit = router._slots[0].config.safety_daily_budget
    store.record_llm_budget_usage(
        provider="mock",
        usage_date=now.date(),
        requests=mock_limit,
    )

    sched = WorkerScheduler(
        settings=settings,
        store=store,
        provider=provider,
        calendar=calendar,
        llm_router=router,
        fetch_news_fn=lambda: ([item], []),
    )
    res_budget = sched.run_cycle(now)
    job = res_budget["jobs"]["news_ingest_label"]
    assert job["status"] == "SKIPPED_BUDGET"
    assert job["summary_json"]["llm_budget_available"] is False
    assert job["summary_json"]["ai_labeled"] == 0
    assert len(store.list_llm_audit_logs()) == 0

    # API diagnostics & persisted report inspection
    store.save_market_report(
        report_date=now.date(),
        kind="pre_market",
        title="Pre-Market Brief",
        generated_at=now,
        session_state="PRE_OPEN",
        payload={
            "kind": "pre_market",
            "title": "Pre-Market Brief",
            "generated_at": now.isoformat(),
            "session_state": "PRE_OPEN",
            "session_label": "Pre-Open",
            "breadth_status": "OK",
            "breadth_summary": "Advances 30 / Declines 20",
            "fii_dii": "UNAVAILABLE",
            "global_cues": "UNAVAILABLE",
            "sector_leaders": {"top": None, "bottom": None},
        },
    )
    with TestClient(create_app(settings, store, provider, clock=lambda: now)) as client:
        diag = client.get("/api/diagnostics/jobs")
        assert diag.status_code == 200
        dbody = diag.json()
        assert dbody["session_state"] == "OPEN"
        assert dbody["unknown_calendar_guard_active"] is False
        assert any(j["job_name"] == "news_ingest_label" for j in dbody["job_statuses"])
        assert len(dbody["recent_runs"]) >= 1

        ov = client.get("/api/market/overview")
        assert ov.status_code == 200
        reports = ov.json()["reports"]
        assert reports["pre_market"]["persisted"] is True
        assert reports["pre_market"]["breadth_summary"] == "Advances 30 / Declines 20"
        assert "next_day_prep" in reports

        rep = client.get("/api/reports/latest")
        assert rep.status_code == 200
        assert len(rep.json()["history"]) >= 1
