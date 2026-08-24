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
from nova_agent.services.handlers.chat_handler import ChatHandler
from nova_agent.services.handlers.greeting_handler import GreetingHandler
from nova_agent.services.handlers.registry import IntentHandlerRegistry
from nova_agent.services.intent_detector import IntentDetector
from nova_agent.services.message_router import MessageRouterService
from nova_agent.services.router.classifier import IntentClassifier, IntentType
from nova_agent.services.router.registry import ContentHandlerRegistry


class RecordingProvider(AIProvider):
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
    def __init__(self, provider_name: str = "recording-handler") -> None:
        self.contexts: list[RequestContext] = []
        self.provider_name = provider_name

    async def handle(self, message: IncomingMessage, context: RequestContext) -> AgentResponse:
        _ = message
        self.contexts.append(context)
        return AgentResponse(text="recorded", provider=self.provider_name)


class FakeClassifier:
    def __init__(self, intent: IntentType) -> None:
        self.intent = intent
        self.calls: list[str] = []

    async def classify(self, text: str, context: RequestContext) -> IntentType:
        _ = context
        self.calls.append(text)
        return self.intent


def _build_router(
    provider: RecordingProvider,
    *,
    extra_handlers: dict[Intent, IntentHandler] | None = None,
    content_intent: IntentType = IntentType.QUICK_NOTE,
) -> MessageRouterService:
    chat_handler = ChatHandler(ai_service=AIService(provider))
    spends_handler = RecordingHandler("spends-handler")
    handlers: dict[Intent, IntentHandler] = {
        Intent.CHAT: chat_handler,
        Intent.GREETING: GreetingHandler(),
        Intent.CREATE_EVENT: RecordingHandler("calendar-handler"),
    }
    handlers.update(extra_handlers or {})

    return MessageRouterService(
        context_service=ContextService(timezone_name="Europe/Kyiv"),
        intent_detector=IntentDetector(),
        handler_registry=IntentHandlerRegistry(
            handlers=handlers,
            fallback_handler=chat_handler,
        ),
        intent_classifier=FakeClassifier(content_intent),
        content_registry=ContentHandlerRegistry(
            handlers={
                IntentType.SPENDS: spends_handler,
                IntentType.CALENDAR: RecordingHandler("calendar-content-handler"),
                IntentType.IDEA: RecordingHandler("ideas-handler"),
                IntentType.QUICK_NOTE: RecordingHandler("quick-notes-handler"),
            }
        ),
    )


@pytest.mark.asyncio
async def test_router_dispatches_chat_to_ai_with_typed_context() -> None:
    provider = RecordingProvider()
    router = _build_router(provider)

    result = await router.handle(IncomingMessage(user_id=1, chat_id=2, text="How does gravity work?"))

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
    calendar_handler = RecordingHandler("calendar-handler")
    router = MessageRouterService(
        context_service=ContextService(timezone_name="Europe/Kyiv"),
        intent_detector=IntentDetector(),
        handler_registry=IntentHandlerRegistry(
            handlers={
                Intent.CHAT: ChatHandler(ai_service=AIService(provider)),
                Intent.GREETING: GreetingHandler(),
                Intent.CREATE_EVENT: calendar_handler,
            },
            fallback_handler=ChatHandler(ai_service=AIService(provider)),
        ),
        intent_classifier=FakeClassifier(IntentType.CALENDAR),
        content_registry=ContentHandlerRegistry(
            handlers={IntentType.CALENDAR: calendar_handler}
        ),
    )

    result = await router.handle(
        IncomingMessage(user_id=7, chat_id=9, text="schedule a meeting tomorrow at 15:00")
    )

    assert result.text == "recorded"
    context = calendar_handler.contexts[0]
    assert context.current_datetime.tzinfo is not None
    assert context.timezone == "Europe/Kyiv"


@pytest.mark.asyncio
async def test_router_routes_classified_spends_to_spends_handler() -> None:
    provider = RecordingProvider()
    router = _build_router(provider, content_intent=IntentType.SPENDS)

    result = await router.handle(IncomingMessage(user_id=1, chat_id=1, text="I paid 30 for fuel"))

    assert result.provider == "spends-handler"
    assert result.text == "recorded"
