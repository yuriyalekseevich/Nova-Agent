"""Shared test doubles for the decoupled message router."""

from nova_agent.models.context import RequestContext
from nova_agent.services.handlers.base import IntentHandler
from nova_agent.services.router.classifier import IntentType


class FakeIntentClassifier:
    def __init__(self, intent: IntentType = IntentType.QUICK_NOTE) -> None:
        self.intent = intent
        self.calls: list[str] = []

    async def classify(self, text: str, context: RequestContext) -> IntentType:
        _ = context
        self.calls.append(text)
        return self.intent


def build_content_registry(handlers: dict[IntentType, IntentHandler]) -> "ContentHandlerRegistry":
    from nova_agent.services.router.registry import ContentHandlerRegistry

    return ContentHandlerRegistry(handlers=handlers)
