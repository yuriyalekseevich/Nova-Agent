from datetime import datetime, timezone

import pytest

from nova_agent.models.context import RequestContext
from nova_agent.models.intent import Intent
from nova_agent.models.message import IncomingMessage
from nova_agent.models.response import AgentResponse
from nova_agent.services.handlers.base import IntentHandler
from nova_agent.services.handlers.registry import IntentHandlerRegistry


class StubHandler:
    def __init__(self, label: str) -> None:
        self._label = label

    async def handle(self, message: IncomingMessage, context: RequestContext) -> AgentResponse:
        _ = (message, context)
        return AgentResponse(text=self._label, provider=self._label)


def _build_registry() -> tuple[IntentHandlerRegistry, IntentHandler, IntentHandler]:
    calendar_handler = StubHandler("calendar")
    fallback_handler = StubHandler("fallback")
    registry = IntentHandlerRegistry(
        handlers={Intent.CREATE_EVENT: calendar_handler},
        fallback_handler=fallback_handler,
    )
    return registry, calendar_handler, fallback_handler


def test_resolve_returns_registered_handler() -> None:
    registry, calendar_handler, _ = _build_registry()

    assert registry.resolve(Intent.CREATE_EVENT) is calendar_handler


def test_resolve_returns_fallback_for_unregistered_intent() -> None:
    registry, _, fallback_handler = _build_registry()

    assert registry.resolve(Intent.MANAGE_REMINDERS) is fallback_handler


def test_registered_intents_are_exposed_for_startup_logging() -> None:
    registry, _, _ = _build_registry()

    assert registry.registered_intents == (Intent.CREATE_EVENT,)


def test_registry_snapshot_is_isolated_from_caller_mutations() -> None:
    handlers: dict[Intent, IntentHandler] = {Intent.CREATE_EVENT: StubHandler("calendar")}
    fallback_handler = StubHandler("fallback")
    registry = IntentHandlerRegistry(handlers=handlers, fallback_handler=fallback_handler)

    handlers[Intent.MANAGE_REMINDERS] = StubHandler("reminders")

    assert registry.resolve(Intent.MANAGE_REMINDERS) is fallback_handler
    assert registry.registered_intents == (Intent.CREATE_EVENT,)


@pytest.mark.asyncio
async def test_resolved_handler_matches_the_protocol() -> None:
    registry, _, _ = _build_registry()
    context = RequestContext(
        user_id=1,
        chat_id=1,
        current_datetime=datetime(2026, 7, 30, 12, 0, tzinfo=timezone.utc),
        timezone="UTC",
    )

    handler = registry.resolve(Intent.CREATE_EVENT)
    response = await handler.handle(
        message=IncomingMessage(user_id=1, chat_id=1, text="schedule a meeting"),
        context=context,
    )

    assert isinstance(handler, IntentHandler)
    assert response.text == "calendar"
