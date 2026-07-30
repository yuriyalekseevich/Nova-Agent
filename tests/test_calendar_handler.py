from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from nova_agent.config.constants import (
    CALENDAR_APPROVE_BUTTON_LABEL,
    CALENDAR_BOOK_ANYWAY_BUTTON_LABEL,
    CALENDAR_BOOK_NEXT_SLOT_BUTTON_LABEL,
    CALENDAR_CONFLICT_DECLINE_BUTTON_LABEL,
    CALENDAR_DECLINE_BUTTON_LABEL,
    CALENDAR_HANDLER_NAME,
    CALENDAR_REQUEST_UNCLEAR_MESSAGE,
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
        next_slot: datetime | None = None,
        next_slot_error: Exception | None = None,
    ) -> None:
        self._is_free = is_free
        self._error = error
        self._next_slot = next_slot if next_slot is not None else START + timedelta(hours=1)
        self._next_slot_error = next_slot_error
        self.availability_calls: list[tuple[datetime, datetime]] = []
        self.next_slot_calls: list[tuple[datetime, int]] = []
        self.created_events: list[dict[str, Any]] = []

    async def check_availability(self, start_time: datetime, end_time: datetime) -> bool:
        self.availability_calls.append((start_time, end_time))
        if self._error is not None:
            raise self._error
        return self._is_free

    async def find_next_available_slot(
        self,
        start_time: datetime,
        duration_minutes: int,
    ) -> datetime:
        self.next_slot_calls.append((start_time, duration_minutes))
        if self._next_slot_error is not None:
            raise self._next_slot_error
        return self._next_slot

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
    next_slot: datetime | None = None,
    next_slot_error: Exception | None = None,
) -> tuple[CalendarHandler, _StubCalendarService, PendingEventStore]:
    calendar_service = _StubCalendarService(
        is_free=is_free,
        error=service_error,
        next_slot=next_slot,
        next_slot_error=next_slot_error,
    )
    store = PendingEventStore()
    handler = CalendarHandler(
        parser=_StubParser(request or _create_request(), parse_error),
        calendar_service=calendar_service,
        pending_events=store,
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


@pytest.mark.asyncio
async def test_a_clashing_slot_offers_overlap_next_free_and_decline() -> None:
    next_slot = START + timedelta(hours=1)
    handler, calendar_service, store = _build_handler(is_free=False, next_slot=next_slot)

    response = await _handle(handler)

    assert "busy" in response.text
    assert "Nearest free slot" in response.text
    assert [button.label for button in response.buttons] == [
        CALENDAR_BOOK_ANYWAY_BUTTON_LABEL,
        CALENDAR_BOOK_NEXT_SLOT_BUTTON_LABEL.format(time="Fri 31 Jul 2026, 16:00"),
        CALENDAR_CONFLICT_DECLINE_BUTTON_LABEL,
    ]
    overlap, book_next, decline = (
        parse_callback_data(user_id=USER_ID, chat_id=CHAT_ID, data=button.callback_data)
        for button in response.buttons
    )
    assert overlap.action is CallbackAction.CALENDAR_APPROVE_OVERLAP
    assert book_next.action is CallbackAction.CALENDAR_BOOK_NEXT_SLOT
    assert decline.action is CallbackAction.CALENDAR_DECLINE
    assert overlap.token == book_next.token == decline.token
    assert calendar_service.next_slot_calls == [(START, 60)]
    assert store.pending_count == 1
    claimed = store.claim(token=overlap.token, user_id=USER_ID, chat_id=CHAT_ID)
    assert claimed is not None
    assert claimed.alternative_start == next_slot


@pytest.mark.asyncio
async def test_a_clashing_slot_without_a_free_alternative_still_offers_overlap() -> None:
    handler, _, store = _build_handler(
        is_free=False,
        next_slot_error=CalendarUnavailableError("no slot"),
    )

    response = await _handle(handler)

    assert "could not find a nearby free slot" in response.text
    assert [button.label for button in response.buttons] == [
        CALENDAR_BOOK_ANYWAY_BUTTON_LABEL,
        CALENDAR_CONFLICT_DECLINE_BUTTON_LABEL,
    ]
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
