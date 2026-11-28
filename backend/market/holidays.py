"""Load config/market_holidays.yaml and sync to the Postgres cache when available."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path

import yaml

from market.session import IST, Calendar, DayInfo, SessionState

NSE_HOLIDAYS_URL = "https://www.nseindia.com/resources/exchange-communication-holidays"


def load_calendar(path: Path) -> Calendar:
    if not path.exists():
        return Calendar(coverage_years=frozenset(), days={}, source="missing")
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    years = frozenset(int(y) for y in raw.get("coverage_years") or [])
    days: dict[date, DayInfo] = {}
    for row in raw.get("holidays") or []:
        day = _date(row["date"])
        days[day] = DayInfo(day=day, kind="holiday", name=str(row.get("name") or "Holiday"))
    for row in raw.get("special_sessions") or []:
        day = _date(row["date"])
        days[day] = DayInfo(
            day=day,
            kind="special",
            name=str(row.get("name") or "Special session"),
            open_hhmm=row.get("open") or None,
            close_hhmm=row.get("close") or None,
        )
    source = f"yaml:{path.name}"
    read_on = raw.get("read_on")
    if read_on:
        source = f"{source} read {read_on}"
    return Calendar(coverage_years=years, days=days, source=source)


def sync_calendar_to_store(calendar: Calendar, store, *, now: datetime | None = None) -> None:
    """Persist YAML override/holidays and fetch status into the store."""
    stamp = now or datetime.now(IST)
    rows: list[tuple[date, str, datetime | None, datetime | None, str, str, datetime]] = []
    for day, info in calendar.days.items():
        if info.kind == "holiday":
            rows.append(
                (
                    day,
                    SessionState.CLOSED_HOLIDAY.value,
                    None,
                    None,
                    info.name,
                    "yaml_override",
                    stamp,
                )
            )
        elif info.kind == "special":
            open_at = _combine(day, info.open_hhmm)
            close_at = _combine(day, info.close_hhmm)
            state = (
                SessionState.SPECIAL_SESSION.value
                if open_at and close_at
                else SessionState.UNKNOWN.value
            )
            rows.append((day, state, open_at, close_at, info.name, "yaml_override", stamp))
    store.save_calendar_days(rows)
    valid_until = stamp + timedelta(days=1) if calendar.coverage_years else stamp
    last_error = None if calendar.coverage_years else "calendar file missing or empty"
    store.update_holiday_fetch_state(NSE_HOLIDAYS_URL, stamp, valid_until, last_error)


def _combine(day: date, hhmm: str | None) -> datetime | None:
    if not hhmm:
        return None
    hour, minute = hhmm.split(":")
    return datetime(day.year, day.month, day.day, int(hour), int(minute), tzinfo=IST)


def _date(value: object) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value))
