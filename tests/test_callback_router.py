import pytest

from nova_agent.core.exceptions import InvalidCallbackDataError
from nova_agent.models.callback import CallbackAction, IncomingCallback, build_callback_data
from nova_agent.models.context import RequestContext
from nova_agent.models.response import AgentResponse
from nova_agent.services.callback_router import CallbackRouterService
from nova_agent.services.callbacks.base import CallbackHandler
from nova_agent.services.callbacks.registry import CallbackHandlerRegistry
from nova_agent.services.context_service import ContextService

TOKEN = "v9BQUbyBsKcuCUvKGan1uQ"
USER_ID = 42
CHAT_ID = 77


class RecordingCallbackHandler:
    """Callback handler that records what it was dispatched with."""

    def __init__(self, label: str = "recorded") -> None:
        self._label = label
        self.callbacks: list[IncomingCallback] = []
        self.contexts: list[RequestContext] = []

    async def handle(self, callback: IncomingCallback, context: RequestContext) -> AgentResponse:
        self.callbacks.append(callback)
        self.contexts.append(context)
        return AgentResponse(text=self._label, provider="recording-callback-handler")


def _build_router(
    handlers: dict[CallbackAction, CallbackHandler] | None = None,
) -> tuple[CallbackRouterService, RecordingCallbackHandler]:
    handler = RecordingCallbackHandler()
    registry = CallbackHandlerRegistry(
        handlers=handlers if handlers is not None else {CallbackAction.CALENDAR_APPROVE: handler}
    )
    router = CallbackRouterService(
        context_service=ContextService(timezone_name="Europe/Kyiv"),
        handler_registry=registry,
    )
    return router, handler


@pytest.mark.asyncio
async def test_a_button_press_reaches_its_handler_with_a_typed_callback() -> None:
    router, handler = _build_router()

    response = await router.handle(
        user_id=USER_ID,
        chat_id=CHAT_ID,
        callback_data=build_callback_data(CallbackAction.CALENDAR_APPROVE, TOKEN),
    )

    assert response.text == "recorded"
    callback = handler.callbacks[0]
    assert callback.action is CallbackAction.CALENDAR_APPROVE
    assert callback.token == TOKEN
    assert (callback.user_id, callback.chat_id) == (USER_ID, CHAT_ID)


@pytest.mark.asyncio
async def test_a_button_press_gets_the_same_context_as_a_message() -> None:
    router, handler = _build_router()

    await router.handle(
        user_id=USER_ID,
        chat_id=CHAT_ID,
        callback_data=build_callback_data(CallbackAction.CALENDAR_APPROVE, TOKEN),
    )

    context = handler.contexts[0]
    assert isinstance(context, RequestContext)
    assert (context.user_id, context.chat_id) == (USER_ID, CHAT_ID)
    assert context.timezone == "Europe/Kyiv"
    assert context.current_datetime.utcoffset() is not None


@pytest.mark.asyncio
async def test_malformed_data_is_rejected_before_a_handler_runs() -> None:
    router, handler = _build_router()

    with pytest.raises(InvalidCallbackDataError):
        await router.handle(user_id=USER_ID, chat_id=CHAT_ID, callback_data="totally_unrelated")

    assert handler.callbacks == []


@pytest.mark.asyncio
async def test_an_action_without_a_handler_is_rejected_rather_than_guessed() -> None:
    router, _ = _build_router(handlers={})

    with pytest.raises(InvalidCallbackDataError):
        await router.handle(
            user_id=USER_ID,
            chat_id=CHAT_ID,
            callback_data=build_callback_data(CallbackAction.CALENDAR_APPROVE, TOKEN),
        )


def test_the_registry_exposes_its_actions_for_startup_logging() -> None:
    handler = RecordingCallbackHandler()
    registry = CallbackHandlerRegistry(
        handlers={
            CallbackAction.CALENDAR_APPROVE: handler,
            CallbackAction.CALENDAR_DECLINE: handler,
        }
    )

    assert registry.registered_actions == (
        CallbackAction.CALENDAR_APPROVE,
        CallbackAction.CALENDAR_DECLINE,
    )


def test_the_registry_snapshot_is_isolated_from_caller_mutations() -> None:
    handlers: dict[CallbackAction, CallbackHandler] = {}
    registry = CallbackHandlerRegistry(handlers=handlers)

    handlers[CallbackAction.CALENDAR_APPROVE] = RecordingCallbackHandler()

    assert registry.resolve(CallbackAction.CALENDAR_APPROVE) is None
    assert registry.registered_actions == ()


def test_a_recording_handler_satisfies_the_protocol() -> None:
    assert isinstance(RecordingCallbackHandler(), CallbackHandler)
