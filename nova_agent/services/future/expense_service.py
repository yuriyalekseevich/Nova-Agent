from nova_agent.models.message import IncomingMessage
from nova_agent.models.response import AgentResponse


class ExpenseService:
    async def handle(self, message: IncomingMessage) -> AgentResponse:
        return AgentResponse(
            text="Expense tracking is not enabled yet.",
            provider="expense-service",
        )
