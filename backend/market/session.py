"""NSE cash-session state machine. Times are Asia/Kolkata. No network."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from enum import Enum
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
PRE_OPEN = time(9, 0)
REGULAR_OPEN = time(9, 15)
REGULAR_CLOSE = time(15, 30)


class SessionState(str, Enum):
    CLOSED_WEEKEND = "CLOSED_WEEKEND"
    CLOSED_HOLIDAY = "CLOSED_HOLIDAY"
    PRE_OPEN = "PRE_OPEN"
    OPEN = "OPEN"
    POST_CLOSE = "POST_CLOSE"
    SPECIAL_SESSION = "SPECIAL_SESSION"
    UNKNOWN = "UNKNOWN"


@dataclass(frozen=True)
class DayInfo:
    """One IST calendar date from the holiday file or a fetched calendar."""

    day: date
    kind: str  # holiday | special | trading
    name: str = ""
    open_hhmm: str | None = None
    close_hhmm: str | None = None


@dataclass(frozen=True)
class Calendar:
    coverage_years: frozenset[int]
    days: dict[date, DayInfo]
    source: str


@dataclass(frozen=True)
class SessionSnapshot:
    state: SessionState
    label: str
    allows_live: bool
    detail: str | None = None

    @property
    def value_label(self) -> str:
        return "live" if self.allows_live else "last_known"


def _parse_hhmm(value: str) -> time:
    hour, minute = value.split(":")
    return time(int(hour), int(minute))


def _on_clock(now: datetime, hhmm: str) -> datetime:
    ist = now.astimezone(IST)
    clock = _parse_hhmm(hhmm)
    return ist.replace(hour=clock.hour, minute=clock.minute, second=0, microsecond=0)


def evaluate_session(now: datetime, calendar: Calendar) -> SessionSnapshot:
    """Return the session state for an aware datetime.

    Weekends do not need the holiday calendar. A weekday outside the calendar's
    coverage years is UNKNOWN. A special session with no published times is
    UNKNOWN so the UI does not assume the market is open.
    """
    if now.tzinfo is None:
        raise ValueError("session clock must be timezone-aware")
    ist = now.astimezone(IST)
    today = ist.date()
    info = calendar.days.get(today)

    if info is not None and info.kind == "special":
        if not info.open_hhmm or not info.close_hhmm:
            return SessionSnapshot(
                SessionState.UNKNOWN,
                f"{info.name}: timings are not in the loaded calendar",
                False,
                "special_times_unpublished",
            )
        start = _on_clock(ist, info.open_hhmm)
        end = _on_clock(ist, info.close_hhmm)
        if start <= ist <= end:
            return SessionSnapshot(
                SessionState.SPECIAL_SESSION,
                info.name,
                True,
            )
        if ist > end:
            return SessionSnapshot(
                SessionState.POST_CLOSE,
                f"{info.name} has ended",
                False,
            )
        return SessionSnapshot(
            SessionState.POST_CLOSE,
            f"{info.name} has not started",
            False,
            "before_special",
        )

    if ist.weekday() >= 5:
        return SessionSnapshot(
            SessionState.CLOSED_WEEKEND,
            "Market closed (weekend)",
            False,
        )

    if today.year not in calendar.coverage_years:
        return SessionSnapshot(
            SessionState.UNKNOWN,
            "Holiday calendar does not cover this date",
            False,
            "calendar_uncovered",
        )

    if info is not None and info.kind == "holiday":
        return SessionSnapshot(
            SessionState.CLOSED_HOLIDAY,
            f"Market closed ({info.name})",
            False,
        )

    clock = time(ist.hour, ist.minute, ist.second, ist.microsecond)
    if clock < PRE_OPEN:
        return SessionSnapshot(
            SessionState.POST_CLOSE,
            "Before pre-open. Pre-open starts at 09:00 IST",
            False,
            "before_pre_open",
        )
    if clock < REGULAR_OPEN:
        return SessionSnapshot(SessionState.PRE_OPEN, "Pre-open", True)
    if clock <= REGULAR_CLOSE:
        return SessionSnapshot(SessionState.OPEN, "Market open", True)
    return SessionSnapshot(
        SessionState.POST_CLOSE,
        "Market closed for the day",
        False,
    )


def previous_session_close(now: datetime, calendar: Calendar) -> datetime:
    """Last regular close at or before `now`, skipping holidays and weekends."""
    ist = now.astimezone(IST)
    day = ist.date()
    if ist.timetz().replace(tzinfo=None) < REGULAR_CLOSE or ist.weekday() >= 5:
        day = day - timedelta(days=1)
    for _ in range(14):
        probe = datetime.combine(day, time(15, 30), tzinfo=IST)
        snap = evaluate_session(probe, calendar)
        if snap.state == SessionState.OPEN:
            return probe
        day = day - timedelta(days=1)
    return datetime.combine(ist.date() - timedelta(days=1), time(15, 30), tzinfo=IST)
