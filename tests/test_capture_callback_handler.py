from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from nova_agent.config.constants import (
    CAPTURE_CONFIRMATION_EXPIRED_MESSAGE,
    CAPTURE_EVENT_FAILED_MESSAGE,
    CAPTURE_EVENT_SAVED_MESSAGE,
    CAPTURE_NOTE_FAILED_MESSAGE,
    CAPTURE_NOTE_SCHEMA_FAILED_MESSAGE,
    CAPTURE_NOTE_SAVED_MESSAGE,
    CAPTURE_TASK_FAILED_MESSAGE,
    CAPTURE_TASK_SAVED_MESSAGE,
    DEFAULT_EVENT_DURATION_MINUTES,
)
from nova_agent.core.exceptions import CalendarUnavailableError, NotionSchemaMismatchError
from nova_agent.models.callback import CallbackAction, IncomingCallback
from nova_agent.models.capture import CaptureCategory, CaptureDraft, NotionCategory
from nova_agent.models.calendar import TimeWindow
from nova_agent.models.context import RequestContext
from nova_agent.services.capture.handlers import CaptureCallbackHandler
from nova_agent.services.capture.state import PendingCaptureStore

KYIV = ZoneInfo("Europe/Kyiv")
NOW = datetime(2026, 7, 31, 15, 0, tzinfo=KYIV)
USER_ID = 42
CHAT_ID = 77
OTHER_USER_ID = 99


class _StubNotesService:
    def __init__(self, succeed: bool = True, schema_error: bool = False) -> None:
        self.succeed = succeed
        self.schema_error = schema_error
        self.calls: list[dict[str, Any]] = []

    async def create_note(
        self,
        title: str,
        body: str = "",
        category: str = "default",
        *,
        amount: float | None = None,
        currency: str | None = None,
        place: str | None = None,
        expense_type: str | None = None,
        spend_date: datetime | None = None,
        note: str | None = None,
    ) -> bool:
        if self.schema_error:
            raise NotionSchemaMismatchError("missing columns")
        self.calls.append(
            {
                "title": title,
                "body": body,
                "category": category,
                "amount": amount,
                "currency": currency,
                "place": place,
                "expense_type": expense_type,
                "spend_date": spend_date,
                "note": note,
            }
        )
        return self.succeed

    async def find_notes(self, query: str, *, limit: int = 10) -> list:
        _ = (query, limit)
        return []

    async def delete_note(self, note_id: str) -> bool:
        _ = note_id
        return True


class _StubTasksService:
    def __init__(self, succeed: bool = True) -> None:
        self.succeed = succeed
        self.calls: list[dict[str, Any]] = []

    async def create_task(self, title: str, due_date: datetime | None = None) -> bool:
        self.calls.append({"title": title, "due_date": due_date})
        return self.succeed


class _StubCalendarService:
    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.created: list[dict[str, Any]] = []

    async def check_availability(self, start_time: datetime, end_time: datetime) -> bool:
        return True

    async def create_event(
        self,
        summary: str,
        start_time: datetime,
        end_time: datetime,
        description: str | None = None,
    ) -> dict[str, Any]:
        if self.error is not None:
            raise self.error
        event = {
            "id": "evt-1",
            "summary": summary,
            "start": start_time,
            "end": end_time,
            "description": description,
        }
        self.created.append(event)
        return event

    async def list_events(
        self, start_time: datetime, end_time: datetime
    ) -> list[dict[str, Any]]:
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
        _ = event_id

    async def find_next_available_slot(
        self, start_time: datetime, duration_minutes: int
    ) -> datetime:
        return start_time

    async def find_available_slots(
        self,
        after: datetime,
        duration_minutes: int,
        limit: int = 5,
        *,
        search_days: int = 7,
        skip_immediate: bool = True,
        working_hours_only: bool = False,
    ) -> list[TimeWindow]:
        _ = (after, duration_minutes, limit, search_days, skip_immediate, working_hours_only)
        return []


def _context(user_id: int = USER_ID, chat_id: int = CHAT_ID) -> RequestContext:
    return RequestContext(
        user_id=user_id,
        chat_id=chat_id,
        current_datetime=NOW,
        timezone="Europe/Kyiv",
    )


def _build(
    summary: str = "Ann's Birthday",
    *,
    notes: _StubNotesService | None = None,
    tasks: _StubTasksService | None = None,
    calendar: _StubCalendarService | None = None,
) -> tuple[
    CaptureCallbackHandler,
    PendingCaptureStore,
    str,
    _StubNotesService,
    _StubTasksService,
    _StubCalendarService,
]:
    store = PendingCaptureStore()
    pending = store.reserve(
        draft=CaptureDraft(
            summary=summary,
            extracted_date=datetime(2027, 1, 31, tzinfo=KYIV),
            confirmation_text=f"Save this: '{summary}'?",
        ),
        user_id=USER_ID,
        chat_id=CHAT_ID,
    )
    notes_service = notes or _StubNotesService()
    tasks_service = tasks or _StubTasksService()
    calendar_service = calendar or _StubCalendarService()
    handler = CaptureCallbackHandler(
        pending_captures=store,
        notes_service=notes_service,
        tasks_service=tasks_service,
        calendar_service=calendar_service,
    )
    return handler, store, pending.token, notes_service, tasks_service, calendar_service


def _callback(
    action: CallbackAction,
    token: str,
    user_id: int = USER_ID,
    chat_id: int = CHAT_ID,
) -> IncomingCallback:
    return IncomingCallback(user_id=user_id, chat_id=chat_id, action=action, token=token)


@pytest.mark.asyncio
async def test_save_note_writes_to_notion() -> None:
    handler, store, token, notes, _, _ = _build()

    response = await handler.handle(
        callback=_callback(CallbackAction.CAPTURE_SAVE_NOTE, token),
        context=_context(),
    )

    assert response.text == CAPTURE_NOTE_SAVED_MESSAGE.format(
        summary="Ann's Birthday",
        category_label="Default",
    )
    assert notes.calls == [
        {
            "title": "Ann's Birthday",
            "body": "",
            "category": "default",
            "amount": None,
            "currency": None,
            "place": None,
            "expense_type": None,
            "spend_date": None,
            "note": None,
        }
    ]
    assert store.pending_count == 0


@pytest.mark.asyncio
async def test_save_note_reports_failure_without_restoring_token() -> None:
    handler, store, token, notes, _, _ = _build(notes=_StubNotesService(succeed=False))

    response = await handler.handle(
        callback=_callback(CallbackAction.CAPTURE_SAVE_NOTE, token),
        context=_context(),
    )

    assert response.text == CAPTURE_NOTE_FAILED_MESSAGE
    assert notes.calls
    assert store.pending_count == 0


@pytest.mark.asyncio
async def test_save_task_writes_to_google_tasks_with_due_date() -> None:
    handler, store, token, _, tasks, _ = _build()

    response = await handler.handle(
        callback=_callback(CallbackAction.CAPTURE_SAVE_TASK, token),
        context=_context(),
    )

    assert response.text == CAPTURE_TASK_SAVED_MESSAGE.format(summary="Ann's Birthday")
    assert tasks.calls == [
        {"title": "Ann's Birthday", "due_date": datetime(2027, 1, 31, tzinfo=KYIV)}
    ]
    assert store.pending_count == 0


@pytest.mark.asyncio
async def test_save_task_reports_failure() -> None:
    handler, _, token, _, _, _ = _build(tasks=_StubTasksService(succeed=False))

    response = await handler.handle(
        callback=_callback(CallbackAction.CAPTURE_SAVE_TASK, token),
        context=_context(),
    )

    assert response.text == CAPTURE_TASK_FAILED_MESSAGE


@pytest.mark.asyncio
async def test_save_event_writes_to_google_calendar() -> None:
    handler, store, token, _, _, calendar = _build()

    response = await handler.handle(
        callback=_callback(CallbackAction.CAPTURE_SAVE_EVENT, token),
        context=_context(),
    )

    assert response.text == CAPTURE_EVENT_SAVED_MESSAGE.format(summary="Ann's Birthday")
    assert len(calendar.created) == 1
    created = calendar.created[0]
    assert created["summary"] == "Ann's Birthday"
    assert created["start"] == datetime(2027, 1, 31, 9, 0, tzinfo=KYIV)
    assert created["end"] == created["start"] + timedelta(minutes=DEFAULT_EVENT_DURATION_MINUTES)
    assert store.pending_count == 0


@pytest.mark.asyncio
async def test_save_event_without_extracted_date_uses_session_now() -> None:
    store = PendingCaptureStore()
    pending = store.reserve(
        draft=CaptureDraft(
            summary="Quick catch-up",
            confirmation_text="Save this: 'Quick catch-up'?",
        ),
        user_id=USER_ID,
        chat_id=CHAT_ID,
    )
    calendar = _StubCalendarService()
    handler = CaptureCallbackHandler(
        pending_captures=store,
        notes_service=_StubNotesService(),
        tasks_service=_StubTasksService(),
        calendar_service=calendar,
    )

    response = await handler.handle(
        callback=_callback(CallbackAction.CAPTURE_SAVE_EVENT, pending.token),
        context=_context(),
    )

    assert response.text == CAPTURE_EVENT_SAVED_MESSAGE.format(summary="Quick catch-up")
    assert calendar.created[0]["start"] == NOW


@pytest.mark.asyncio
async def test_save_event_reports_calendar_failure() -> None:
    handler, _, token, _, _, _ = _build(
        calendar=_StubCalendarService(error=CalendarUnavailableError("down"))
    )

    response = await handler.handle(
        callback=_callback(CallbackAction.CAPTURE_SAVE_EVENT, token),
        context=_context(),
    )

    assert response.text == CAPTURE_EVENT_FAILED_MESSAGE


@pytest.mark.asyncio
async def test_save_note_double_tap_is_expired() -> None:
    handler, _, token, _, _, _ = _build()
    callback = _callback(CallbackAction.CAPTURE_SAVE_NOTE, token)

    await handler.handle(callback=callback, context=_context())
    second = await handler.handle(callback=callback, context=_context())

    assert second.text == CAPTURE_CONFIRMATION_EXPIRED_MESSAGE


@pytest.mark.asyncio
async def test_bystander_cannot_save_note() -> None:
    handler, _, token, notes, _, _ = _build()

    response = await handler.handle(
        callback=_callback(CallbackAction.CAPTURE_SAVE_NOTE, token, user_id=OTHER_USER_ID),
        context=_context(user_id=OTHER_USER_ID),
    )

    assert response.text == CAPTURE_CONFIRMATION_EXPIRED_MESSAGE
    assert notes.calls == []


@pytest.mark.asyncio
async def test_save_spend_passes_structured_fields_to_notion() -> None:
    store = PendingCaptureStore()
    pending = store.reserve(
        draft=CaptureDraft(
            summary="Spent 23 EUR at Studenac market",
            extracted_date=NOW,
            suggested_category=CaptureCategory.NOTE,
            notion_category=NotionCategory.SPENDS,
            confirmation_text="Save this expense?",
            amount=23.0,
            currency="EUR",
            place="Studenac",
            expense_type="Grocery",
            note="market",
        ),
        user_id=USER_ID,
        chat_id=CHAT_ID,
    )
    notes = _StubNotesService()
    handler = CaptureCallbackHandler(
        pending_captures=store,
        notes_service=notes,
        tasks_service=_StubTasksService(),
        calendar_service=_StubCalendarService(),
    )

    response = await handler.handle(
        callback=_callback(CallbackAction.CAPTURE_SAVE_NOTE, pending.token),
        context=_context(),
    )

    assert response.text == CAPTURE_NOTE_SAVED_MESSAGE.format(
        summary="Studenac",
        category_label="Spends",
    )
    assert notes.calls == [
        {
            "title": "Spent 23 EUR at Studenac market",
            "body": "",
            "category": "spends",
            "amount": 23.0,
            "currency": "EUR",
            "place": "Studenac",
            "expense_type": "Grocery",
            "spend_date": NOW,
            "note": "market",
        }
    ]


@pytest.mark.asyncio
async def test_save_spend_reports_schema_mismatch_without_crashing() -> None:
    store = PendingCaptureStore()
    pending = store.reserve(
        draft=CaptureDraft(
            summary="Spent 23 EUR at Studenac",
            suggested_category=CaptureCategory.NOTE,
            notion_category=NotionCategory.SPENDS,
            confirmation_text="Save this expense?",
            amount=23.0,
            currency="EUR",
            place="Studenac",
        ),
        user_id=USER_ID,
        chat_id=CHAT_ID,
    )
    handler = CaptureCallbackHandler(
        pending_captures=store,
        notes_service=_StubNotesService(schema_error=True),
        tasks_service=_StubTasksService(),
        calendar_service=_StubCalendarService(),
    )

    response = await handler.handle(
        callback=_callback(CallbackAction.CAPTURE_SAVE_NOTE, pending.token),
        context=_context(),
    )

    assert response.text == CAPTURE_NOTE_SCHEMA_FAILED_MESSAGE
