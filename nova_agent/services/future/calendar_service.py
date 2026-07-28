from nova_agent.models.message import IncomingMessage
from nova_agent.models.response import AgentResponse


class CalendarService:
    async def handle(self, message: IncomingMessage) -> AgentResponse:
        return AgentResponse(
            text="Calendar integration is not enabled yet.",
            provider="calendar-service",
        )
