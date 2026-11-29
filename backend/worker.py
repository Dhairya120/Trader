"""Scheduler process. Holiday sync, risk reset, dump sync, news sync, and EOD reconcile.

The API process owns the browser WebSocket and KiteTicker socket.
This process does not open a second Kite WebSocket.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta

from app.config import Settings
from app.main import _bootstrap, _open_store, _saved_token, active_subscriptions
from app.scheduler import WorkerScheduler
from ingest.candles import Bar
from ingest.resample import resample
from market.holidays import load_calendar
from market.session import IST
from news.feeds import load_news_config
from outlook.service import load_runtime_outlook_configs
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

    scheduler = WorkerScheduler(
        settings=settings,
        store=store,
        provider=provider,
        calendar=calendar,
        news_config=news_config,
        outlook_config=outlook_config,
        events_calendar=events_calendar,
        bootstrap_fn=_bootstrap,
        reconcile_fn=lambda ist_now: _reconcile_with_summary(store, provider, ist_now),
    )

    while True:
        now = datetime.now(IST)
        res = scheduler.run_cycle(now, reload_calendar=(now.hour >= 8))
        ran = [
            f"{k}:{v.get('status')}"
            for k, v in (res.get("jobs") or {}).items()
            if not v.get("deduped")
        ]
        if ran:
            log.info("Scheduler cycle [%s]: %s", res["session_state"], ran)
        time.sleep(30)


def _reconcile_with_summary(store, provider, now: datetime) -> dict:
    if provider.status().connected:
        _reconcile(store, provider, now)
        return {"reconciled": True}
    return {"reconciled": False}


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
