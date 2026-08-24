import logging

from nova_agent.models.message import IncomingMessage
from nova_agent.models.response import AgentResponse
from nova_agent.services.context_service import ContextService
from nova_agent.services.handlers.registry import IntentHandlerRegistry
from nova_agent.services.intent_detector import IntentDetector
from nova_agent.services.router.classifier import IntentClassifier, IntentType
from nova_agent.services.router.registry import ContentHandlerRegistry

logger = logging.getLogger(__name__)


class MessageRouterService:
    def __init__(
        self,
        context_service: ContextService,
        intent_detector: IntentDetector,
        handler_registry: IntentHandlerRegistry,
        intent_classifier: IntentClassifier,
        content_registry: ContentHandlerRegistry,
        capture_followup_handler: object | None = None,
    ) -> None:
        self._context_service = context_service
        self._intent_detector = intent_detector
        self._handler_registry = handler_registry
        self._intent_classifier = intent_classifier
        self._content_registry = content_registry
        self._capture_followup_handler = capture_followup_handler

    async def handle(self, message: IncomingMessage) -> AgentResponse:
        context = await self._context_service.build_context(message)
        normalized_text = message.text.strip()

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
                "🔀 [Router] Intent classified as: %s. Routing to %s.",
                operational_intent.value.upper(),
                handler_name,
            )
            logger.debug(
                "message_router_operational_intent intent=%s handler=%s",
                operational_intent.value,
                handler_name,
            )
            return await handler.handle(message=message, context=context)

        content_intent = await self._intent_classifier.classify(normalized_text, context)
        content_handler = self._content_registry.resolve(content_intent)
        handler_name = type(content_handler).__name__
        logger.info(
            "🔀 [Router] Intent classified as: %s. Routing to %s.",
            content_intent.value.upper(),
            handler_name,
        )
        logger.debug(
            "message_router_content_intent intent=%s handler=%s",
            content_intent.value,
            handler_name,
        )
        return await content_handler.handle(message=message, context=context)
