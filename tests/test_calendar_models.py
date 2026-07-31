from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError

from nova_agent.models.calendar import (
    CalendarAction,
    EventDraft,
    ParsedCalendarRequest,
    PendingEvent,
    TimeWindow,
)

KYIV = ZoneInfo("Europe/Kyiv")
START = datetime(2026, 7, 31, 15, 0, tzinfo=KYIV)
END = datetime(2026, 7, 31, 16, 0, tzinfo=KYIV)
TOKEN = "v9BQUbyBsKcuCUvKGan1uQ"


def _build_window() -> TimeWindow:
    return TimeWindow(start=START, end=END)


def _build_draft() -> EventDraft:
    return EventDraft(summary="Meeting with John", window=_build_window())


def test_window_rejects_naive_datetimes() -> None:
    with pytest.raises(ValidationError):
        TimeWindow(start=START.replace(tzinfo=None), end=END)


def test_window_rejects_end_before_or_equal_to_start() -> None:
    with pytest.raises(ValidationError):
        TimeWindow(start=START, end=START)
    with pytest.raises(ValidationError):
        TimeWindow(start=END, end=START)


def test_window_exposes_duration() -> None:
    assert _build_window().duration == timedelta(hours=1)


def test_window_accepts_windows_spanning_timezones() -> None:
    window = TimeWindow(start=START, end=datetime(2026, 7, 31, 14, 0, tzinfo=timezone.utc))

    assert window.duration == timedelta(hours=2)


def test_draft_rejects_blank_summary() -> None:
    with pytest.raises(ValidationError):
        EventDraft(summary="", window=_build_window())


def test_draft_rejects_oversized_summary() -> None:
    with pytest.raises(ValidationError):
        EventDraft(summary="x" * 101, window=_build_window())


def test_draft_is_immutable() -> None:
    draft = _build_draft()

    with pytest.raises(ValidationError):
        draft.summary = "Something else"


def test_create_event_request_requires_a_draft() -> None:
    with pytest.raises(ValidationError):
        ParsedCalendarRequest(action=CalendarAction.CREATE_EVENT)


def test_availability_request_requires_a_window() -> None:
    with pytest.raises(ValidationError):
        ParsedCalendarRequest(action=CalendarAction.CHECK_AVAILABILITY)


def test_list_events_request_requires_a_window() -> None:
    with pytest.raises(ValidationError):
        ParsedCalendarRequest(action=CalendarAction.LIST_EVENTS)


def test_delete_event_request_requires_a_query() -> None:
    with pytest.raises(ValidationError):
        ParsedCalendarRequest(action=CalendarAction.DELETE_EVENT)


def test_find_slots_request_requires_a_window() -> None:
    with pytest.raises(ValidationError):
        ParsedCalendarRequest(action=CalendarAction.FIND_SLOTS)


def test_unsupported_request_requires_a_clarification() -> None:
    with pytest.raises(ValidationError):
        ParsedCalendarRequest(action=CalendarAction.UNSUPPORTED)


def test_valid_requests_are_accepted_for_each_action() -> None:
    assert ParsedCalendarRequest(
        action=CalendarAction.CREATE_EVENT, draft=_build_draft()
    ).draft is not None
    assert ParsedCalendarRequest(
        action=CalendarAction.CHECK_AVAILABILITY, window=_build_window()
    ).window is not None
    assert ParsedCalendarRequest(
        action=CalendarAction.LIST_EVENTS, window=_build_window()
    ).window is not None
    assert ParsedCalendarRequest(
        action=CalendarAction.FIND_SLOTS, window=_build_window()
    ).window is not None
    assert ParsedCalendarRequest(
        action=CalendarAction.UNSUPPORTED, clarification="Which day?"
    ).clarification == "Which day?"


def test_pending_event_rejects_a_malformed_token() -> None:
    with pytest.raises(ValidationError):
        PendingEvent(
            token="short",
            user_id=1,
            chat_id=2,
            draft=_build_draft(),
            expires_at=datetime.now(timezone.utc),
        )


def test_pending_event_rejects_naive_expiry() -> None:
    with pytest.raises(ValidationError):
        PendingEvent(
            token=TOKEN,
            user_id=1,
            chat_id=2,
            draft=_build_draft(),
            expires_at=datetime(2026, 7, 31, 15, 0),
        )


def test_pending_event_accepts_alternative_slots() -> None:
    pending = PendingEvent(
        token=TOKEN,
        user_id=1,
        chat_id=2,
        draft=_build_draft(),
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        alternative_slots=[
            TimeWindow(
                start=datetime(2026, 7, 31, 16, 0, tzinfo=KYIV),
                end=datetime(2026, 7, 31, 17, 0, tzinfo=KYIV),
            )
        ],
    )

    assert pending.alternative_slots is not None
    assert len(pending.alternative_slots) == 1


def test_pending_event_expiry_is_inclusive_of_the_deadline() -> None:
    expires_at = datetime(2026, 7, 31, 15, 0, tzinfo=timezone.utc)
    pending = PendingEvent(
        token=TOKEN,
        user_id=1,
        chat_id=2,
        draft=_build_draft(),
        expires_at=expires_at,
    )

    assert pending.is_expired(expires_at) is True
    assert pending.is_expired(expires_at - timedelta(seconds=1)) is False


def test_pending_event_ownership_requires_both_user_and_chat() -> None:
    pending = PendingEvent(
        token=TOKEN,
        user_id=1,
        chat_id=2,
        draft=_build_draft(),
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
    )

    assert pending.belongs_to(user_id=1, chat_id=2) is True
    assert pending.belongs_to(user_id=99, chat_id=2) is False
    assert pending.belongs_to(user_id=1, chat_id=99) is False
