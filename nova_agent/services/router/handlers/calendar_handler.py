import logging

from nova_agent.models.context import RequestContext
from nova_agent.models.message import IncomingMessage
from nova_agent.models.response import AgentResponse
from nova_agent.services.calendar.handlers import CalendarHandler

logger = logging.getLogger(__name__)


class CalendarContentHandler:
    """Routes classified calendar content to the isolated calendar domain handler."""

    def __init__(self, calendar_handler: CalendarHandler) -> None:
        self._calendar_handler = calendar_handler

    async def handle(self, message: IncomingMessage, context: RequestContext) -> AgentResponse:
        logger.debug("calendar_content_handler_delegating user_text=%r", message.text)
        return await self._calendar_handler.handle(message=message, context=context)
