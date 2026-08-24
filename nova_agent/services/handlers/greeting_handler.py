import logging

from nova_agent.config.constants import GREETING_RESPONSE
from nova_agent.models.context import RequestContext
from nova_agent.models.message import IncomingMessage
from nova_agent.models.response import AgentResponse

logger = logging.getLogger(__name__)


class GreetingHandler:
    """Deterministic greeting reply, answered without spending an LLM call."""

    async def handle(self, message: IncomingMessage, context: RequestContext) -> AgentResponse:
        _ = (message, context)
        logger.info("👋 [Greeting Handler] Sending welcome message.")
        logger.debug("greeting_handler_started")
        return AgentResponse(text=GREETING_RESPONSE, provider="greeting-handler")
