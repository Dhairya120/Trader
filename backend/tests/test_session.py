"""Session boundaries, including weekends, holidays, and the 09:00 / 09:15 / 15:30 edges."""

from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from market.holidays import load_calendar
from market.session import Calendar, DayInfo, SessionState, evaluate_session

IST_ZONE = ZoneInfo("Asia/Kolkata")
HOLIDAYS_YAML = Path(__file__).resolve().parents[2] / "config" / "market_holidays.yaml"


def _at(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=IST_ZONE)


def test_weekend_is_closed_without_a_calendar():
    snap = evaluate_session(_at("2026-11-28T10:00:00"), Calendar(frozenset(), {}, "none"))
    assert snap.state is SessionState.CLOSED_WEEKEND
    assert snap.allows_live is False


def test_weekday_without_calendar_is_unknown():
    snap = evaluate_session(_at("2026-11-27T10:00:00"), Calendar(frozenset(), {}, "none"))
    assert snap.state is SessionState.UNKNOWN
    assert snap.allows_live is False


def test_loaded_2026_calendar_boundaries():
    calendar = load_calendar(HOLIDAYS_YAML)
    assert evaluate_session(_at("2026-01-26T10:00:00"), calendar).state is (
        SessionState.CLOSED_HOLIDAY
    )
    assert evaluate_session(_at("2026-01-27T08:59:59"), calendar).detail == "before_pre_open"
    assert evaluate_session(_at("2026-01-27T09:00:00"), calendar).state is SessionState.PRE_OPEN
    assert evaluate_session(_at("2026-01-27T09:14:59"), calendar).state is SessionState.PRE_OPEN
    assert evaluate_session(_at("2026-01-27T09:15:00"), calendar).state is SessionState.OPEN
    assert evaluate_session(_at("2026-01-27T15:30:00"), calendar).state is SessionState.OPEN
    assert evaluate_session(_at("2026-01-27T15:30:01"), calendar).state is SessionState.POST_CLOSE
    assert evaluate_session(_at("2026-11-28T11:00:00"), calendar).state is (
        SessionState.CLOSED_WEEKEND
    )


def test_muhurat_without_published_times_is_unknown():
    calendar = load_calendar(HOLIDAYS_YAML)
    snap = evaluate_session(_at("2026-11-08T18:15:00"), calendar)
    assert snap.state is SessionState.UNKNOWN
    assert snap.detail == "special_times_unpublished"


def test_special_session_uses_its_own_window_on_a_weekend():
    day = datetime(2026, 11, 8).date()
    calendar = Calendar(
        frozenset({2026}),
        {day: DayInfo(day, "special", "Muhurat", "18:00", "19:15")},
        "test",
    )
    assert evaluate_session(_at("2026-11-08T18:30:00"), calendar).state is (
        SessionState.SPECIAL_SESSION
    )
    assert evaluate_session(_at("2026-11-08T19:16:00"), calendar).state is SessionState.POST_CLOSE


def test_naive_datetime_is_rejected():
    try:
        evaluate_session(datetime(2026, 1, 27, 10, 0), Calendar(frozenset({2026}), {}, "test"))
    except ValueError:
        return
    raise AssertionError("expected ValueError")
