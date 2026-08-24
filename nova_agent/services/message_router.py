import logging

from nova_agent.ai.service import AIService
from nova_agent.models.message import IncomingMessage
from nova_agent.models.response import AgentResponse
from nova_agent.services.context_service import ContextService
from nova_agent.services.handlers.registry import IntentHandlerRegistry
from nova_agent.services.intent_detector import IntentDetector

logger = logging.getLogger(__name__)


class MessageRouterService:
    """Three stages, cheapest first.

    A pending capture answers itself. Then the regex detector claims greetings,
    calendar work and replies that continue the previous turn. Whatever is left
    is genuinely open-ended, and only that reaches the agent brain — which is
    also the only stage that costs an LLM round-trip.
    """

    def __init__(
        self,
        context_service: ContextService,
        intent_detector: IntentDetector,
        handler_registry: IntentHandlerRegistry,
        ai_service: AIService,
        capture_followup_handler: object | None = None,
    ) -> None:
        self._context_service = context_service
        self._intent_detector = intent_detector
        self._handler_registry = handler_registry
        self._ai_service = ai_service
        self._capture_followup_handler = capture_followup_handler

    async def handle(self, message: IncomingMessage) -> AgentResponse:
        context = await self._context_service.build_context(message)

        if self._capture_followup_handler is not None:
            followup = await self._capture_followup_handler.try_handle(message, context)
            if followup is not None:
                logger.info(
                    "🔀 [Router] Continuing pending capture follow-up → %s.",
                    followup.provider,
                )
                logger.debug(
                    "message_router_capture_followup provider=%s",
                    followup.provider,
                )
                return followup

        operational_intent = self._intent_detector.detect_operational(message)
        if operational_intent is not None:
            handler = self._handler_registry.resolve(operational_intent)
            handler_name = type(handler).__name__
            logger.info(
                "🔀 [Router] Intent matched: %s. Routing to %s.",
                operational_intent.value.upper(),
                handler_name,
            )
            logger.debug(
                "message_router_operational_intent intent=%s handler=%s",
                operational_intent.value,
                handler_name,
            )
            return await handler.handle(message=message, context=context)

        logger.debug("message_router_delegating_to_agent")
        return await self._ai_service.route(message=message, context=context)
