import logging

from nova_agent.models.context import RequestContext
from nova_agent.models.message import IncomingMessage
from nova_agent.models.response import AgentResponse

logger = logging.getLogger(__name__)


class CalendarHandler:
    """Calendar events. Receives the request context, so relative dates are resolvable."""

    async def handle(self, message: IncomingMessage, context: RequestContext) -> AgentResponse:
        _ = message
        logger.info(
            "calendar_handler_started current_datetime=%s",
            context.current_datetime.isoformat(timespec="seconds"),
        )
        return AgentResponse(
            text="Calendar integration is not enabled yet.",
            provider="calendar-handler",
        )
