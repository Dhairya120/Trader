"""Scheduler process. Holiday sync, risk reset, dump sync, news sync, and EOD reconcile.

The API process owns the browser WebSocket and KiteTicker socket.
This process does not open a second Kite WebSocket.
"""

from __future__ import annotations

import logging
import time
from datetime import date, datetime, timedelta

from app.config import Settings
from app.main import _bootstrap, _open_store, _saved_token, active_subscriptions
from ingest.candles import Bar
from ingest.resample import resample
from market.holidays import load_calendar, sync_calendar_to_store
from market.session import IST, SessionState, evaluate_session
from news.feeds import load_news_config
from news.ingest import fetch_news_feeds
from outlook.service import (
    OutlookSchedulerState,
    load_runtime_outlook_configs,
    run_worker_outlook_cycle,
)
from providers.factory import build_provider

log = logging.getLogger("worker")


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    settings = Settings()
    store, error = _open_store(settings)
    if error:
        log.warning("Database unavailable (%s). Worker will retry.", error)
    token, expiry = _saved_token(store, settings)
    provider = build_provider(
        settings,
        token,
        expiry,
        on_session_invalid=lambda: store.invalidate_session("kite"),
    )
    calendar = load_calendar(settings.holidays_path)
    news_config = load_news_config(settings.news_feeds_path)
    outlook_config, events_calendar = load_runtime_outlook_configs()
    outlook_sched = OutlookSchedulerState()
    last_risk_date: date | None = None
    last_holiday_date: date | None = None
    last_sync_date: date | None = None
    last_reconcile_date: date | None = None
    last_news_fetch: datetime | None = None

    while True:
        now = datetime.now(IST)
        today = now.date()

        if last_risk_date != today:
            store.ensure_daily_risk_state(today)
            last_risk_date = today

        if last_holiday_date is None or (now.hour >= 8 and last_holiday_date != today):
            calendar = load_calendar(settings.holidays_path)
            sync_calendar_to_store(calendar, store, now=now)
            last_holiday_date = today

        if (
            last_sync_date is None
            or (now.hour == 8 and now.minute >= 30 and last_sync_date != today)
        ):
            _bootstrap(store, provider)
            last_sync_date = today
            log.info("Instrument sync attempted at %s", now.isoformat())

        if last_news_fetch is None or (now - last_news_fetch) >= timedelta(minutes=15):
            try:
                records, errors = fetch_news_feeds(news_config.feeds)
                inserted = store.save_news_items(records)
                log.info("News sync: inserted=%s errors=%s", inserted, len(errors))
            except Exception:
                log.exception("News sync failed")
            last_news_fetch = now

        session_snap = evaluate_session(now, calendar)
        if (
            now.hour == 15
            and now.minute >= 45
            and last_reconcile_date != today
            and provider.status().connected
            and session_snap.state in {SessionState.POST_CLOSE, SessionState.SPECIAL_SESSION}
        ):
            _reconcile(store, provider, now)
            last_reconcile_date = today

        try:
            outlook_res = run_worker_outlook_cycle(
                store=store,
                provider=provider,
                now=now,
                session_calendar=calendar,
                scheduler_state=outlook_sched,
                outlook_config=outlook_config,
                events_calendar=events_calendar,
                stale_index_seconds=settings.stale_index_seconds,
                stale_equity_seconds=settings.stale_equity_seconds,
                unavailable_seconds=settings.unavailable_seconds,
            )
            if outlook_res["actions"]:
                log.info("Outlook cycle: %s", outlook_res["actions"])
        except Exception:
            log.exception("Outlook scheduler cycle failed")

        time.sleep(30)


def _reconcile(store, provider, now: datetime) -> None:
    """Reconcile today's 1m candles and daily history for the active dashboard universe."""
    start = now - timedelta(hours=8)
    day_start = now - timedelta(days=260)
    subs = active_subscriptions(store, provider)
    for token, (exchange, symbol) in subs.items():
        row = store.get(exchange, symbol)
        if row is None:
            continue
        try:
            candles = provider.historical(token, start, now, "minute")
        except Exception:
            log.exception("Reconcile failed for %s:%s", exchange, symbol)
            continue
        bars = [
            Bar(
                open_time=item.open_time,
                open=item.open,
                high=item.high,
                low=item.low,
                close=item.close,
                volume=item.volume,
                is_gap=item.open is None,
                source=item.source,
            )
            for item in candles
        ]
        if bars:
            store.save_candles(row.id, "1m", bars, reconciled_at=now)
            for tf in ("5m", "15m", "1h", "4h"):
                store.save_candles(row.id, tf, resample(bars, tf), reconciled_at=now)
            log.info("Reconciled %s 1-minute bars for %s:%s", len(bars), exchange, symbol)
        try:
            daily = provider.historical(token, day_start, now, "day")
        except Exception:
            log.exception("Daily backfill failed for %s:%s", exchange, symbol)
            continue
        daily_bars = [
            Bar(
                open_time=item.open_time,
                open=item.open,
                high=item.high,
                low=item.low,
                close=item.close,
                volume=item.volume,
                is_gap=item.open is None,
                source=item.source,
            )
            for item in daily
        ]
        if daily_bars:
            store.save_candles(row.id, "1d", daily_bars, reconciled_at=now)


if __name__ == "__main__":
    main()
