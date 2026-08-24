from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from nova_agent.config.constants import (
    CALENDAR_AGENDA_CLEAR_MESSAGE,
    CALENDAR_AGENDA_HEADER,
    CALENDAR_APPROVE_BUTTON_LABEL,
    CALENDAR_BOOK_ANYWAY_BUTTON_LABEL,
    CALENDAR_CONFLICT_DECLINE_BUTTON_LABEL,
    CALENDAR_DECLINE_BUTTON_LABEL,
    CALENDAR_FIND_ALTERNATIVES_BUTTON_LABEL,
    CALENDAR_HANDLER_NAME,
    CALENDAR_NO_SLOTS_MESSAGE,
    CALENDAR_REQUEST_UNCLEAR_MESSAGE,
    CALENDAR_SLOTS_HEADER,
    CALENDAR_UNAVAILABLE_MESSAGE,
)
from nova_agent.core.exceptions import CalendarUnavailableError, EventParsingError
from nova_agent.models.calendar import (
    CalendarAction,
    EventDraft,
    ParsedCalendarRequest,
    TimeWindow,
)
from nova_agent.models.callback import CallbackAction, parse_callback_data
from nova_agent.models.context import RequestContext
from nova_agent.models.message import IncomingMessage
from nova_agent.services.calendar.agenda_memory import LastAgendaStore
from nova_agent.services.calendar.deletion_state import PendingDeletionStore
from nova_agent.services.calendar.handlers import CalendarHandler
from nova_agent.services.calendar.state import PendingEventStore

KYIV = ZoneInfo("Europe/Kyiv")
START = datetime(2026, 7, 31, 15, 0, tzinfo=KYIV)
END = datetime(2026, 7, 31, 16, 0, tzinfo=KYIV)
USER_ID = 42
CHAT_ID = 77


class _StubParser:
    def __init__(self, request: ParsedCalendarRequest | None = None, error: Exception | None = None):
        self._request = request
        self._error = error
        self.calls = 0

    async def parse(
        self,
        message: IncomingMessage,
        context: RequestContext,
    ) -> ParsedCalendarRequest:
        _ = (message, context)
        self.calls += 1
        if self._error is not None:
            raise self._error
        assert self._request is not None
        return self._request


class _StubCalendarService:
    """Calendar double that records writes, so an un-approved write is visible."""

    def __init__(
        self,
        is_free: bool = True,
        error: Exception | None = None,
        events: list[dict[str, Any]] | None = None,
        slots: list[TimeWindow] | None = None,
    ) -> None:
        self._is_free = is_free
        self._error = error
        self._events = events if events is not None else []
        self._slots = slots
        self.availability_calls: list[tuple[datetime, datetime]] = []
        self.list_events_calls: list[tuple[datetime, datetime]] = []
        self.find_events_calls: list[tuple[datetime, datetime, str | None]] = []
        self.available_slots_calls: list[tuple[datetime, int, bool]] = []
        self.created_events: list[dict[str, Any]] = []
        self.deleted_event_ids: list[str] = []

    async def check_availability(self, start_time: datetime, end_time: datetime) -> bool:
        self.availability_calls.append((start_time, end_time))
        if self._error is not None:
            raise self._error
        return self._is_free

    async def list_events(
        self,
        start_time: datetime,
        end_time: datetime,
    ) -> list[dict[str, Any]]:
        self.list_events_calls.append((start_time, end_time))
        if self._error is not None:
            raise self._error
        return list(self._events)

    async def find_events(
        self,
        start_time: datetime,
        end_time: datetime,
        query: str | None = None,
    ) -> list[dict[str, Any]]:
        self.find_events_calls.append((start_time, end_time, query))
        if self._error is not None:
            raise self._error
        if not query:
            return list(self._events)
        needle = query.casefold()
        return [
            event
            for event in self._events
            if needle in str(event.get("summary") or "").casefold()
        ]

    async def delete_event(self, event_id: str) -> None:
        self.deleted_event_ids.append(event_id)
        if self._error is not None:
            raise self._error

    async def update_event(
        self,
        event_id: str,
        summary: str,
        start_time: datetime,
        end_time: datetime,
        description: str | None = None,
    ) -> dict[str, Any]:
        event = {
            "id": event_id,
            "summary": summary,
            "start_time": start_time,
            "end_time": end_time,
            "description": description,
        }
        self.created_events.append(event)
        if self._error is not None:
            raise self._error
        return event

    async def is_window_free_excluding(
        self,
        event_id: str,
        start_time: datetime,
        end_time: datetime,
    ) -> bool:
        _ = event_id
        return await self.check_availability(start_time, end_time)

    async def find_next_available_slot(
        self,
        start_time: datetime,
        duration_minutes: int,
    ) -> datetime:
        slots = await self.find_available_slots(start_time, duration_minutes, limit=1)
        return slots[0].start

    async def find_available_slots(
        self,
        after: datetime,
        duration_minutes: int,
        limit: int = 5,
        *,
        working_hours_only: bool = False,
    ) -> list[TimeWindow]:
        self.available_slots_calls.append((after, duration_minutes, working_hours_only))
        if self._error is not None:
            raise self._error
        if self._slots is not None:
            return self._slots[:limit]
        return [
            TimeWindow(start=after + timedelta(hours=1), end=after + timedelta(hours=2))
            for _ in range(limit)
        ]

    async def create_event(
        self,
        summary: str,
        start_time: datetime,
        end_time: datetime,
        description: str | None = None,
    ) -> dict[str, Any]:
        self.created_events.append(
            {
                "summary": summary,
                "start_time": start_time,
                "end_time": end_time,
                "description": description,
            }
        )
        return {"id": "evt-1"}


def _build_context() -> RequestContext:
    return RequestContext(
        user_id=USER_ID,
        chat_id=CHAT_ID,
        current_datetime=datetime(2026, 7, 30, 15, 30, tzinfo=KYIV),
        timezone="Europe/Kyiv",
    )


def _build_draft(description: str | None = None) -> EventDraft:
    return EventDraft(
        summary="Meeting with John",
        window=TimeWindow(start=START, end=END),
        description=description,
    )


def _create_request(description: str | None = None) -> ParsedCalendarRequest:
    return ParsedCalendarRequest(
        action=CalendarAction.CREATE_EVENT,
        draft=_build_draft(description),
    )


def _build_handler(
    request: ParsedCalendarRequest | None = None,
    parse_error: Exception | None = None,
    is_free: bool = True,
    service_error: Exception | None = None,
    events: list[dict[str, Any]] | None = None,
    slots: list[TimeWindow] | None = None,
) -> tuple[CalendarHandler, _StubCalendarService, PendingEventStore]:
    calendar_service = _StubCalendarService(
        is_free=is_free, error=service_error, events=events, slots=slots
    )
    store = PendingEventStore()
    handler = CalendarHandler(
        parser=_StubParser(request or _create_request(), parse_error),
        calendar_service=calendar_service,
        pending_events=store,
        pending_deletions=PendingDeletionStore(),
        agenda_memory=LastAgendaStore(),
    )
    return handler, calendar_service, store


async def _handle(handler: CalendarHandler, text: str = "Schedule a meeting with John tomorrow at 3 PM"):
    return await handler.handle(
        message=IncomingMessage(user_id=USER_ID, chat_id=CHAT_ID, text=text),
        context=_build_context(),
    )


@pytest.mark.asyncio
async def test_a_booking_request_is_never_written_without_approval() -> None:
    handler, calendar_service, store = _build_handler()

    response = await _handle(handler)

    assert calendar_service.created_events == []
    assert store.pending_count == 1
    assert response.provider == CALENDAR_HANDLER_NAME


@pytest.mark.asyncio
async def test_the_draft_offers_approve_and_decline_for_the_same_token() -> None:
    handler, _, _ = _build_handler()

    response = await _handle(handler)

    assert [button.label for button in response.buttons] == [
        CALENDAR_APPROVE_BUTTON_LABEL,
        CALENDAR_DECLINE_BUTTON_LABEL,
    ]
    approve, decline = (
        parse_callback_data(user_id=USER_ID, chat_id=CHAT_ID, data=button.callback_data)
        for button in response.buttons
    )
    assert approve.action is CallbackAction.CALENDAR_APPROVE
    assert decline.action is CallbackAction.CALENDAR_DECLINE
    assert approve.token == decline.token


@pytest.mark.asyncio
async def test_the_stored_draft_is_bound_to_the_requesting_conversation() -> None:
    handler, _, store = _build_handler()

    response = await _handle(handler)
    token = parse_callback_data(
        user_id=USER_ID, chat_id=CHAT_ID, data=response.buttons[0].callback_data
    ).token

    assert store.claim(token=token, user_id=999, chat_id=CHAT_ID) is None


@pytest.mark.asyncio
async def test_the_draft_shows_the_user_what_will_be_booked() -> None:
    handler, _, _ = _build_handler(_create_request(description="Quarterly planning"))

    response = await _handle(handler)

    assert "Meeting with John" in response.text
    assert "Fri 31 Jul 2026" in response.text
    assert "15:00-16:00" in response.text
    assert "Quarterly planning" in response.text
    assert "free" in response.text
    assert "(UTC)" not in response.text


@pytest.mark.asyncio
async def test_user_tz_prefers_the_named_session_zone() -> None:
    from nova_agent.services.calendar.handlers import _user_tz

    context = RequestContext(
        user_id=USER_ID,
        chat_id=CHAT_ID,
        # Deliberately mismatched tzinfo: the named zone must win for Croatia/Kyiv.
        current_datetime=datetime(2026, 7, 30, 19, 0, tzinfo=timezone.utc),
        timezone="Europe/Zagreb",
    )

    assert str(_user_tz(context)) == "Europe/Zagreb"


@pytest.mark.asyncio
async def test_draft_times_stored_in_utc_are_shown_in_the_users_timezone() -> None:
    """Presentation converts for display; the pending draft keeps the UTC instant."""
    utc_start = datetime(2026, 7, 31, 12, 0, tzinfo=timezone.utc)
    utc_end = datetime(2026, 7, 31, 13, 0, tzinfo=timezone.utc)
    request = ParsedCalendarRequest(
        action=CalendarAction.CREATE_EVENT,
        draft=EventDraft(
            summary="Meeting with John",
            window=TimeWindow(start=utc_start, end=utc_end),
        ),
    )
    handler, _, store = _build_handler(request)

    response = await _handle(handler)

    assert "15:00-16:00" in response.text
    assert "(UTC)" not in response.text
    assert "EEST" in response.text or "+03" in response.text
    token = parse_callback_data(
        user_id=USER_ID, chat_id=CHAT_ID, data=response.buttons[0].callback_data
    ).token
    pending = store.peek(token=token, user_id=USER_ID, chat_id=CHAT_ID)
    assert pending is not None
    assert pending.draft.window.start == utc_start
    assert pending.draft.window.end == utc_end


@pytest.mark.asyncio
async def test_agenda_event_times_in_utc_are_shown_in_the_users_timezone() -> None:
    day_start = datetime(2026, 7, 31, 0, 0, tzinfo=KYIV)
    day_end = datetime(2026, 7, 31, 23, 59, tzinfo=KYIV)
    request = ParsedCalendarRequest(
        action=CalendarAction.LIST_EVENTS,
        window=TimeWindow(start=day_start, end=day_end),
    )
    events = [
        {
            "id": "evt-standup",
            "summary": "Standup",
            "start": {"dateTime": "2026-07-31T07:00:00Z"},
            "end": {"dateTime": "2026-07-31T08:00:00Z"},
        }
    ]
    handler, _, _ = _build_handler(request, events=events)

    response = await _handle(handler, "Do I have meetings tomorrow?")

    assert "• 10:00 - 11:00 | Standup" in response.text
    assert "07:00" not in response.text
    assert len(response.buttons) == 2


@pytest.mark.asyncio
async def test_a_clashing_slot_offers_overlap_find_alternatives_and_decline() -> None:
    handler, calendar_service, store = _build_handler(is_free=False)

    response = await _handle(handler)

    assert "overlaps" in response.text
    assert [button.label for button in response.buttons] == [
        CALENDAR_BOOK_ANYWAY_BUTTON_LABEL,
        CALENDAR_FIND_ALTERNATIVES_BUTTON_LABEL,
        CALENDAR_CONFLICT_DECLINE_BUTTON_LABEL,
    ]
    overlap, find_alts, decline = (
        parse_callback_data(user_id=USER_ID, chat_id=CHAT_ID, data=button.callback_data)
        for button in response.buttons
    )
    assert overlap.action is CallbackAction.CALENDAR_APPROVE_OVERLAP
    assert find_alts.action is CallbackAction.CALENDAR_FIND_ALTERNATIVES
    assert decline.action is CallbackAction.CALENDAR_DECLINE
    assert overlap.token == find_alts.token == decline.token
    assert calendar_service.available_slots_calls == []
    assert store.pending_count == 1


@pytest.mark.asyncio
async def test_availability_is_checked_for_the_drafted_window() -> None:
    handler, calendar_service, _ = _build_handler()

    await _handle(handler)

    assert calendar_service.availability_calls == [(START, END)]


@pytest.mark.asyncio
async def test_no_draft_is_stored_when_the_calendar_is_unreachable() -> None:
    handler, _, store = _build_handler(service_error=CalendarUnavailableError("boom"))

    response = await _handle(handler)

    assert response.text == CALENDAR_UNAVAILABLE_MESSAGE
    assert response.buttons == ()
    assert store.pending_count == 0


@pytest.mark.asyncio
async def test_an_availability_question_answers_free_without_offering_buttons() -> None:
    request = ParsedCalendarRequest(
        action=CalendarAction.CHECK_AVAILABILITY,
        window=TimeWindow(start=START, end=END),
    )
    handler, _, store = _build_handler(request)

    response = await _handle(handler, "Am I free tomorrow at 3 PM?")

    assert "free" in response.text
    assert response.buttons == ()
    assert store.pending_count == 0


@pytest.mark.asyncio
async def test_an_availability_question_answers_busy() -> None:
    request = ParsedCalendarRequest(
        action=CalendarAction.CHECK_AVAILABILITY,
        window=TimeWindow(start=START, end=END),
    )
    handler, _, _ = _build_handler(request, is_free=False)

    response = await _handle(handler, "Am I free tomorrow at 3 PM?")

    assert "busy" in response.text


@pytest.mark.asyncio
async def test_a_multi_day_window_is_described_with_both_dates() -> None:
    request = ParsedCalendarRequest(
        action=CalendarAction.CHECK_AVAILABILITY,
        window=TimeWindow(start=START, end=START + timedelta(days=2)),
    )
    handler, _, _ = _build_handler(request)

    response = await _handle(handler, "Am I free this week?")

    assert "Fri 31 Jul 2026" in response.text
    assert "Sun 02 Aug 2026" in response.text


@pytest.mark.asyncio
async def test_an_empty_agenda_is_confirmed_as_clear() -> None:
    day_start = datetime(2026, 7, 31, 0, 0, tzinfo=KYIV)
    day_end = datetime(2026, 7, 31, 23, 59, tzinfo=KYIV)
    request = ParsedCalendarRequest(
        action=CalendarAction.LIST_EVENTS,
        window=TimeWindow(start=day_start, end=day_end),
    )
    handler, calendar_service, store = _build_handler(request)

    response = await _handle(handler, "Do I have meetings tomorrow?")

    assert response.text == CALENDAR_AGENDA_CLEAR_MESSAGE
    assert response.buttons == ()
    assert calendar_service.list_events_calls == [(day_start, day_end)]
    assert store.pending_count == 0


@pytest.mark.asyncio
async def test_an_agenda_with_events_is_rendered_as_a_markdown_list() -> None:
    day_start = datetime(2026, 7, 31, 0, 0, tzinfo=KYIV)
    day_end = datetime(2026, 7, 31, 23, 59, tzinfo=KYIV)
    request = ParsedCalendarRequest(
        action=CalendarAction.LIST_EVENTS,
        window=TimeWindow(start=day_start, end=day_end),
    )
    events = [
        {
            "id": "evt-standup",
            "summary": "Standup",
            "start": {"dateTime": "2026-07-31T10:00:00+03:00"},
            "end": {"dateTime": "2026-07-31T11:00:00+03:00"},
        },
        {
            "id": "evt-offsite",
            "summary": "Offsite",
            "start": {"date": "2026-07-31"},
            "end": {"date": "2026-08-01"},
        },
    ]
    handler, _, _ = _build_handler(request, events=events)

    response = await _handle(handler, "What's on my agenda tomorrow?")

    assert CALENDAR_AGENDA_HEADER in response.text
    assert "• 10:00 - 11:00 | Standup" in response.text
    assert "• All day | Offsite" in response.text
    assert "Tap 🗑️" in response.text
    assert len(response.buttons) >= 3


@pytest.mark.asyncio
async def test_find_slots_searches_working_hours_only_and_lists_results() -> None:
    now = datetime(2026, 7, 30, 21, 8, tzinfo=KYIV)
    morning = TimeWindow(
        start=datetime(2026, 7, 31, 9, 0, tzinfo=KYIV),
        end=datetime(2026, 7, 31, 10, 0, tzinfo=KYIV),
    )
    request = ParsedCalendarRequest(
        action=CalendarAction.FIND_SLOTS,
        window=TimeWindow(start=now, end=now + timedelta(hours=1)),
    )
    handler, calendar_service, store = _build_handler(request, slots=[morning])

    response = await _handle(handler, "nearest empty slots to book a new meeting")

    assert CALENDAR_SLOTS_HEADER in response.text
    assert "09:00-10:00" in response.text
    assert "22:" not in response.text
    assert calendar_service.available_slots_calls == [(now, 60, True)]
    assert response.buttons == ()
    assert store.pending_count == 0


@pytest.mark.asyncio
async def test_find_slots_reports_when_no_working_hour_gap_exists() -> None:
    now = datetime(2026, 7, 30, 21, 8, tzinfo=KYIV)
    request = ParsedCalendarRequest(
        action=CalendarAction.FIND_SLOTS,
        window=TimeWindow(start=now, end=now + timedelta(hours=1)),
    )
    handler, _, _ = _build_handler(request, slots=[])

    response = await _handle(handler, "find free slots")

    assert response.text == CALENDAR_NO_SLOTS_MESSAGE


@pytest.mark.asyncio
async def test_an_agenda_query_surfaces_calendar_outages() -> None:
    request = ParsedCalendarRequest(
        action=CalendarAction.LIST_EVENTS,
        window=TimeWindow(start=START, end=END),
    )
    handler, _, store = _build_handler(request, service_error=CalendarUnavailableError("boom"))

    response = await _handle(handler, "Do I have meetings tomorrow?")

    assert response.text == CALENDAR_UNAVAILABLE_MESSAGE
    assert store.pending_count == 0


@pytest.mark.asyncio
async def test_an_ambiguous_request_is_answered_with_the_models_question() -> None:
    request = ParsedCalendarRequest(
        action=CalendarAction.UNSUPPORTED,
        clarification="Which day did you mean?",
    )
    handler, calendar_service, store = _build_handler(request)

    response = await _handle(handler, "book something")

    assert response.text == "Which day did you mean?"
    assert response.buttons == ()
    assert calendar_service.availability_calls == []
    assert store.pending_count == 0


@pytest.mark.asyncio
async def test_a_parsing_failure_asks_the_user_to_rephrase() -> None:
    handler, calendar_service, store = _build_handler(parse_error=EventParsingError("bad json"))

    response = await _handle(handler)

    assert response.text == CALENDAR_REQUEST_UNCLEAR_MESSAGE
    assert calendar_service.availability_calls == []
    assert store.pending_count == 0


@pytest.mark.asyncio
async def test_delete_by_title_offers_confirmation_without_deleting() -> None:
    from nova_agent.config.constants import CALENDAR_DELETE_CONFIRM_BUTTON_LABEL
    from nova_agent.models.callback import CallbackAction, parse_callback_data

    request = ParsedCalendarRequest(
        action=CalendarAction.DELETE_EVENT,
        query="Danylo's Birthday",
    )
    events = [
        {
            "id": "evt-danylo",
            "summary": "Danylo's Birthday",
            "start": {"dateTime": "2026-10-16T00:00:00+03:00"},
            "end": {"dateTime": "2026-10-16T01:00:00+03:00"},
        }
    ]
    handler, calendar_service, _ = _build_handler(request, events=events)

    response = await _handle(handler, "delete Danylo's Birthday from calendar")

    assert "Danylo's Birthday" in response.text
    assert "Delete this from your calendar?" in response.text
    assert calendar_service.deleted_event_ids == []
    assert len(response.buttons) == 2
    assert response.buttons[0].label == CALENDAR_DELETE_CONFIRM_BUTTON_LABEL
    confirm = parse_callback_data(USER_ID, CHAT_ID, response.buttons[0].callback_data)
    assert confirm.action is CallbackAction.CALENDAR_DELETE_CONFIRM


@pytest.mark.asyncio
async def test_delete_not_found_explains_clearly() -> None:
    from nova_agent.config.constants import CALENDAR_DELETE_NOT_FOUND_MESSAGE

    request = ParsedCalendarRequest(
        action=CalendarAction.DELETE_EVENT,
        query="Danylo's Birthday",
    )
    handler, _, _ = _build_handler(request, events=[])

    response = await _handle(handler, "delete Danylo's Birthday")

    assert response.text == CALENDAR_DELETE_NOT_FOUND_MESSAGE
    assert response.buttons == ()


@pytest.mark.asyncio
async def test_delete_ignores_hallucinated_past_year_and_finds_by_title() -> None:
    request = ParsedCalendarRequest(
        action=CalendarAction.DELETE_EVENT,
        query="Meeting with SARA",
        window=TimeWindow(
            start=datetime(2021, 8, 1, 12, 0, tzinfo=KYIV),
            end=datetime(2021, 8, 1, 13, 0, tzinfo=KYIV),
        ),
    )
    events = [
        {
            "id": "evt-sara",
            "summary": "Meeting with SARA",
            "start": {"dateTime": "2026-08-01T12:00:00+03:00"},
            "end": {"dateTime": "2026-08-01T13:00:00+03:00"},
        }
    ]
    handler, calendar_service, _ = _build_handler(request, events=events)

    response = await _handle(handler, "delete Meeting with SARA")

    assert "Meeting with SARA" in response.text
    assert "Delete this from your calendar?" in response.text
    assert calendar_service.deleted_event_ids == []
    assert calendar_service.find_events_calls
    # Wide search, not the hallucinated 2021 window.
    searched_start, searched_end, queried = calendar_service.find_events_calls[0]
    assert queried == "Meeting with SARA"
    assert searched_start.year == 2026
    assert searched_start.month >= 7
    assert searched_end > searched_start
    assert not (searched_start.year == 2021 and searched_end.year == 2021)


@pytest.mark.asyncio
async def test_remove_it_uses_last_agenda_context() -> None:
    day_start = datetime(2026, 8, 1, 0, 0, tzinfo=KYIV)
    day_end = datetime(2026, 8, 1, 23, 59, tzinfo=KYIV)
    list_request = ParsedCalendarRequest(
        action=CalendarAction.LIST_EVENTS,
        window=TimeWindow(start=day_start, end=day_end),
    )
    events = [
        {
            "id": "evt-sara",
            "summary": "Meeting with SARA",
            "start": {"dateTime": "2026-08-01T12:00:00+03:00"},
            "end": {"dateTime": "2026-08-01T13:00:00+03:00"},
        }
    ]
    handler, calendar_service, _ = _build_handler(list_request, events=events)
    await _handle(handler, "meetings tomorrow")

    delete_handler = CalendarHandler(
        parser=_StubParser(
            ParsedCalendarRequest(action=CalendarAction.DELETE_EVENT, query="it")
        ),
        calendar_service=calendar_service,
        pending_events=PendingEventStore(),
        pending_deletions=PendingDeletionStore(),
        agenda_memory=handler._agenda_memory,
    )
    response = await delete_handler.handle(
        message=IncomingMessage(user_id=USER_ID, chat_id=CHAT_ID, text="remove it"),
        context=_build_context(),
    )

    assert "Meeting with SARA" in response.text
    assert "Delete this from your calendar?" in response.text


@pytest.mark.asyncio
async def test_move_it_to_nine_after_agenda_updates_event_when_free() -> None:
    day_start = datetime(2026, 8, 18, 0, 0, tzinfo=KYIV)
    day_end = datetime(2026, 8, 18, 23, 59, tzinfo=KYIV)
    list_request = ParsedCalendarRequest(
        action=CalendarAction.LIST_EVENTS,
        window=TimeWindow(start=day_start, end=day_end),
    )
    events = [
        {
            "id": "evt-atlet",
            "summary": "Meeting with Atlet company on Monday",
            "start": {"dateTime": "2026-08-18T12:00:00+02:00"},
            "end": {"dateTime": "2026-08-18T13:00:00+02:00"},
        }
    ]
    parser = _StubParser(
        ParsedCalendarRequest(action=CalendarAction.UNSUPPORTED, clarification="unused")
    )
    handler, calendar_service, _ = _build_handler(list_request, events=events, is_free=True)
    await _handle(handler, "meetings on Monday")

    move_handler = CalendarHandler(
        parser=parser,
        calendar_service=calendar_service,
        pending_events=PendingEventStore(),
        pending_deletions=PendingDeletionStore(),
        agenda_memory=handler._agenda_memory,
    )
    response = await move_handler.handle(
        message=IncomingMessage(user_id=USER_ID, chat_id=CHAT_ID, text="move it to 9 am"),
        context=_build_context(),
    )

    assert "Moved to" in response.text
    assert "Meeting with Atlet company on Monday" in response.text
    assert parser.calls == 0
    assert len(calendar_service.created_events) == 1
    updated = calendar_service.created_events[0]
    assert updated["start_time"] == datetime(2026, 8, 18, 9, 0, tzinfo=KYIV)


@pytest.mark.asyncio
async def test_move_it_to_nine_after_agenda_reports_busy_slot() -> None:
    day_start = datetime(2026, 8, 18, 0, 0, tzinfo=KYIV)
    day_end = datetime(2026, 8, 18, 23, 59, tzinfo=KYIV)
    list_request = ParsedCalendarRequest(
        action=CalendarAction.LIST_EVENTS,
        window=TimeWindow(start=day_start, end=day_end),
    )
    events = [
        {
            "id": "evt-atlet",
            "summary": "Meeting with Atlet company on Monday",
            "start": {"dateTime": "2026-08-18T12:00:00+02:00"},
            "end": {"dateTime": "2026-08-18T13:00:00+02:00"},
        }
    ]
    handler, calendar_service, _ = _build_handler(list_request, events=events, is_free=False)
    await _handle(handler, "meetings on Monday")

    move_handler = CalendarHandler(
        parser=_StubParser(
            ParsedCalendarRequest(action=CalendarAction.UNSUPPORTED, clarification="unused")
        ),
        calendar_service=calendar_service,
        pending_events=PendingEventStore(),
        pending_deletions=PendingDeletionStore(),
        agenda_memory=handler._agenda_memory,
    )
    response = await move_handler.handle(
        message=IncomingMessage(user_id=USER_ID, chat_id=CHAT_ID, text="перенеси на 9"),
        context=_build_context(),
    )

    assert "already busy" in response.text
    assert calendar_service.created_events == []
