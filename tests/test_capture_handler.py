from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from nova_agent.config.constants import (
    CAPTURE_EVENT_BUTTON_LABEL,
    CAPTURE_NOTE_BUTTON_LABEL,
    CAPTURE_SPEND_BUTTON_LABEL,
    CAPTURE_REQUEST_UNCLEAR_MESSAGE,
    CAPTURE_TASK_BUTTON_LABEL,
)
from nova_agent.core.exceptions import CaptureParsingError
from nova_agent.models.callback import CallbackAction, parse_callback_data
from nova_agent.models.capture import CaptureCategory, CaptureDraft, NotionCategory
from nova_agent.models.context import RequestContext
from nova_agent.models.message import IncomingMessage
from nova_agent.services.capture.handlers import CaptureHandler
from nova_agent.services.capture.state import PendingCaptureStore

KYIV = ZoneInfo("Europe/Kyiv")
NOW = datetime(2026, 7, 31, 15, 0, tzinfo=KYIV)
USER_ID = 42
CHAT_ID = 77


class _StubParser:
    def __init__(self, draft: CaptureDraft | None = None, error: Exception | None = None) -> None:
        self._draft = draft or CaptureDraft(
            summary="Ann's Birthday",
            extracted_date=datetime(2027, 1, 31, tzinfo=KYIV),
            suggested_category=CaptureCategory.AMBIGUOUS,
            confirmation_text=(
                "I understood you want to save this: 'Ann's Birthday'. "
                "How would you like me to store it (Note, Reminder, or Event)?"
            ),
        )
        self._error = error

    async def parse(self, message: IncomingMessage, context: RequestContext) -> CaptureDraft:
        if self._error is not None:
            raise self._error
        return self._draft


def _context() -> RequestContext:
    return RequestContext(
        user_id=USER_ID,
        chat_id=CHAT_ID,
        current_datetime=NOW,
        timezone="Europe/Kyiv",
    )


def _build_handler(
    draft: CaptureDraft | None = None,
    error: Exception | None = None,
) -> tuple[CaptureHandler, PendingCaptureStore]:
    store = PendingCaptureStore()
    handler = CaptureHandler(parser=_StubParser(draft=draft, error=error), pending_captures=store)
    return handler, store


@pytest.mark.asyncio
async def test_handle_shows_preview_and_triage_buttons() -> None:
    handler, store = _build_handler()

    response = await handler.handle(
        message=IncomingMessage(user_id=USER_ID, chat_id=CHAT_ID, text="remember Ann's birthday"),
        context=_context(),
    )

    assert "Ann's Birthday" in response.text
    assert "31 Jan 2027" in response.text
    assert "How would you like" not in response.text
    assert "Should I" not in response.text
    assert [button.label for button in response.buttons] == [
        CAPTURE_NOTE_BUTTON_LABEL,
        CAPTURE_TASK_BUTTON_LABEL,
        CAPTURE_EVENT_BUTTON_LABEL,
    ]
    assert store.pending_count == 1

    note = parse_callback_data(USER_ID, CHAT_ID, response.buttons[0].callback_data)
    task = parse_callback_data(USER_ID, CHAT_ID, response.buttons[1].callback_data)
    event = parse_callback_data(USER_ID, CHAT_ID, response.buttons[2].callback_data)
    assert note.action is CallbackAction.CAPTURE_SAVE_NOTE
    assert task.action is CallbackAction.CAPTURE_SAVE_TASK
    assert event.action is CallbackAction.CAPTURE_SAVE_EVENT
    assert note.token == task.token == event.token


@pytest.mark.asyncio
async def test_handle_orders_task_button_first_for_task_category() -> None:
    handler, _ = _build_handler(
        draft=CaptureDraft(
            summary="Wish brother good luck",
            suggested_category=CaptureCategory.TASK,
            confirmation_text=(
                "I understood you correctly! You want me to create a reminder: "
                "'Wish brother good luck'. Should I set it up?"
            ),
        )
    )

    response = await handler.handle(
        message=IncomingMessage(
            user_id=USER_ID,
            chat_id=CHAT_ID,
            text="remind me tomorrow to wish brother good luck",
        ),
        context=_context(),
    )

    assert response.buttons[0].label == CAPTURE_TASK_BUTTON_LABEL
    assert response.text == "Wish brother good luck"


@pytest.mark.asyncio
async def test_handle_returns_clarification_when_parse_fails() -> None:
    handler, store = _build_handler(error=CaptureParsingError("What should I remember?"))

    response = await handler.handle(
        message=IncomingMessage(user_id=USER_ID, chat_id=CHAT_ID, text="remember"),
        context=_context(),
    )

    assert response.text == "What should I remember?"
    assert response.buttons == ()
    assert store.pending_count == 0


@pytest.mark.asyncio
async def test_handle_falls_back_to_default_unclear_message() -> None:
    handler, _ = _build_handler(error=CaptureParsingError(""))

    response = await handler.handle(
        message=IncomingMessage(user_id=USER_ID, chat_id=CHAT_ID, text="remember"),
        context=_context(),
    )

    assert response.text == CAPTURE_REQUEST_UNCLEAR_MESSAGE


@pytest.mark.asyncio
async def test_handle_shows_spend_button_instead_of_triage_for_spends() -> None:
    handler, store = _build_handler(
        draft=CaptureDraft(
            summary="Spent 40 EUR at petrol station",
            suggested_category=CaptureCategory.NOTE,
            notion_category=NotionCategory.SPENDS,
            amount=40.0,
            currency="EUR",
            place="petrol station",
            expense_type="Petrol",
            confirmation_text=(
                "I understood you spent 40 EUR at the petrol station yesterday. "
                "Do you want to add it to Spends?"
            ),
        )
    )

    response = await handler.handle(
        message=IncomingMessage(
            user_id=USER_ID,
            chat_id=CHAT_ID,
            text="yesterday I spent 40 euro at the petrol station",
        ),
        context=_context(),
    )

    assert len(response.buttons) == 1
    assert response.buttons[0].label == CAPTURE_SPEND_BUTTON_LABEL
    assert response.text == "40 EUR @ petrol station"
    callback = parse_callback_data(USER_ID, CHAT_ID, response.buttons[0].callback_data)
    assert callback.action is CallbackAction.CAPTURE_SAVE_NOTE
    assert store.pending_count == 1
