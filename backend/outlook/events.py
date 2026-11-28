"""Scheduled macro, policy, and earnings calendar for Market Outlook."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml
from market.session import IST


@dataclass(frozen=True)
class ScheduledEvent:
    name: str
    category: str
    impact: str  # high | medium
    status: str  # CONFIRMED | TENTATIVE | UNKNOWN
    event_date: date | None
    time_local: str | None
    timezone: str
    affects: tuple[str, ...]
    source_url: str
    verified_on: str
    notes: str = ""

    def window_ist(self) -> tuple[datetime, datetime] | None:
        """Return (start_ist, end_ist) for dated events; full NSE session if time is unknown."""
        if self.event_date is None or self.status == "UNKNOWN":
            return None
        tz = ZoneInfo(self.timezone)
        if self.time_local:
            hh, mm = (int(part) for part in self.time_local.split(":"))
            dt_ist = datetime.combine(self.event_date, time(hh, mm), tzinfo=tz).astimezone(IST)
            return dt_ist, dt_ist
        start_ist = datetime.combine(self.event_date, time(9, 0), tzinfo=IST)
        end_ist = datetime.combine(self.event_date, time(15, 30), tzinfo=IST)
        return start_ist, end_ist


@dataclass(frozen=True)
class EventsCalendar:
    verified_on: str | None
    events: tuple[ScheduledEvent, ...]
    source: str


@dataclass(frozen=True)
class EventWindowFlags:
    event_in_horizon_window: bool
    has_unknown_major_event: bool
    minutes_to_next_high_event: float | None
    active_events: tuple[dict, ...]
    unknown_events: tuple[dict, ...]


def load_events_calendar(path: Path) -> EventsCalendar:
    if not path.exists():
        return EventsCalendar(verified_on=None, events=(), source="missing:events.yaml")
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    events: list[ScheduledEvent] = []
    for item in raw.get("events") or []:
        raw_date = item.get("date")
        ev_date = (
            raw_date
            if isinstance(raw_date, date)
            else (date.fromisoformat(str(raw_date)) if raw_date else None)
        )
        raw_time = item.get("time_local")
        events.append(
            ScheduledEvent(
                name=str(item.get("name") or "Unnamed event"),
                category=str(item.get("category") or "other"),
                impact=str(item.get("impact") or "medium").lower(),
                status=str(item.get("status") or "UNKNOWN").upper(),
                event_date=ev_date,
                time_local=str(raw_time) if raw_time else None,
                timezone=str(item.get("timezone") or "Asia/Kolkata"),
                affects=tuple(str(sym).upper() for sym in (item.get("affects") or ())),
                source_url=str(item.get("source_url") or ""),
                verified_on=str(item.get("verified_on") or raw.get("verified_on") or ""),
                notes=str(item.get("notes") or ""),
            )
        )
    return EventsCalendar(
        verified_on=str(raw.get("verified_on")) if raw.get("verified_on") else None,
        events=tuple(events),
        source=f"yaml:{path.name}",
    )


def evaluate_events(
    window_start: datetime,
    window_end: datetime,
    *,
    instrument: str,
    calendar: EventsCalendar,
    buffer_minutes: int = 60,
) -> EventWindowFlags:
    start_ist = window_start.astimezone(IST)
    end_ist = window_end.astimezone(IST)
    buf = timedelta(minutes=max(0, buffer_minutes))
    target_sym = instrument.strip().upper()

    active: list[dict] = []
    unknown: list[dict] = []
    high_event_in_window = False
    nearest_minutes: float | None = None

    for ev in calendar.events:
        if ev.affects and target_sym not in ev.affects:
            continue
        if ev.status == "UNKNOWN" or ev.event_date is None:
            unknown.append(
                {
                    "name": ev.name,
                    "category": ev.category,
                    "impact": ev.impact,
                    "status": "UNKNOWN",
                    "source_url": ev.source_url,
                }
            )
            continue

        span = ev.window_ist()
        if span is None:
            continue
        ev_start, ev_end = span
        # Check overlap with [start_ist - buf, end_ist + buf]
        if ev_end >= (start_ist - buf) and ev_start <= (end_ist + buf):
            active.append(
                {
                    "name": ev.name,
                    "category": ev.category,
                    "impact": ev.impact,
                    "status": ev.status,
                    "start_ist": ev_start.isoformat(),
                    "end_ist": ev_end.isoformat(),
                    "time_known": ev.time_local is not None,
                    "source_url": ev.source_url,
                }
            )
            if ev.impact == "high":
                high_event_in_window = True

        if ev.impact == "high" and ev_start >= start_ist:
            mins = (ev_start - start_ist).total_seconds() / 60.0
            if nearest_minutes is None or mins < nearest_minutes:
                nearest_minutes = round(mins, 1)

    return EventWindowFlags(
        event_in_horizon_window=high_event_in_window,
        has_unknown_major_event=bool(unknown),
        minutes_to_next_high_event=nearest_minutes,
        active_events=tuple(active),
        unknown_events=tuple(unknown),
    )

