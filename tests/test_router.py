from datetime import datetime

import pytest

from nova_agent.ai.service import AIService
from nova_agent.config.constants import GREETING_RESPONSE
from nova_agent.models.message import IncomingMessage
from nova_agent.services.context_service import ContextService
from nova_agent.services.future.calendar_service import CalendarService
from nova_agent.services.future.expense_service import ExpenseService
from nova_agent.services.future.task_service import TaskService
from nova_agent.services.intent_detector import IntentDetector
from nova_agent.services.message_router import MessageRouterService


class FakeProvider:
    def __init__(self) -> None:
        self.last_context: dict[str, str] = {}

    @property
    def name(self) -> str:
        return "fake"

    async def generate(self, message: IncomingMessage, context: dict[str, str]) -> str:
        _ = message
        self.last_context = context
        return "ok"


def _build_router(provider: FakeProvider) -> MessageRouterService:
    return MessageRouterService(
        ai_service=AIService(provider),
        context_service=ContextService(timezone_name="Europe/Kyiv"),
        intent_detector=IntentDetector(),
        calendar_service=CalendarService(),
        expense_service=ExpenseService(),
        task_service=TaskService(),
    )


@pytest.mark.asyncio
async def test_router_routes_chat_to_ai_with_temporal_context() -> None:
    provider = FakeProvider()
    router = _build_router(provider)

    result = await router.handle(IncomingMessage(user_id=1, chat_id=1, text="hello there"))

    assert result.provider == "fake"
    assert result.text == "ok"
    assert provider.last_context["timezone"] == "Europe/Kyiv"
    assert datetime.fromisoformat(provider.last_context["current_datetime"]).tzinfo is not None


@pytest.mark.asyncio
async def test_router_answers_greeting_without_calling_ai() -> None:
    provider = FakeProvider()
    router = _build_router(provider)

    result = await router.handle(IncomingMessage(user_id=1, chat_id=1, text="Hi"))

    assert result.text == GREETING_RESPONSE
    assert result.provider == "message-router"
    assert provider.last_context == {}
