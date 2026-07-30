import pytest

from nova_agent.ai.providers.base import AIProvider
from nova_agent.ai.service import AIService
from nova_agent.config.constants import GREETING_RESPONSE
from nova_agent.models.context import RequestContext
from nova_agent.models.intent import Intent
from nova_agent.models.message import IncomingMessage
from nova_agent.models.response import AgentResponse
from nova_agent.services.context_service import ContextService
from nova_agent.services.handlers.base import IntentHandler
from nova_agent.services.handlers.calendar_handler import CalendarHandler
from nova_agent.services.handlers.chat_handler import ChatHandler
from nova_agent.services.handlers.greeting_handler import GreetingHandler
from nova_agent.services.handlers.registry import IntentHandlerRegistry
from nova_agent.services.intent_detector import IntentDetector
from nova_agent.services.message_router import MessageRouterService


class RecordingProvider(AIProvider):
    """AI provider that records the context it was called with."""

    def __init__(self) -> None:
        self.contexts: list[RequestContext] = []

    @property
    def name(self) -> str:
        return "fake"

    async def generate(self, message: IncomingMessage, context: RequestContext) -> str:
        _ = message
        self.contexts.append(context)
        return "ok"


class RecordingHandler:
    """Intent handler that records the context it was dispatched with."""

    def __init__(self) -> None:
        self.contexts: list[RequestContext] = []

    async def handle(self, message: IncomingMessage, context: RequestContext) -> AgentResponse:
        _ = message
        self.contexts.append(context)
        return AgentResponse(text="recorded", provider="recording-handler")


def _build_router(
    provider: RecordingProvider,
    extra_handlers: dict[Intent, IntentHandler] | None = None,
) -> MessageRouterService:
    chat_handler = ChatHandler(ai_service=AIService(provider))
    handlers: dict[Intent, IntentHandler] = {
        Intent.CHAT: chat_handler,
        Intent.GREETING: GreetingHandler(),
        Intent.CREATE_EVENT: CalendarHandler(),
    }
    handlers.update(extra_handlers or {})

    return MessageRouterService(
        context_service=ContextService(timezone_name="Europe/Kyiv"),
        intent_detector=IntentDetector(),
        handler_registry=IntentHandlerRegistry(
            handlers=handlers,
            fallback_handler=chat_handler,
        ),
    )


@pytest.mark.asyncio
async def test_router_dispatches_chat_to_ai_with_typed_context() -> None:
    provider = RecordingProvider()
    router = _build_router(provider)

    result = await router.handle(IncomingMessage(user_id=1, chat_id=2, text="hello there"))

    assert result.provider == "fake"
    assert result.text == "ok"
    context = provider.contexts[0]
    assert isinstance(context, RequestContext)
    assert (context.user_id, context.chat_id) == (1, 2)
    assert context.timezone == "Europe/Kyiv"
    assert context.current_datetime.tzinfo is not None


@pytest.mark.asyncio
async def test_router_answers_greeting_without_calling_ai() -> None:
    provider = RecordingProvider()
    router = _build_router(provider)

    result = await router.handle(IncomingMessage(user_id=1, chat_id=1, text="Hi"))

    assert result.text == GREETING_RESPONSE
    assert result.provider == "greeting-handler"
    assert provider.contexts == []


@pytest.mark.asyncio
async def test_router_gives_tool_handlers_the_same_context() -> None:
    provider = RecordingProvider()
    calendar_handler = RecordingHandler()
    router = _build_router(provider, extra_handlers={Intent.CREATE_EVENT: calendar_handler})

    result = await router.handle(
        IncomingMessage(user_id=7, chat_id=9, text="schedule a meeting tomorrow at 15:00")
    )

    assert result.text == "recorded"
    context = calendar_handler.contexts[0]
    assert context.current_datetime.tzinfo is not None
    assert context.timezone == "Europe/Kyiv"


@pytest.mark.asyncio
async def test_router_falls_back_when_intent_has_no_handler() -> None:
    provider = RecordingProvider()
    router = _build_router(provider)

    result = await router.handle(IncomingMessage(user_id=1, chat_id=1, text="I paid 30 for fuel"))

    assert result.provider == "fake"
    assert provider.contexts[0].user_id == 1
