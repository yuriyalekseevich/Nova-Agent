import logging

from nova_agent.models.context import RequestContext
from nova_agent.models.message import IncomingMessage
from nova_agent.models.response import AgentResponse

logger = logging.getLogger(__name__)


class ExpenseHandler:
    """Expense logging."""

    async def handle(self, message: IncomingMessage, context: RequestContext) -> AgentResponse:
        _ = (message, context)
        logger.info("expense_handler_started")
        return AgentResponse(
            text="Expense tracking is not enabled yet.",
            provider="expense-handler",
        )
