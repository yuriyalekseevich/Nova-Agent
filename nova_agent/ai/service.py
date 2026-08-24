import logging

from nova_agent.ai.providers.base import AIProvider
from nova_agent.models.context import RequestContext
from nova_agent.models.message import IncomingMessage
from nova_agent.models.response import AgentResponse

logger = logging.getLogger(__name__)


class AIService:
    def __init__(self, provider: AIProvider) -> None:
        self._provider = provider

    async def ask(self, message: IncomingMessage, context: RequestContext) -> AgentResponse:
        logger.debug("ai_service_request_started provider=%s", self._provider.name)
        text = await self._provider.generate(message=message, context=context)
        logger.debug("ai_service_request_finished provider=%s", self._provider.name)
        return AgentResponse(text=text, provider=self._provider.name)
