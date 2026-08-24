import logging
from collections.abc import Mapping

from nova_agent.services.router.classifier import IntentType
from nova_agent.services.handlers.base import IntentHandler

logger = logging.getLogger(__name__)


class ContentHandlerRegistry:
    """Routes classified content intents to isolated domain handlers."""

    def __init__(self, handlers: Mapping[IntentType, IntentHandler]) -> None:
        self._handlers: dict[IntentType, IntentHandler] = dict(handlers)

    @property
    def registered_intents(self) -> tuple[IntentType, ...]:
        return tuple(self._handlers)

    def resolve(self, intent: IntentType) -> IntentHandler:
        handler = self._handlers.get(intent)
        if handler is None:
            logger.warning("content_handler_missing intent=%s", intent.value)
            raise KeyError(f"No handler registered for content intent {intent.value!r}")
        return handler
