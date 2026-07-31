from types import SimpleNamespace
from typing import Any, cast

import pytest
from telegram import Update
from telegram.error import BadRequest
from telegram.ext import ContextTypes

from nova_agent.core.exceptions import InvalidCallbackDataError
from nova_agent.models.response import AgentResponse, ResponseButton
from nova_agent.telegram.handlers import CALLBACK_FAILED_MESSAGE, on_callback_query
from nova_agent.telegram.service import TelegramService

USER_ID = 42
CHAT_ID = 77
APPROVE_DATA = "calendar_approve_v9BQUbyBsKcuCUvKGan1uQ"


class _FakeQuery:
    """Callback query double recording the acknowledgements and edits we make."""

    def __init__(self, data: str | None = APPROVE_DATA, has_message: bool = True) -> None:
        self.data = data
        self.message = SimpleNamespace(message_id=1) if has_message else None
        self.answers: list[dict[str, Any]] = []
        self.edits: list[dict[str, Any]] = []
        self.edit_errors: list[Exception] = []

    async def answer(self, text: str | None = None, show_alert: bool = False) -> None:
        self.answers.append({"text": text, "show_alert": show_alert})

    async def edit_message_text(self, text: str, reply_markup: Any = None) -> None:
        if self.edit_errors:
            raise self.edit_errors.pop(0)
        self.edits.append({"text": text, "reply_markup": reply_markup})


class _FakeBot:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    async def send_message(self, chat_id: int, text: str, reply_markup: Any = None) -> None:
        self.sent.append({"chat_id": chat_id, "text": text, "reply_markup": reply_markup})


class _FakeTelegramService:
    def __init__(self, response: AgentResponse | None = None, error: Exception | None = None) -> None:
        self._response = response or AgentResponse(text="✅ done", provider="calendar-callback-handler")
        self._error = error
        self.calls: list[dict[str, Any]] = []

    async def process_callback(self, user_id: int, chat_id: int, callback_data: str) -> AgentResponse:
        self.calls.append({"user_id": user_id, "chat_id": chat_id, "callback_data": callback_data})
        if self._error is not None:
            raise self._error
        return self._response


def _build_update(query: _FakeQuery, with_chat: bool = True) -> Any:
    return SimpleNamespace(
        callback_query=query,
        effective_user=SimpleNamespace(id=USER_ID),
        effective_chat=SimpleNamespace(id=CHAT_ID) if with_chat else None,
        update_id=1001,
    )


async def _run(query: _FakeQuery, service: _FakeTelegramService, with_chat: bool = True) -> _FakeBot:
    """Drive the real handler over doubles for Telegram and the service layer."""
    bot = _FakeBot()
    await on_callback_query(
        cast(Update, _build_update(query, with_chat=with_chat)),
        cast(ContextTypes.DEFAULT_TYPE, SimpleNamespace(bot=bot)),
        telegram_service=cast(TelegramService, service),
    )
    return bot


@pytest.mark.asyncio
async def test_the_press_is_acknowledged_and_the_card_is_rewritten() -> None:
    query = _FakeQuery()
    service = _FakeTelegramService()

    await _run(query, service)

    assert query.answers == [{"text": None, "show_alert": False}]
    assert query.edits == [{"text": "✅ done", "reply_markup": None}]


@pytest.mark.asyncio
async def test_a_toast_ack_does_not_rewrite_the_message() -> None:
    query = _FakeQuery()
    service = _FakeTelegramService(
        AgentResponse(
            text="",
            provider="capture-callback-handler",
            toast="🚧 Tasks/Events are currently in development!",
            show_alert=True,
            update_message=False,
        )
    )

    await _run(query, service)

    assert query.answers == [
        {"text": "🚧 Tasks/Events are currently in development!", "show_alert": True}
    ]
    assert query.edits == []


@pytest.mark.asyncio
async def test_the_resolved_buttons_are_removed_from_the_message() -> None:
    query = _FakeQuery()

    await _run(query, _FakeTelegramService())

    assert query.edits[0]["reply_markup"] is None


@pytest.mark.asyncio
async def test_a_reply_that_offers_new_buttons_keeps_a_keyboard() -> None:
    query = _FakeQuery()
    service = _FakeTelegramService(
        AgentResponse(
            text="Please confirm",
            provider="calendar-handler",
            buttons=(ResponseButton(label="🟢 Approve", callback_data=APPROVE_DATA),),
        )
    )

    await _run(query, service)

    assert query.edits[0]["reply_markup"] is not None


@pytest.mark.asyncio
async def test_the_press_is_routed_with_its_conversation_identity() -> None:
    service = _FakeTelegramService()

    await _run(_FakeQuery(), service)

    assert service.calls == [
        {"user_id": USER_ID, "chat_id": CHAT_ID, "callback_data": APPROVE_DATA}
    ]


@pytest.mark.asyncio
async def test_a_stale_button_is_acknowledged_but_changes_nothing() -> None:
    query = _FakeQuery()
    service = _FakeTelegramService(error=InvalidCallbackDataError("unknown action"))

    await _run(query, service)

    assert query.answers != []
    assert query.edits == []


@pytest.mark.asyncio
async def test_an_unexpected_failure_tells_the_user_on_the_card() -> None:
    query = _FakeQuery()
    service = _FakeTelegramService(error=RuntimeError("boom"))

    await _run(query, service)

    assert query.edits == [{"text": CALLBACK_FAILED_MESSAGE, "reply_markup": None}]


@pytest.mark.asyncio
async def test_an_unchanged_message_is_not_treated_as_a_failure() -> None:
    query = _FakeQuery()
    query.edit_errors = [BadRequest("Message is not modified")]

    await _run(query, _FakeTelegramService())

    assert query.edits == []


@pytest.mark.asyncio
async def test_a_rejected_edit_falls_through_to_the_failure_notice() -> None:
    query = _FakeQuery()
    query.edit_errors = [BadRequest("Message can't be edited")]

    await _run(query, _FakeTelegramService())

    assert query.edits == [{"text": CALLBACK_FAILED_MESSAGE, "reply_markup": None}]


@pytest.mark.asyncio
async def test_an_inaccessible_message_is_answered_with_a_new_one() -> None:
    query = _FakeQuery(has_message=False)
    service = _FakeTelegramService()

    bot = await _run(query, service)

    assert bot.sent == [{"chat_id": CHAT_ID, "text": "✅ done", "reply_markup": None}]
    assert query.edits == []


@pytest.mark.asyncio
async def test_a_query_without_data_is_ignored() -> None:
    query = _FakeQuery(data=None)
    service = _FakeTelegramService()

    await _run(query, service)

    assert service.calls == []
    assert query.answers == []


@pytest.mark.asyncio
async def test_a_query_without_a_chat_is_ignored() -> None:
    query = _FakeQuery()
    service = _FakeTelegramService()

    await _run(query, service, with_chat=False)

    assert service.calls == []
