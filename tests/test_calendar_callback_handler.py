from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from nova_agent.config.constants import (
    CALENDAR_ALTERNATIVES_PROMPT,
    CALENDAR_BOOK_ANYWAY_BUTTON_LABEL,
    CALENDAR_CALLBACK_HANDLER_NAME,
    CALENDAR_CONFIRMATION_EXPIRED_MESSAGE,
    CALENDAR_CONFLICT_DECLINE_BUTTON_LABEL,
    CALENDAR_EVENT_CANCELLED_MESSAGE,
    CALENDAR_EVENT_CREATE_FAILED_MESSAGE,
    CALENDAR_EVENT_CREATED_AT_MESSAGE,
    CALENDAR_EVENT_CREATED_MESSAGE,
    CALENDAR_NO_ALTERNATIVES_MESSAGE,
    CALENDAR_SELECT_ALT_BUTTON_LABEL,
)
from nova_agent.core.exceptions import CalendarUnavailableError
from nova_agent.models.calendar import EventDraft, TimeWindow
from nova_agent.models.callback import CallbackAction, IncomingCallback, parse_callback_data
from nova_agent.models.context import RequestContext
from nova_agent.services.calendar.deletion_state import PendingDeletionStore
from nova_agent.services.calendar.handlers import CalendarCallbackHandler
from nova_agent.services.calendar.state import PendingEventStore
from nova_agent.models.calendar import CalendarEventMatch

KYIV = ZoneInfo("Europe/Kyiv")
START = datetime(2026, 7, 31, 15, 0, tzinfo=KYIV)
END = datetime(2026, 7, 31, 16, 0, tzinfo=KYIV)
ALT_START = datetime(2026, 7, 31, 16, 0, tzinfo=KYIV)
ALT_END = datetime(2026, 7, 31, 17, 0, tzinfo=KYIV)
USER_ID = 42
CHAT_ID = 77
OTHER_USER_ID = 999
UNKNOWN_TOKEN = "v9BQUbyBsKcuCUvKGan1uQ"


class _StubCalendarService:
    def __init__(
        self,
        error: Exception | None = None,
        slots: list[TimeWindow] | None = None,
        slots_error: Exception | None = None,
    ) -> None:
        self._error = error
        self._slots = slots
        self._slots_error = slots_error
        self.created_events: list[dict[str, Any]] = []
        self.deleted_event_ids: list[str] = []
        self.available_slots_calls: list[tuple[datetime, int]] = []

    async def check_availability(self, start_time: datetime, end_time: datetime) -> bool:
        _ = (start_time, end_time)
        return True

    async def list_events(
        self,
        start_time: datetime,
        end_time: datetime,
    ) -> list[dict[str, Any]]:
        _ = (start_time, end_time)
        return []

    async def find_events(
        self,
        start_time: datetime,
        end_time: datetime,
        query: str | None = None,
    ) -> list[dict[str, Any]]:
        _ = (start_time, end_time, query)
        return []

    async def delete_event(self, event_id: str) -> None:
        self.deleted_event_ids.append(event_id)
        if self._error is not None:
            raise self._error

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
        _ = working_hours_only
        self.available_slots_calls.append((after, duration_minutes))
        if self._slots_error is not None:
            raise self._slots_error
        if self._slots is not None:
            return self._slots[:limit]
        return [
            TimeWindow(
                start=ALT_START + timedelta(hours=index),
                end=ALT_END + timedelta(hours=index),
            )
            for index in range(min(limit, 2))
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
    alternative_slots: list[TimeWindow] | None = None,
    slots: list[TimeWindow] | None = None,
    slots_error: Exception | None = None,
) -> tuple[CalendarCallbackHandler, _StubCalendarService, PendingEventStore, str]:
    calendar_service = _StubCalendarService(
        error=service_error,
        slots=slots,
        slots_error=slots_error,
    )
    store = PendingEventStore()
    pending = store.reserve(
        draft=_build_draft(),
        user_id=USER_ID,
        chat_id=CHAT_ID,
        alternative_slots=alternative_slots,
    )
    handler = CalendarCallbackHandler(
        calendar_service=calendar_service,
        pending_events=store,
        pending_deletions=PendingDeletionStore(),
    )
    return handler, calendar_service, store, pending.token


def _callback(
    action: CallbackAction,
    token: str,
    user_id: int = USER_ID,
    chat_id: int = CHAT_ID,
    option: int | None = None,
) -> IncomingCallback:
    return IncomingCallback(
        user_id=user_id,
        chat_id=chat_id,
        action=action,
        token=token,
        option=option,
    )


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
    handler, calendar_service, _, token = _build_handler()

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
async def test_find_alternatives_keeps_the_draft_and_offers_slot_buttons() -> None:
    slots = [
        TimeWindow(start=ALT_START, end=ALT_END),
        TimeWindow(
            start=ALT_START + timedelta(hours=1),
            end=ALT_END + timedelta(hours=1),
        ),
    ]
    handler, calendar_service, store, token = _build_handler(slots=slots)

    response = await handler.handle(
        callback=_callback(CallbackAction.CALENDAR_FIND_ALTERNATIVES, token),
        context=_build_context(),
    )

    assert response.text == CALENDAR_ALTERNATIVES_PROMPT
    assert store.pending_count == 1
    assert calendar_service.available_slots_calls == [(START, 60)]
    assert [button.label for button in response.buttons] == [
        CALENDAR_SELECT_ALT_BUTTON_LABEL.format(time="Fri 31 Jul 2026, 16:00"),
        CALENDAR_SELECT_ALT_BUTTON_LABEL.format(time="Fri 31 Jul 2026, 17:00"),
        CALENDAR_CONFLICT_DECLINE_BUTTON_LABEL,
    ]
    first = parse_callback_data(
        user_id=USER_ID, chat_id=CHAT_ID, data=response.buttons[0].callback_data
    )
    assert first.action is CallbackAction.CALENDAR_SELECT_ALT
    assert first.token == token
    assert first.option == 0
    peeked = store.peek(token=token, user_id=USER_ID, chat_id=CHAT_ID)
    assert peeked is not None
    assert peeked.alternative_slots == slots


@pytest.mark.asyncio
async def test_find_alternatives_with_no_slots_keeps_overlap_and_decline() -> None:
    handler, _, store, token = _build_handler(slots=[])

    response = await handler.handle(
        callback=_callback(CallbackAction.CALENDAR_FIND_ALTERNATIVES, token),
        context=_build_context(),
    )

    assert response.text == CALENDAR_NO_ALTERNATIVES_MESSAGE
    assert [button.label for button in response.buttons] == [
        CALENDAR_BOOK_ANYWAY_BUTTON_LABEL,
        CALENDAR_CONFLICT_DECLINE_BUTTON_LABEL,
    ]
    assert store.pending_count == 1


@pytest.mark.asyncio
async def test_selecting_an_alternative_books_that_window() -> None:
    slots = [TimeWindow(start=ALT_START, end=ALT_END)]
    handler, calendar_service, store, token = _build_handler(alternative_slots=slots)

    response = await handler.handle(
        callback=_callback(CallbackAction.CALENDAR_SELECT_ALT, token, option=0),
        context=_build_context(),
    )

    assert "Event successfully added for" in response.text
    assert "Fri 31 Jul 2026, 16:00-17:00" in response.text
    assert calendar_service.created_events == [
        {
            "summary": "Meeting with John",
            "start_time": ALT_START,
            "end_time": ALT_END,
            "description": "Quarterly planning",
        }
    ]
    assert store.pending_count == 0


@pytest.mark.asyncio
async def test_selecting_a_missing_alternative_fails_cleanly() -> None:
    handler, calendar_service, store, token = _build_handler(alternative_slots=[])

    response = await handler.handle(
        callback=_callback(CallbackAction.CALENDAR_SELECT_ALT, token, option=0),
        context=_build_context(),
    )

    assert response.text == CALENDAR_EVENT_CREATE_FAILED_MESSAGE
    assert calendar_service.created_events == []
    assert store.pending_count == 0


@pytest.mark.asyncio
async def test_confirming_delete_removes_the_event() -> None:
    from nova_agent.config.constants import CALENDAR_EVENT_DELETED_MESSAGE

    calendar_service = _StubCalendarService()
    deletions = PendingDeletionStore()
    pending = deletions.reserve(
        query="Danylo's Birthday",
        matches=[
            CalendarEventMatch(
                event_id="evt-danylo",
                summary="Danylo's Birthday",
                start=START,
                end=END,
            )
        ],
        user_id=USER_ID,
        chat_id=CHAT_ID,
        selected_index=0,
    )
    handler = CalendarCallbackHandler(
        calendar_service=calendar_service,
        pending_events=PendingEventStore(),
        pending_deletions=deletions,
    )

    response = await handler.handle(
        callback=_callback(CallbackAction.CALENDAR_DELETE_CONFIRM, pending.token),
        context=_build_context(),
    )

    assert response.text == CALENDAR_EVENT_DELETED_MESSAGE.format(summary="Danylo's Birthday")
    assert calendar_service.deleted_event_ids == ["evt-danylo"]
    assert deletions.pending_count == 0


@pytest.mark.asyncio
async def test_keeping_an_event_does_not_delete_it() -> None:
    from nova_agent.config.constants import CALENDAR_DELETE_DECLINED_MESSAGE

    calendar_service = _StubCalendarService()
    deletions = PendingDeletionStore()
    pending = deletions.reserve(
        query="Danylo's Birthday",
        matches=[
            CalendarEventMatch(
                event_id="evt-danylo",
                summary="Danylo's Birthday",
                start=START,
                end=END,
            )
        ],
        user_id=USER_ID,
        chat_id=CHAT_ID,
        selected_index=0,
    )
    handler = CalendarCallbackHandler(
        calendar_service=calendar_service,
        pending_events=PendingEventStore(),
        pending_deletions=deletions,
    )

    response = await handler.handle(
        callback=_callback(CallbackAction.CALENDAR_DELETE_DECLINE, pending.token),
        context=_build_context(),
    )

    assert response.text == CALENDAR_DELETE_DECLINED_MESSAGE
    assert calendar_service.deleted_event_ids == []
