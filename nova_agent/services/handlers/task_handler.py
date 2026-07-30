import logging

from nova_agent.models.context import RequestContext
from nova_agent.models.message import IncomingMessage
from nova_agent.models.response import AgentResponse

logger = logging.getLogger(__name__)


class TaskHandler:
    """Task and reminder management."""

    async def handle(self, message: IncomingMessage, context: RequestContext) -> AgentResponse:
        _ = (message, context)
        logger.info("task_handler_started")
        return AgentResponse(
            text="Task management is not enabled yet.",
            provider="task-handler",
        )
