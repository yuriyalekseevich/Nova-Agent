from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from nova_agent.config.constants import CAPTURE_EVENT_SAVED_MESSAGE, DEFAULT_EVENT_DURATION_MINUTES
from nova_agent.models.callback import CallbackAction
from nova_agent.models.capture import CaptureCategory, CaptureDraft, NotionCategory
from nova_agent.models.calendar import TimeWindow
from nova_agent.models.context import RequestContext
from nova_agent.models.message import IncomingMessage
from nova_agent.services.capture.handlers import (
    CaptureCallbackHandler,
    CaptureFollowupHandler,
    infer_capture_followup_action,
)
from nova_agent.services.capture.state import PendingCaptureStore

KYIV = ZoneInfo("Europe/Kyiv")
NOW = datetime(2026, 7, 31, 15, 0, tzinfo=KYIV)
USER_ID = 42
CHAT_ID = 77


class _StubNotesService:
    async def create_note(self, *args, **kwargs) -> bool:
        return True

    async def find_notes(self, query: str, *, limit: int = 10) -> list:
        _ = (query, limit)
        return []

    async def delete_note(self, note_id: str) -> bool:
        _ = note_id
        return True


class _StubTasksService:
    async def create_task(self, title: str, due_date: datetime | None = None) -> bool:
        _ = (title, due_date)
        return True


class _StubCalendarService:
    def __init__(self) -> None:
        self.created: list[dict] = []

    async def create_event(
        self,
        summary: str,
        start_time: datetime,
        end_time: datetime,
        description: str | None = None,
    ) -> dict:
        event = {
            "id": "evt-1",
            "summary": summary,
            "start": start_time,
            "end": end_time,
            "description": description,
        }
        self.created.append(event)
        return event

    async def check_availability(self, start_time: datetime, end_time: datetime) -> bool:
        return True

    async def list_events(self, start_time: datetime, end_time: datetime) -> list:
        return []

    async def find_events(
        self,
        start_time: datetime,
        end_time: datetime,
        query: str | None = None,
    ) -> list:
        return []

    async def delete_event(self, event_id: str) -> None:
        _ = event_id

    async def find_next_available_slot(self, start_time: datetime, duration_minutes: int) -> datetime:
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


def _context() -> RequestContext:
    return RequestContext(
        user_id=USER_ID,
        chat_id=CHAT_ID,
        current_datetime=NOW,
        timezone="Europe/Kyiv",
    )


def test_infer_followup_yes_on_meeting_draft_routes_to_event() -> None:
    draft = CaptureDraft(
        summary="Meeting with Atlet company on Monday",
        suggested_category=CaptureCategory.AMBIGUOUS,
        confirmation_text="Save this?",
    )

    assert infer_capture_followup_action("yes", draft) is CallbackAction.CAPTURE_SAVE_EVENT


def test_infer_followup_calendar_phrase_routes_to_event() -> None:
    draft = CaptureDraft(
        summary="Meeting with Atlet company on Monday",
        suggested_category=CaptureCategory.AMBIGUOUS,
        confirmation_text="Meeting with Atlet company on Monday",
    )

    assert (
        infer_capture_followup_action("Сохранить напоминание в календаре", draft)
        is CallbackAction.CAPTURE_SAVE_EVENT
    )
    assert (
        infer_capture_followup_action("Событие в календарь", draft)
        is CallbackAction.CAPTURE_SAVE_EVENT
    )


@pytest.mark.asyncio
async def test_followup_reprompt_keeps_original_draft_when_reply_unrecognized() -> None:
    store = PendingCaptureStore()
    monday = datetime(2026, 8, 3, 12, 0, tzinfo=KYIV)
    store.reserve(
        draft=CaptureDraft(
            summary="Meeting with Atlet company on Monday",
            extracted_date=monday,
            suggested_category=CaptureCategory.AMBIGUOUS,
            confirmation_text="Meeting with Atlet company on Monday",
        ),
        user_id=USER_ID,
        chat_id=CHAT_ID,
    )
    followup = CaptureFollowupHandler(
        pending_captures=store,
        callback_handler=CaptureCallbackHandler(
            pending_captures=store,
            notes_service=_StubNotesService(),
            tasks_service=_StubTasksService(),
            calendar_service=_StubCalendarService(),
        ),
    )

    response = await followup.try_handle(
        message=IncomingMessage(user_id=USER_ID, chat_id=CHAT_ID, text="hmm not sure"),
        context=_context(),
    )

    assert response is not None
    assert "Meeting with Atlet company on Monday" in response.text
    assert "03 Aug 2026" in response.text
    assert len(response.buttons) == 3
    assert store.pending_count == 1


@pytest.mark.asyncio
async def test_followup_calendar_phrase_saves_original_title_and_date() -> None:
    store = PendingCaptureStore()
    monday = datetime(2026, 8, 3, 12, 0, tzinfo=KYIV)
    store.reserve(
        draft=CaptureDraft(
            summary="Meeting with Atlet company on Monday",
            extracted_date=monday,
            suggested_category=CaptureCategory.AMBIGUOUS,
            confirmation_text="Meeting with Atlet company on Monday",
        ),
        user_id=USER_ID,
        chat_id=CHAT_ID,
    )
    calendar = _StubCalendarService()
    callback_handler = CaptureCallbackHandler(
        pending_captures=store,
        notes_service=_StubNotesService(),
        tasks_service=_StubTasksService(),
        calendar_service=calendar,
    )
    followup = CaptureFollowupHandler(
        pending_captures=store,
        callback_handler=callback_handler,
    )

    response = await followup.try_handle(
        message=IncomingMessage(user_id=USER_ID, chat_id=CHAT_ID, text="Событие в календарь"),
        context=_context(),
    )

    assert response is not None
    assert calendar.created[0]["summary"] == "Meeting with Atlet company on Monday"
    assert calendar.created[0]["start"] == datetime(2026, 8, 3, 9, 0, tzinfo=KYIV)


@pytest.mark.asyncio
async def test_followup_handler_saves_original_meeting_not_transcript() -> None:
    store = PendingCaptureStore()
    monday = datetime(2026, 8, 3, 12, 0, tzinfo=KYIV)
    store.reserve(
        draft=CaptureDraft(
            summary="Meeting with Atlet company on Monday",
            extracted_date=monday,
            suggested_category=CaptureCategory.AMBIGUOUS,
            confirmation_text="Meeting with Atlet on Monday. Save it?",
        ),
        user_id=USER_ID,
        chat_id=CHAT_ID,
    )
    calendar = _StubCalendarService()
    callback_handler = CaptureCallbackHandler(
        pending_captures=store,
        notes_service=_StubNotesService(),
        tasks_service=_StubTasksService(),
        calendar_service=calendar,
    )
    followup = CaptureFollowupHandler(
        pending_captures=store,
        callback_handler=callback_handler,
    )

    response = await followup.try_handle(
        message=IncomingMessage(user_id=USER_ID, chat_id=CHAT_ID, text="yes"),
        context=_context(),
    )

    assert response is not None
    assert response.text == CAPTURE_EVENT_SAVED_MESSAGE.format(
        summary="Meeting with Atlet company on Monday",
    )
    assert calendar.created[0]["summary"] == "Meeting with Atlet company on Monday"
    assert calendar.created[0]["start"] == datetime(2026, 8, 3, 9, 0, tzinfo=KYIV)
    assert calendar.created[0]["end"] == datetime(2026, 8, 3, 9, 0, tzinfo=KYIV) + timedelta(
        minutes=DEFAULT_EVENT_DURATION_MINUTES
    )


def test_infer_followup_yes_on_spends_routes_to_note() -> None:
    draft = CaptureDraft(
        summary="Spent 23 EUR at Studenac",
        suggested_category=CaptureCategory.NOTE,
        notion_category=NotionCategory.SPENDS,
        confirmation_text="Add to Spends?",
    )

    assert infer_capture_followup_action("yes", draft) is CallbackAction.CAPTURE_SAVE_NOTE
