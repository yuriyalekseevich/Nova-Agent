import logging

from nova_agent.ai.service import AIService
from nova_agent.models.context import RequestContext
from nova_agent.models.message import IncomingMessage
from nova_agent.models.response import AgentResponse

logger = logging.getLogger(__name__)


class ChatHandler:
    """Free-form conversation: delegates generation to the configured AI provider."""

    def __init__(self, ai_service: AIService) -> None:
        self._ai_service = ai_service

    async def handle(self, message: IncomingMessage, context: RequestContext) -> AgentResponse:
        logger.info("💬 [Chat Handler] Generating conversational reply...")
        logger.debug("chat_handler_started user_text=%r", message.text)
        return await self._ai_service.ask(message=message, context=context)
