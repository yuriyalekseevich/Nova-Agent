from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from nova_agent.config.constants import (
    CAPTURE_EVENT_BUTTON_LABEL,
    CAPTURE_NOTE_BUTTON_LABEL,
    CAPTURE_REQUEST_UNCLEAR_MESSAGE,
    CAPTURE_TASK_BUTTON_LABEL,
    CAPTURE_TRIAGE_PROMPT,
)
from nova_agent.core.exceptions import CaptureParsingError
from nova_agent.models.callback import CallbackAction, parse_callback_data
from nova_agent.models.capture import CaptureDraft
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
async def test_handle_stores_draft_and_offers_triage_buttons() -> None:
    handler, store = _build_handler()

    response = await handler.handle(
        message=IncomingMessage(user_id=USER_ID, chat_id=CHAT_ID, text="remember Ann's birthday"),
        context=_context(),
    )

    assert "Ann's Birthday" in response.text
    assert "Date found:" in response.text
    assert CAPTURE_TRIAGE_PROMPT in response.text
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
async def test_handle_omits_date_line_when_none_extracted() -> None:
    handler, _ = _build_handler(draft=CaptureDraft(summary="Buy oat milk"))

    response = await handler.handle(
        message=IncomingMessage(user_id=USER_ID, chat_id=CHAT_ID, text="note that I prefer oat milk"),
        context=_context(),
    )

    assert response.text.startswith("Buy oat milk")
    assert "Date found:" not in response.text
    assert CAPTURE_TRIAGE_PROMPT in response.text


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
