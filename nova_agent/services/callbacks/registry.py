import logging
from collections.abc import Mapping

from nova_agent.models.callback import CallbackAction
from nova_agent.services.callbacks.base import CallbackHandler

logger = logging.getLogger(__name__)


class CallbackHandlerRegistry:
    """Immutable action-to-handler lookup built once during composition.

    Unlike ``IntentHandlerRegistry`` there is no fallback: an unknown button is a
    stale or forged payload, and guessing what it meant could apply the wrong
    side effect. Unroutable presses are reported to the caller instead.
    """

    def __init__(self, handlers: Mapping[CallbackAction, CallbackHandler]) -> None:
        self._handlers: dict[CallbackAction, CallbackHandler] = dict(handlers)

    @property
    def registered_actions(self) -> tuple[CallbackAction, ...]:
        return tuple(self._handlers)

    def resolve(self, action: CallbackAction) -> CallbackHandler | None:
        handler = self._handlers.get(action)
        if handler is None:
            logger.warning("callback_handler_missing action=%s", action.value)
        return handler
