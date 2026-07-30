import logging
from collections.abc import Mapping

from nova_agent.models.intent import Intent
from nova_agent.services.handlers.base import IntentHandler

logger = logging.getLogger(__name__)


class IntentHandlerRegistry:
    """Immutable intent-to-handler lookup built once during composition.

    New capabilities are added by registering a handler, never by editing the
    router. ``fallback_handler`` keeps the bot answering when an intent has no
    handler yet, so shipping a new ``Intent`` member cannot break a live request.
    """

    def __init__(
        self,
        handlers: Mapping[Intent, IntentHandler],
        fallback_handler: IntentHandler,
    ) -> None:
        self._handlers: dict[Intent, IntentHandler] = dict(handlers)
        self._fallback_handler = fallback_handler

    @property
    def registered_intents(self) -> tuple[Intent, ...]:
        return tuple(self._handlers)

    def resolve(self, intent: Intent) -> IntentHandler:
        handler = self._handlers.get(intent)
        if handler is None:
            logger.warning("intent_handler_missing_fallback_used intent=%s", intent.value)
            return self._fallback_handler
        return handler
