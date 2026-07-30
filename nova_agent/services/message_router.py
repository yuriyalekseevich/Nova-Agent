import logging

from nova_agent.models.message import IncomingMessage
from nova_agent.models.response import AgentResponse
from nova_agent.services.context_service import ContextService
from nova_agent.services.handlers.registry import IntentHandlerRegistry
from nova_agent.services.intent_detector import IntentDetector

logger = logging.getLogger(__name__)


class MessageRouterService:
    def __init__(
        self,
        context_service: ContextService,
        intent_detector: IntentDetector,
        handler_registry: IntentHandlerRegistry,
    ) -> None:
        self._context_service = context_service
        self._intent_detector = intent_detector
        self._handler_registry = handler_registry

    async def handle(self, message: IncomingMessage) -> AgentResponse:
        intent = self._intent_detector.detect(message)
        logger.info("message_router_intent_detected intent=%s", intent.value)

        context = await self._context_service.build_context(message)
        handler = self._handler_registry.resolve(intent)

        logger.info("message_router_route handler=%s", type(handler).__name__)
        return await handler.handle(message=message, context=context)
