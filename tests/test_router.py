import pytest

from nova_agent.ai.service import AIService
from nova_agent.models.message import IncomingMessage
from nova_agent.services.context_service import ContextService
from nova_agent.services.future.calendar_service import CalendarService
from nova_agent.services.future.expense_service import ExpenseService
from nova_agent.services.future.task_service import TaskService
from nova_agent.services.intent_detector import IntentDetector
from nova_agent.services.message_router import MessageRouterService


class FakeProvider:
    @property
    def name(self) -> str:
        return "fake"

    async def generate(self, message: IncomingMessage, context: dict[str, str]) -> str:
        _ = (message, context)
        return "ok"


@pytest.mark.asyncio
async def test_router_routes_chat_to_ai() -> None:
    router = MessageRouterService(
        ai_service=AIService(FakeProvider()),
        context_service=ContextService(),
        intent_detector=IntentDetector(),
        calendar_service=CalendarService(),
        expense_service=ExpenseService(),
        task_service=TaskService(),
    )

    result = await router.handle(IncomingMessage(user_id=1, chat_id=1, text="hello there"))
    assert result.provider == "fake"
    assert result.text == "ok"
