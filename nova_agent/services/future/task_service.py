from nova_agent.models.message import IncomingMessage
from nova_agent.models.response import AgentResponse


class TaskService:
    async def handle(self, message: IncomingMessage) -> AgentResponse:
        return AgentResponse(
            text="Task management is not enabled yet.",
            provider="task-service",
        )
