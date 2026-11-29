"""Idempotent, holiday- and UNKNOWN-calendar-aware IST worker scheduler & report jobs."""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from ai.client import SafeLLMRouter, build_llm_router
from market.breadth import compute_breadth_and_movers, compute_sector_performance
from market.holidays import load_calendar, sync_calendar_to_store
from market.session import IST, Calendar, SessionSnapshot, SessionState, evaluate_session
from news.feeds import NewsConfig, load_news_config
from news.ingest import NewsItemRecord, enrich_news_item, fetch_news_feeds
from news.intelligence import process_news_intelligence
from outlook.config import OutlookConfig
from outlook.events import EventsCalendar
from outlook.ledger import LedgerRequiresPostgresError, list_unresolved_forecasts
from outlook.resolver import resolve_due_forecasts
from outlook.service import (
    OutlookSchedulerState,
    evaluate_and_log_instrument,
    load_runtime_outlook_configs,
    run_worker_outlook_cycle,
)
from providers.budget import RequestBudgetManager
from providers.capabilities import resolve_provider_capability
from providers.poller import UniverseQuotePoller, load_breadth_universe
from reports.skeletons import (
    build_closing_skeleton,
    build_next_day_prep_skeleton,
    build_pre_market_skeleton,
)

from app.config import Settings
from app.quotes import dashboard_rows, persist_quotes

log = logging.getLogger("worker.scheduler")

KNOWN_SCHEDULER_JOBS: tuple[str, ...] = (
    "pre_market_report",
    "intraday_refresh",
    "post_close_report",
    "next_day_prep",
    "news_ingest_label",
    "outlook_resolve",
)


def _slot_key_15m(ist: datetime) -> str:
    minute = (ist.minute // 15) * 15
    return f"{ist.date().isoformat()}T{ist.hour:02d}:{minute:02d}"


def build_report_inputs(
    *,
    store: Any,
    provider: Any,
    settings: Settings,
    calendar: Calendar,
    now: datetime,
    stale_after_hours: int | None = None,
) -> dict[str, Any]:
    """Gather stored dashboard rows, breadth, sector leaders, and fresh news."""
    ist = now.astimezone(IST)
    session_snap, cards, watch = dashboard_rows(
        store,
        provider,
        settings,
        calendar,
        live_cache={},
        now=ist,
    )
    session_dict = {
        "state": session_snap.state.value,
        "label": session_snap.label,
        "allows_live": session_snap.allows_live,
        "calendar": calendar.source,
    }
    indices = [row for row in cards if row["role"] == "headline"]
    sectors = compute_sector_performance([row for row in cards if row["role"] == "sector"])
    breadth_cfg = load_breadth_universe()
    breadth = compute_breadth_and_movers(
        watch,
        universe_name=breadth_cfg.universe_name,
        refreshed_at=None,
        now=ist,
    )
    news_records = store.load_news_items(limit=40) if hasattr(store, "load_news_items") else []
    stale_h = stale_after_hours or settings.news_stale_hours
    news_items = [
        enrich_news_item(item, now=ist.astimezone(UTC), stale_after_hours=stale_h)
        for item in news_records
    ]
    return {
        "session_snap": session_snap,
        "session": session_dict,
        "indices": indices,
        "sectors": sectors,
        "breadth": breadth,
        "news_items": news_items,
    }


class WorkerScheduler:
    """Runs scheduled IST market reports, news ingest/labelling, refresh, and outlook jobs."""

    def __init__(
        self,
        *,
        settings: Settings,
        store: Any,
        provider: Any,
        calendar: Calendar | None = None,
        news_config: NewsConfig | None = None,
        outlook_config: OutlookConfig | None = None,
        events_calendar: EventsCalendar | None = None,
        llm_router: SafeLLMRouter | None = None,
        fetch_news_fn: Callable[[], tuple[list[NewsItemRecord], list[dict]]] | None = None,
        intraday_refresh_fn: Callable[[datetime], dict[str, Any]] | None = None,
        reconcile_fn: Callable[[datetime], dict[str, Any]] | None = None,
        bootstrap_fn: Callable[[Any, Any], None] | None = None,
    ) -> None:
        self.settings = settings
        self.store = store
        self.provider = provider
        self.calendar = calendar or load_calendar(settings.holidays_path)
        self.news_config = news_config or load_news_config(settings.news_feeds_path)
        if outlook_config is not None and events_calendar is not None:
            self.outlook_config = outlook_config
            self.events_calendar = events_calendar
        else:
            o_cfg, ev_cal = load_runtime_outlook_configs()
            self.outlook_config = outlook_config or o_cfg
            self.events_calendar = events_calendar or ev_cal

        self.llm_router = (
            llm_router
            if llm_router is not None
            else build_llm_router(settings, store=store)
        )
        self.outlook_sched = OutlookSchedulerState()
        self._fetch_news_fn = fetch_news_fn
        self._intraday_refresh_fn = intraday_refresh_fn
        self._reconcile_fn = reconcile_fn
        self._bootstrap_fn = bootstrap_fn
        self._last_risk_date: date | None = None
        self._last_holiday_date: date | None = None
        self._last_sync_date: date | None = None

    def run_cycle(
        self,
        now: datetime | None = None,
        *,
        reload_calendar: bool = False,
    ) -> dict[str, Any]:
        """Execute all due IST jobs idempotently while obeying holiday and UNKNOWN guards."""
        ist = (now or datetime.now(IST)).astimezone(IST)
        today = ist.date()
        hhmm = ist.time()

        if self._last_risk_date != today:
            self.store.ensure_daily_risk_state(today)
            self._last_risk_date = today

        if reload_calendar or self._last_holiday_date is None or (
            ist.hour >= 8 and self._last_holiday_date != today
        ):
            if reload_calendar:
                self.calendar = load_calendar(self.settings.holidays_path)
            sync_calendar_to_store(self.calendar, self.store, now=ist)
            self._last_holiday_date = today

        session_snap: SessionSnapshot = evaluate_session(ist, self.calendar)
        is_unknown = session_snap.state == SessionState.UNKNOWN
        is_closed_day = session_snap.state in {
            SessionState.CLOSED_WEEKEND,
            SessionState.CLOSED_HOLIDAY,
        }
        is_trading_day = not (is_unknown or is_closed_day)

        results: dict[str, Any] = {
            "timestamp_ist": ist.isoformat(),
            "session_state": session_snap.state.value,
            "is_unknown_calendar": is_unknown,
            "is_trading_day": is_trading_day,
            "jobs": {},
        }

        if is_unknown:
            skip_key = today.isoformat()
            skip_jobs = (
                "pre_market_report",
                "intraday_refresh",
                "post_close_report",
                "next_day_prep",
                "outlook_resolve",
            )
            for live_job in skip_jobs:
                results["jobs"][live_job] = self._record_skip(
                    job_name=live_job,
                    run_key=skip_key,
                    session_state=session_snap.state.value,
                    status="SKIPPED_UNKNOWN_CALENDAR",
                    reason="UNKNOWN calendar: refusing all live worker jobs",
                    ist=ist,
                )
            results["outlook"] = {
                "horizons_due": [],
                "actions": ["skipped:UNKNOWN_CALENDAR"],
                "resolved": None,
                "recent_count": 0,
            }
            return results

        if (
            self._bootstrap_fn is not None
            and is_trading_day
            and (
                self._last_sync_date is None
                or (ist.hour == 8 and ist.minute >= 30 and self._last_sync_date != today)
            )
        ):
            self._bootstrap_fn(self.store, self.provider)
            self._last_sync_date = today

        day_key = today.isoformat()
        slot_key = _slot_key_15m(ist)

        # 1. Pre-market report (08:30 - 09:10 IST)
        if time(8, 30) <= hhmm <= time(9, 10):
            if is_closed_day:
                results["jobs"]["pre_market_report"] = self._record_skip(
                    job_name="pre_market_report",
                    run_key=day_key,
                    session_state=session_snap.state.value,
                    status="SKIPPED_HOLIDAY",
                    reason=f"Closed session: {session_snap.state.value}",
                    ist=ist,
                )
            else:
                results["jobs"]["pre_market_report"] = self._run_idempotent_job(
                    job_name="pre_market_report",
                    run_key=day_key,
                    session_state=session_snap.state.value,
                    ist=ist,
                    fn=lambda: self._run_pre_market_report(ist),
                )

        # 2. Intraday refresh while session is OPEN (or SPECIAL_SESSION)
        if (
            session_snap.state in {SessionState.OPEN, SessionState.SPECIAL_SESSION}
            and time(9, 15) <= hhmm < time(15, 30)
        ):
            results["jobs"]["intraday_refresh"] = self._run_idempotent_job(
                job_name="intraday_refresh",
                run_key=slot_key,
                session_state=session_snap.state.value,
                ist=ist,
                fn=lambda: self._run_intraday_refresh(ist),
            )

        # 3. Post-close closing report & next-day prep (>= 15:35 IST)
        if hhmm >= time(15, 35):
            if is_closed_day:
                results["jobs"]["post_close_report"] = self._record_skip(
                    job_name="post_close_report",
                    run_key=day_key,
                    session_state=session_snap.state.value,
                    status="SKIPPED_HOLIDAY",
                    reason=f"Closed session: {session_snap.state.value}",
                    ist=ist,
                )
                results["jobs"]["next_day_prep"] = self._record_skip(
                    job_name="next_day_prep",
                    run_key=day_key,
                    session_state=session_snap.state.value,
                    status="SKIPPED_HOLIDAY",
                    reason=f"Closed session: {session_snap.state.value}",
                    ist=ist,
                )
            elif session_snap.state in {SessionState.POST_CLOSE, SessionState.SPECIAL_SESSION}:
                results["jobs"]["post_close_report"] = self._run_idempotent_job(
                    job_name="post_close_report",
                    run_key=day_key,
                    session_state=session_snap.state.value,
                    ist=ist,
                    fn=lambda: self._run_post_close_report(ist),
                )
                results["jobs"]["next_day_prep"] = self._run_idempotent_job(
                    job_name="next_day_prep",
                    run_key=day_key,
                    session_state=session_snap.state.value,
                    ist=ist,
                    fn=lambda: self._run_next_day_prep(ist),
                )

        # 4. News ingest & budget-aware LLM labelling (every 15m slot)
        results["jobs"]["news_ingest_label"] = self._run_idempotent_job(
            job_name="news_ingest_label",
            run_key=slot_key,
            session_state=session_snap.state.value,
            ist=ist,
            fn=lambda: self._run_news_ingest_and_label(ist),
        )

        # 5. Outlook schedule (pre_market / intraday / next_session) + outcome resolver
        results["jobs"]["outlook_resolve"] = self._run_idempotent_job(
            job_name="outlook_resolve",
            run_key=slot_key,
            session_state=session_snap.state.value,
            ist=ist,
            fn=lambda: self._run_outlook_resolver(ist),
        )

        try:
            outlook_res = run_worker_outlook_cycle(
                store=self.store,
                provider=self.provider,
                now=ist,
                session_calendar=self.calendar,
                scheduler_state=self.outlook_sched,
                outlook_config=self.outlook_config,
                events_calendar=self.events_calendar,
                stale_index_seconds=self.settings.stale_index_seconds,
                stale_equity_seconds=self.settings.stale_equity_seconds,
                unavailable_seconds=self.settings.unavailable_seconds,
            )
            results["outlook"] = outlook_res
        except Exception as exc:
            log.exception("Worker outlook cycle failed")
            self._save_failure("outlook_cycle", slot_key, session_snap.state.value, ist, exc)
            results["outlook"] = {"error": str(exc)}

        return results

    def _run_pre_market_report(self, ist: datetime) -> dict[str, Any]:
        ctx = build_report_inputs(
            store=self.store,
            provider=self.provider,
            settings=self.settings,
            calendar=self.calendar,
            now=ist,
        )
        report = build_pre_market_skeleton(
            session=ctx["session"],
            indices=ctx["indices"],
            sectors=ctx["sectors"],
            breadth=ctx["breadth"],
            news_items=ctx["news_items"],
            as_of=ist,
        )
        self.store.save_market_report(
            report_date=ist.date(),
            kind="pre_market",
            title=report["title"],
            generated_at=ist,
            session_state=ctx["session"]["state"],
            payload=report,
        )
        return {"report_date": ist.date().isoformat(), "kind": "pre_market"}

    def _run_intraday_refresh(self, ist: datetime) -> dict[str, Any]:
        if self._intraday_refresh_fn is not None:
            return dict(self._intraday_refresh_fn(ist) or {})

        cap = resolve_provider_capability(self.provider)
        budget = RequestBudgetManager(cap, store=self.store, now_fn=lambda: ist)
        poller = UniverseQuotePoller(cap, budget)
        status = self.provider.status() if hasattr(self.provider, "status") else None
        if status is not None and getattr(status, "connected", False):
            quotes = poller.poll_universe(self.provider, self.store, now=ist)
            if quotes:
                persist_quotes(self.store, quotes, is_live=True)
            return {"polled_quotes": len(quotes)}
        return {"polled_quotes": 0, "provider_connected": False}

    def _run_post_close_report(self, ist: datetime) -> dict[str, Any]:
        reconcile_summary: dict[str, Any] = {}
        if ist.time() >= time(15, 45) and self._reconcile_fn is not None:
            reconcile_summary = dict(self._reconcile_fn(ist) or {})

        ctx = build_report_inputs(
            store=self.store,
            provider=self.provider,
            settings=self.settings,
            calendar=self.calendar,
            now=ist,
        )
        report = build_closing_skeleton(
            session=ctx["session"],
            indices=ctx["indices"],
            sectors=ctx["sectors"],
            breadth=ctx["breadth"],
            news_items=ctx["news_items"],
            as_of=ist,
        )
        self.store.save_market_report(
            report_date=ist.date(),
            kind="closing",
            title=report["title"],
            generated_at=ist,
            session_state=ctx["session"]["state"],
            payload=report,
        )
        return {
            "report_date": ist.date().isoformat(),
            "kind": "closing",
            **reconcile_summary,
        }

    def _run_next_day_prep(self, ist: datetime) -> dict[str, Any]:
        ctx = build_report_inputs(
            store=self.store,
            provider=self.provider,
            settings=self.settings,
            calendar=self.calendar,
            now=ist,
        )
        nifty_row = self.store.get("NSE", "NIFTY 50")
        bars = (
            self.store.load_candles(nifty_row.id, "1d", ist - timedelta(days=260), ist)
            if nifty_row is not None
            else []
        )
        outlook_ctx: dict[str, Any] | None = None
        if bars:
            eval_res = evaluate_and_log_instrument(
                store=self.store,
                exchange="NSE",
                tradingsymbol="NIFTY 50",
                horizon="next_session",
                now=ist,
                bars=bars,
                nifty_bars=None,
                bank_bars=None,
                data_freshness=ctx["session"]["state"],
                outlook_config=self.outlook_config,
                events_calendar=self.events_calendar,
                session_calendar=self.calendar,
                stale_after_hours=self.settings.news_stale_hours,
                persist=False,
            )
            outlook_ctx = eval_res.get("context")

        pending_n = 0
        try:
            pending_n = len(list_unresolved_forecasts(self.store, as_of=ist, limit=200))
        except LedgerRequiresPostgresError:
            pending_n = 0

        report = build_next_day_prep_skeleton(
            session=ctx["session"],
            indices=ctx["indices"],
            sectors=ctx["sectors"],
            breadth=ctx["breadth"],
            news_items=ctx["news_items"],
            outlook_context=outlook_ctx,
            pending_outcomes_count=pending_n,
            as_of=ist,
        )
        self.store.save_market_report(
            report_date=ist.date(),
            kind="next_day_prep",
            title=report["title"],
            generated_at=ist,
            session_state=ctx["session"]["state"],
            payload=report,
        )
        return {
            "report_date": ist.date().isoformat(),
            "kind": "next_day_prep",
            "pending_outcomes_count": pending_n,
        }

    def _run_news_ingest_and_label(self, ist: datetime) -> dict[str, Any]:
        if self._fetch_news_fn is not None:
            records, errors = self._fetch_news_fn()
        else:
            records, errors = fetch_news_feeds(self.news_config.feeds)
        inserted = self.store.save_news_items(records)

        has_budget = self._has_remaining_llm_budget(ist.date())
        intel_map = process_news_intelligence(
            records,
            store=self.store,
            router=self.llm_router if has_budget else None,
            now=ist.astimezone(UTC),
            stale_after_hours=self.settings.news_stale_hours,
            allow_llm=has_budget,
        )
        ai_count = sum(1 for v in intel_map.values() if v.get("explanation_source") == "AI")
        return {
            "fetched": len(records),
            "inserted": inserted,
            "feed_errors": len(errors),
            "ai_labeled": ai_count,
            "llm_budget_available": has_budget,
        }

    def _run_outlook_resolver(self, ist: datetime) -> dict[str, Any]:
        try:
            summary = resolve_due_forecasts(
                self.store,
                now=ist,
                flat_atr_multiple=self.outlook_config.flat_atr_multiple,
            )
            return {"ledger_active": True, **summary}
        except LedgerRequiresPostgresError:
            return {"ledger_active": False, "checked": 0, "resolved": 0, "pending_bars": 0}

    def _has_remaining_llm_budget(self, usage_date: date) -> bool:
        if self.llm_router is None or not self.llm_router.is_configured:
            return False
        for slot in self.llm_router._slots:
            usage = self.store.load_llm_budget_usage(slot.name, usage_date)
            if usage["requests_count"] < slot.config.safety_daily_budget:
                return True
        return False

    def _run_idempotent_job(
        self,
        *,
        job_name: str,
        run_key: str,
        session_state: str,
        ist: datetime,
        fn: Callable[[], dict[str, Any]],
    ) -> dict[str, Any]:
        existing = self.store.get_scheduler_job_run(job_name, run_key)
        if existing is not None and existing.get("status") in {
            "SUCCESS",
            "SKIPPED_HOLIDAY",
            "SKIPPED_UNKNOWN_CALENDAR",
        }:
            return {"job_name": job_name, "run_key": run_key, "deduped": True, **existing}

        started = ist
        try:
            summary = fn() or {}
            status = "SUCCESS"
            if summary.get("llm_budget_available") is False and (
                self.llm_router is not None and self.llm_router.is_configured
            ):
                status = "SKIPPED_BUDGET"
            entry = {
                "job_name": job_name,
                "run_key": run_key,
                "session_state": session_state,
                "status": status,
                "started_at": started.isoformat(),
                "finished_at": datetime.now(IST).isoformat()
                if started.date() == datetime.now(IST).date()
                else started.isoformat(),
                "summary_json": summary,
                "error_message": None,
            }
            self.store.save_scheduler_job_run(entry)
            return {"deduped": False, **entry}
        except Exception as exc:
            log.exception("Scheduled job %s [%s] failed", job_name, run_key)
            return self._save_failure(job_name, run_key, session_state, started, exc)

    def _record_skip(
        self,
        *,
        job_name: str,
        run_key: str,
        session_state: str,
        status: str,
        reason: str,
        ist: datetime,
    ) -> dict[str, Any]:
        existing = self.store.get_scheduler_job_run(job_name, run_key)
        if existing is not None and existing.get("status") == status:
            return {"deduped": True, **existing}
        entry = {
            "job_name": job_name,
            "run_key": run_key,
            "session_state": session_state,
            "status": status,
            "started_at": ist.isoformat(),
            "finished_at": ist.isoformat(),
            "summary_json": {"reason": reason},
            "error_message": None,
        }
        self.store.save_scheduler_job_run(entry)
        return {"deduped": False, **entry}

    def _save_failure(
        self,
        job_name: str,
        run_key: str,
        session_state: str,
        started: datetime,
        exc: Exception,
    ) -> dict[str, Any]:
        entry = {
            "job_name": job_name,
            "run_key": run_key,
            "session_state": session_state,
            "status": "FAILED",
            "started_at": started.isoformat(),
            "finished_at": started.isoformat(),
            "summary_json": {"error_type": type(exc).__name__},
            "error_message": f"{type(exc).__name__}: {exc}",
        }
        self.store.save_scheduler_job_run(entry)
        return {"deduped": False, **entry}
