"""Executors that hand a tool call to a handler which owns its own parsing.

Calendar, capture and reminders each run their own extraction, confirmation
tokens and follow-up state. Re-deriving a title or a due date from the tool
arguments would put a second interpretation of "next Saturday" in front of
theirs, so these executors pass the untouched message through and let the
handler behave exactly as it did before the router learned to call tools.
"""

import logging

from nova_agent.models.context import RequestContext
from nova_agent.models.message import IncomingMessage
from nova_agent.models.response import AgentResponse
from nova_agent.models.tools import (
    CreateReminderArgs,
    ManageCalendarArgs,
    ManageRemindersArgs,
    SearchNotesArgs,
)
from nova_agent.services.calendar.handlers import CalendarHandler
from nova_agent.services.capture.handlers import CaptureHandler
from nova_agent.services.notes.handlers import NotesHandler
from nova_agent.services.notes.query import NotesRequest
from nova_agent.services.tasks.handlers import RemindersHandler

logger = logging.getLogger(__name__)


class ManageCalendarExecutor:
    """Every calendar request, verbatim, to the untouched calendar handler."""

    def __init__(self, calendar_handler: CalendarHandler) -> None:
        self._calendar_handler = calendar_handler

    async def execute(
        self,
        args: ManageCalendarArgs,
        message: IncomingMessage,
        context: RequestContext,
    ) -> AgentResponse:
        _ = args
        logger.debug("agent_tool_delegating_to_calendar")
        return await self._calendar_handler.handle(message=message, context=context)


class CreateReminderExecutor:
    """Reminders and tasks go to capture triage, which asks how to save them."""

    def __init__(self, capture_handler: CaptureHandler) -> None:
        self._capture_handler = capture_handler

    async def execute(
        self,
        args: CreateReminderArgs,
        message: IncomingMessage,
        context: RequestContext,
    ) -> AgentResponse:
        _ = args
        logger.debug("agent_tool_delegating_to_capture")
        return await self._capture_handler.handle(message=message, context=context)


class ManageRemindersExecutor:
    """Browsing and editing existing reminders, including its selection state."""

    def __init__(self, reminders_handler: RemindersHandler) -> None:
        self._reminders_handler = reminders_handler

    async def execute(
        self,
        args: ManageRemindersArgs,
        message: IncomingMessage,
        context: RequestContext,
    ) -> AgentResponse:
        _ = args
        logger.debug("agent_tool_delegating_to_reminders")
        return await self._reminders_handler.handle(message=message, context=context)


class SearchNotesExecutor:
    """Notes lookup and deletion.

    The one delegating executor that does use its arguments: the model reads the
    search topic out of the sentence far better than a regex, so it passes a
    ready-made request instead of making the handler guess at "do I have notes
    about the atomic habits book".
    """

    def __init__(self, notes_handler: NotesHandler) -> None:
        self._notes_handler = notes_handler

    async def execute(
        self,
        args: SearchNotesArgs,
        message: IncomingMessage,
        context: RequestContext,
    ) -> AgentResponse:
        _ = message
        logger.debug("agent_tool_notes_search delete=%s", args.delete)
        return await self._notes_handler.handle_request(
            NotesRequest(query=args.query, delete=args.delete),
            context,
        )
