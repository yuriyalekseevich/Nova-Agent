import logging

from nova_agent.config.constants import (
    CAPTURE_NOTE_BUTTON_LABEL,
    CAPTURE_REQUEST_UNCLEAR_MESSAGE,
)
from nova_agent.core.exceptions import NovaAgentError
from nova_agent.models.callback import CallbackAction, build_callback_data
from nova_agent.models.context import RequestContext
from nova_agent.models.message import IncomingMessage
from nova_agent.models.response import AgentResponse, ResponseButton
from nova_agent.services.capture.handlers import format_capture_preview
from nova_agent.services.capture.state import PendingCaptureStore
from nova_agent.services.router.handlers._draft_bridge import idea_draft_to_capture
from nova_agent.services.router.parsers.ideas_parser import IdeasParser

logger = logging.getLogger(__name__)

IDEAS_HANDLER_NAME = "ideas-handler"


class IdeasHandler:
    """Parses idea messages and confirms before writing to Notion Ideas."""

    def __init__(
        self,
        parser: IdeasParser,
        pending_captures: PendingCaptureStore,
    ) -> None:
        self._parser = parser
        self._pending_captures = pending_captures

    async def handle(self, message: IncomingMessage, context: RequestContext) -> AgentResponse:
        logger.info("⚙️ [Ideas Handler] Analyzing idea request...")
        logger.debug("ideas_handler_started user_text=%r", message.text)
        existing = self._pending_captures.find_active(message.user_id, message.chat_id)
        if existing is not None:
            logger.debug("ideas_handler_reprompt_existing_pending")
            return AgentResponse(
                text=format_capture_preview(existing.draft),
                provider=IDEAS_HANDLER_NAME,
                buttons=_idea_buttons(existing.token),
            )

        try:
            idea_draft = await self._parser.parse(message=message, context=context)
        except NovaAgentError as exc:
            logger.exception(
                '❌ [Ideas Handler] Failed to parse idea. user_text="%s"',
                message.text,
            )
            detail = str(exc).strip()
            return _reply(detail or CAPTURE_REQUEST_UNCLEAR_MESSAGE)

        capture_draft = idea_draft_to_capture(idea_draft)
        pending = self._pending_captures.reserve(
            draft=capture_draft,
            user_id=context.user_id,
            chat_id=context.chat_id,
        )
        logger.info("⏳ [Ideas Handler] Idea draft ready — awaiting user confirmation.")
        logger.debug("ideas_handler_draft_awaiting_confirmation token=%s", pending.token)
        return AgentResponse(
            text=format_capture_preview(capture_draft),
            provider=IDEAS_HANDLER_NAME,
            buttons=_idea_buttons(pending.token),
        )


def _idea_buttons(token: str) -> tuple[ResponseButton, ...]:
    return (
        ResponseButton(
            label="💡 Save idea",
            callback_data=build_callback_data(CallbackAction.CAPTURE_SAVE_NOTE, token),
        ),
    )


def _reply(text: str) -> AgentResponse:
    return AgentResponse(text=text, provider=IDEAS_HANDLER_NAME)
