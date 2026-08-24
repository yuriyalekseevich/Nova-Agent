import logging

from nova_agent.core.exceptions import InvalidCallbackDataError
from nova_agent.models.callback import parse_callback_data
from nova_agent.models.response import AgentResponse
from nova_agent.services.callbacks.registry import CallbackHandlerRegistry
from nova_agent.services.context_service import ContextService

logger = logging.getLogger(__name__)


class CallbackRouterService:
    """Routes a button press to its handler with the same context as a message.

    Kept apart from ``MessageRouterService`` because a callback skips intent
    detection entirely - the action was decided when the button was offered.
    """

    def __init__(
        self,
        context_service: ContextService,
        handler_registry: CallbackHandlerRegistry,
    ) -> None:
        self._context_service = context_service
        self._handler_registry = handler_registry

    async def handle(self, user_id: int, chat_id: int, callback_data: str) -> AgentResponse:
        """Dispatch ``callback_data``.

        Raises:
            InvalidCallbackDataError: the payload is malformed or has no handler.
        """
        callback = parse_callback_data(user_id=user_id, chat_id=chat_id, data=callback_data)
        logger.debug("callback_router_parsed action=%s", callback.action.value)

        handler = self._handler_registry.resolve(callback.action)
        if handler is None:
            raise InvalidCallbackDataError(f"No handler registered for '{callback.action.value}'")

        context = await self._context_service.build_context_for(user_id=user_id, chat_id=chat_id)
        logger.debug("callback_router_route handler=%s", type(handler).__name__)
        return await handler.handle(callback=callback, context=context)
