"""Cover for the three routing stages and, above all, the boundary between them.

What matters here is which messages the regex shortcut claims and which it lets
through: a message wrongly claimed never reaches the brain, and a calendar
message wrongly released loses the handler that owns its confirmation tokens.
"""

import pytest

from nova_agent.config.constants import GREETING_RESPONSE
from nova_agent.models.context import RequestContext
from nova_agent.models.intent import Intent
from nova_agent.models.message import IncomingMessage
from nova_agent.models.response import AgentResponse
from nova_agent.models.tools import AgentToolName
from nova_agent.services.context_service import ContextService
from nova_agent.services.handlers.base import IntentHandler
from nova_agent.services.handlers.greeting_handler import GreetingHandler
from nova_agent.services.handlers.registry import IntentHandlerRegistry
from nova_agent.services.intent_detector import IntentDetector
from nova_agent.services.message_router import MessageRouterService
from tests.agent_helpers import FakeToolProvider, RecordingExecutor, build_ai_service


class RecordingHandler:
    def __init__(self, provider_name: str = "recording-handler") -> None:
        self.contexts: list[RequestContext] = []
        self.provider_name = provider_name

    async def handle(self, message: IncomingMessage, context: RequestContext) -> AgentResponse:
        _ = message
        self.contexts.append(context)
        return AgentResponse(text="recorded", provider=self.provider_name)


def _build_router(
    provider: FakeToolProvider,
    *,
    executors: dict | None = None,
    calendar_handler: IntentHandler | None = None,
    detector: IntentDetector | None = None,
) -> MessageRouterService:
    fallback = RecordingHandler("fallback-handler")
    handlers: dict[Intent, IntentHandler] = {
        Intent.GREETING: GreetingHandler(),
        Intent.CREATE_EVENT: calendar_handler or RecordingHandler("calendar-handler"),
    }
    return MessageRouterService(
        context_service=ContextService(timezone_name="Europe/Kyiv"),
        intent_detector=detector or IntentDetector(),
        handler_registry=IntentHandlerRegistry(
            handlers=handlers,
            fallback_handler=fallback,
        ),
        ai_service=build_ai_service(provider, executors or {}),
    )


@pytest.mark.asyncio
async def test_greeting_is_answered_without_reaching_the_model() -> None:
    provider = FakeToolProvider(tool=AgentToolName.SAVE_QUICK_NOTE)
    router = _build_router(provider)

    result = await router.handle(IncomingMessage(user_id=1, chat_id=1, text="Hi"))

    assert result.text == GREETING_RESPONSE
    assert result.provider == "greeting-handler"
    assert provider.user_prompts == []


@pytest.mark.asyncio
async def test_calendar_phrasing_reaches_the_calendar_handler_directly() -> None:
    provider = FakeToolProvider(tool=AgentToolName.SAVE_QUICK_NOTE)
    calendar_handler = RecordingHandler("calendar-handler")
    router = _build_router(provider, calendar_handler=calendar_handler)

    result = await router.handle(
        IncomingMessage(user_id=7, chat_id=9, text="schedule a meeting tomorrow at 15:00")
    )

    assert result.text == "recorded"
    assert provider.user_prompts == []
    context = calendar_handler.contexts[0]
    assert context.timezone == "Europe/Kyiv"
    assert context.current_datetime.tzinfo is not None


@pytest.mark.asyncio
async def test_unclaimed_messages_go_to_the_agent_with_their_original_text() -> None:
    provider = FakeToolProvider(
        tool=AgentToolName.SAVE_SPEND,
        arguments='{"place": "Studenac", "amount": 23, "spend_type": "Grocery"}',
    )
    spends = RecordingExecutor("spends-executor")
    router = _build_router(provider, executors={AgentToolName.SAVE_SPEND: spends})

    result = await router.handle(
        IncomingMessage(user_id=1, chat_id=1, text="потратил 23 евро в Studenac")
    )

    assert result.provider == "spends-executor"
    assert provider.user_prompts == ["потратил 23 евро в Studenac"]
    args, message = spends.calls[0]
    assert args.place == "Studenac"
    assert message.text == "потратил 23 евро в Studenac"


@pytest.mark.asyncio
async def test_a_question_is_answered_in_prose_and_saved_nowhere() -> None:
    provider = FakeToolProvider(text="Gravity bends spacetime.")
    quick_notes = RecordingExecutor("quick-notes-executor")
    router = _build_router(provider, executors={AgentToolName.SAVE_QUICK_NOTE: quick_notes})

    result = await router.handle(
        IncomingMessage(user_id=1, chat_id=1, text="How does gravity work?")
    )

    assert result.text == "Gravity bends spacetime."
    assert result.provider == "fake"
    assert quick_notes.calls == []


@pytest.mark.asyncio
async def test_a_pending_capture_followup_short_circuits_everything() -> None:
    class _Followup:
        async def try_handle(self, message, context):
            _ = (message, context)
            return AgentResponse(text="followup", provider="capture-handler")

    provider = FakeToolProvider(tool=AgentToolName.SAVE_QUICK_NOTE)
    router = MessageRouterService(
        context_service=ContextService(timezone_name="Europe/Kyiv"),
        intent_detector=IntentDetector(),
        handler_registry=IntentHandlerRegistry(
            handlers={},
            fallback_handler=RecordingHandler(),
        ),
        ai_service=build_ai_service(provider, {}),
        capture_followup_handler=_Followup(),
    )

    result = await router.handle(IncomingMessage(user_id=1, chat_id=1, text="yes"))

    assert result.text == "followup"
    assert provider.user_prompts == []


@pytest.mark.asyncio
async def test_a_reply_to_a_pending_reminder_prompt_never_reaches_the_agent() -> None:
    provider = FakeToolProvider(tool=AgentToolName.SAVE_QUICK_NOTE)
    reminders = RecordingHandler("reminders-handler")
    router = MessageRouterService(
        context_service=ContextService(timezone_name="Europe/Kyiv"),
        intent_detector=IntentDetector(has_reminders_awaiting=lambda user_id, chat_id: True),
        handler_registry=IntentHandlerRegistry(
            handlers={Intent.MANAGE_REMINDERS: reminders},
            fallback_handler=RecordingHandler(),
        ),
        ai_service=build_ai_service(provider, {}),
    )

    result = await router.handle(
        IncomingMessage(user_id=1, chat_id=1, text="tomorrow at 10:00")
    )

    assert result.provider == "reminders-handler"
    assert provider.user_prompts == []
