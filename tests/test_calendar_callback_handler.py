from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from nova_agent.config.constants import (
    CALENDAR_CALLBACK_HANDLER_NAME,
    CALENDAR_CONFIRMATION_EXPIRED_MESSAGE,
    CALENDAR_EVENT_CANCELLED_MESSAGE,
    CALENDAR_EVENT_CREATE_FAILED_MESSAGE,
    CALENDAR_EVENT_CREATED_MESSAGE,
)
from nova_agent.core.exceptions import CalendarUnavailableError
from nova_agent.models.calendar import EventDraft, TimeWindow
from nova_agent.models.callback import CallbackAction, IncomingCallback
from nova_agent.models.context import RequestContext
from nova_agent.services.calendar.handlers import CalendarCallbackHandler
from nova_agent.services.calendar.state import PendingEventStore

KYIV = ZoneInfo("Europe/Kyiv")
START = datetime(2026, 7, 31, 15, 0, tzinfo=KYIV)
END = datetime(2026, 7, 31, 16, 0, tzinfo=KYIV)
USER_ID = 42
CHAT_ID = 77
OTHER_USER_ID = 999
UNKNOWN_TOKEN = "v9BQUbyBsKcuCUvKGan1uQ"


class _StubCalendarService:
    def __init__(self, error: Exception | None = None) -> None:
        self._error = error
        self.created_events: list[dict[str, Any]] = []

    async def check_availability(self, start_time: datetime, end_time: datetime) -> bool:
        _ = (start_time, end_time)
        return True

    async def find_next_available_slot(
        self,
        start_time: datetime,
        duration_minutes: int,
    ) -> datetime:
        _ = duration_minutes
        return start_time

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
        if self._error is not None:
            raise self._error
        return {"id": "evt-1", "htmlLink": "https://calendar.google.com/evt-1"}


def _build_context() -> RequestContext:
    return RequestContext(
        user_id=USER_ID,
        chat_id=CHAT_ID,
        current_datetime=datetime(2026, 7, 30, 15, 30, tzinfo=KYIV),
        timezone="Europe/Kyiv",
    )


def _build_draft() -> EventDraft:
    return EventDraft(
        summary="Meeting with John",
        window=TimeWindow(start=START, end=END),
        description="Quarterly planning",
    )


def _build_handler(
    service_error: Exception | None = None,
    alternative_start: datetime | None = None,
) -> tuple[CalendarCallbackHandler, _StubCalendarService, PendingEventStore, str]:
    calendar_service = _StubCalendarService(error=service_error)
    store = PendingEventStore()
    pending = store.reserve(
        draft=_build_draft(),
        user_id=USER_ID,
        chat_id=CHAT_ID,
        alternative_start=alternative_start,
    )
    handler = CalendarCallbackHandler(calendar_service=calendar_service, pending_events=store)
    return handler, calendar_service, store, pending.token


def _callback(
    action: CallbackAction,
    token: str,
    user_id: int = USER_ID,
    chat_id: int = CHAT_ID,
) -> IncomingCallback:
    return IncomingCallback(user_id=user_id, chat_id=chat_id, action=action, token=token)


@pytest.mark.asyncio
async def test_approval_creates_the_event_the_user_saw() -> None:
    handler, calendar_service, _, token = _build_handler()

    response = await handler.handle(
        callback=_callback(CallbackAction.CALENDAR_APPROVE, token),
        context=_build_context(),
    )

    assert response.text == CALENDAR_EVENT_CREATED_MESSAGE
    assert response.provider == CALENDAR_CALLBACK_HANDLER_NAME
    assert response.buttons == ()
    assert calendar_service.created_events == [
        {
            "summary": "Meeting with John",
            "start_time": START,
            "end_time": END,
            "description": "Quarterly planning",
        }
    ]


@pytest.mark.asyncio
async def test_approval_clears_the_temporary_state() -> None:
    handler, _, store, token = _build_handler()

    await handler.handle(
        callback=_callback(CallbackAction.CALENDAR_APPROVE, token),
        context=_build_context(),
    )

    assert store.pending_count == 0


@pytest.mark.asyncio
async def test_declining_cancels_without_touching_the_calendar() -> None:
    handler, calendar_service, store, token = _build_handler()

    response = await handler.handle(
        callback=_callback(CallbackAction.CALENDAR_DECLINE, token),
        context=_build_context(),
    )

    assert response.text == CALENDAR_EVENT_CANCELLED_MESSAGE
    assert calendar_service.created_events == []
    assert store.pending_count == 0


@pytest.mark.asyncio
async def test_a_second_approval_cannot_create_a_duplicate_event() -> None:
    handler, calendar_service, _, token = _build_handler()
    callback = _callback(CallbackAction.CALENDAR_APPROVE, token)

    first = await handler.handle(callback=callback, context=_build_context())
    second = await handler.handle(callback=callback, context=_build_context())

    assert first.text == CALENDAR_EVENT_CREATED_MESSAGE
    assert second.text == CALENDAR_CONFIRMATION_EXPIRED_MESSAGE
    assert len(calendar_service.created_events) == 1


@pytest.mark.asyncio
async def test_approving_after_declining_does_nothing() -> None:
    handler, calendar_service, _, token = _build_handler()

    await handler.handle(
        callback=_callback(CallbackAction.CALENDAR_DECLINE, token),
        context=_build_context(),
    )
    response = await handler.handle(
        callback=_callback(CallbackAction.CALENDAR_APPROVE, token),
        context=_build_context(),
    )

    assert response.text == CALENDAR_CONFIRMATION_EXPIRED_MESSAGE
    assert calendar_service.created_events == []


@pytest.mark.asyncio
async def test_a_bystander_cannot_approve_someone_elses_draft() -> None:
    handler, calendar_service, _, token = _build_handler()

    response = await handler.handle(
        callback=_callback(CallbackAction.CALENDAR_APPROVE, token, user_id=OTHER_USER_ID),
        context=_build_context(),
    )

    assert response.text == CALENDAR_CONFIRMATION_EXPIRED_MESSAGE
    assert calendar_service.created_events == []


@pytest.mark.asyncio
async def test_an_unknown_token_is_reported_as_unavailable() -> None:
    handler, calendar_service, _, _ = _build_handler()

    response = await handler.handle(
        callback=_callback(CallbackAction.CALENDAR_APPROVE, UNKNOWN_TOKEN),
        context=_build_context(),
    )

    assert response.text == CALENDAR_CONFIRMATION_EXPIRED_MESSAGE
    assert calendar_service.created_events == []


@pytest.mark.asyncio
async def test_a_failed_creation_is_reported_and_leaves_no_stale_draft() -> None:
    handler, _, store, token = _build_handler(service_error=CalendarUnavailableError("boom"))

    response = await handler.handle(
        callback=_callback(CallbackAction.CALENDAR_APPROVE, token),
        context=_build_context(),
    )

    assert response.text == CALENDAR_EVENT_CREATE_FAILED_MESSAGE
    assert store.pending_count == 0


@pytest.mark.asyncio
async def test_a_rejected_payload_is_reported_rather_than_raised() -> None:
    handler, _, _, token = _build_handler(service_error=ValueError("summary too long"))

    response = await handler.handle(
        callback=_callback(CallbackAction.CALENDAR_APPROVE, token),
        context=_build_context(),
    )

    assert response.text == CALENDAR_EVENT_CREATE_FAILED_MESSAGE


@pytest.mark.asyncio
async def test_approving_an_overlap_books_the_original_busy_slot() -> None:
    handler, calendar_service, _, token = _build_handler(
        alternative_start=START + timedelta(hours=1)
    )

    response = await handler.handle(
        callback=_callback(CallbackAction.CALENDAR_APPROVE_OVERLAP, token),
        context=_build_context(),
    )

    assert response.text == CALENDAR_EVENT_CREATED_MESSAGE
    assert calendar_service.created_events == [
        {
            "summary": "Meeting with John",
            "start_time": START,
            "end_time": END,
            "description": "Quarterly planning",
        }
    ]


@pytest.mark.asyncio
async def test_booking_the_next_slot_moves_the_draft_window() -> None:
    next_start = START + timedelta(hours=1)
    handler, calendar_service, _, token = _build_handler(alternative_start=next_start)

    response = await handler.handle(
        callback=_callback(CallbackAction.CALENDAR_BOOK_NEXT_SLOT, token),
        context=_build_context(),
    )

    assert response.text == CALENDAR_EVENT_CREATED_MESSAGE
    assert calendar_service.created_events == [
        {
            "summary": "Meeting with John",
            "start_time": next_start,
            "end_time": next_start + timedelta(hours=1),
            "description": "Quarterly planning",
        }
    ]


@pytest.mark.asyncio
async def test_booking_the_next_slot_without_an_alternative_fails_cleanly() -> None:
    handler, calendar_service, store, token = _build_handler(alternative_start=None)

    response = await handler.handle(
        callback=_callback(CallbackAction.CALENDAR_BOOK_NEXT_SLOT, token),
        context=_build_context(),
    )

    assert response.text == CALENDAR_EVENT_CREATE_FAILED_MESSAGE
    assert calendar_service.created_events == []
    assert store.pending_count == 0
