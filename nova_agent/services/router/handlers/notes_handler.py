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
from nova_agent.services.router.handlers._draft_bridge import quick_note_draft_to_capture
from nova_agent.services.router.parsers.notes_parser import QuickNotesParser

logger = logging.getLogger(__name__)

NOTES_HANDLER_NAME = "quick-notes-handler"


class QuickNotesHandler:
    """Parses general notes and confirms before writing to Notion Quick Notes."""

    def __init__(
        self,
        parser: QuickNotesParser,
        pending_captures: PendingCaptureStore,
    ) -> None:
        self._parser = parser
        self._pending_captures = pending_captures

    async def handle(self, message: IncomingMessage, context: RequestContext) -> AgentResponse:
        logger.info("⚙️ [Quick Notes Handler] Analyzing note request...")
        logger.debug("quick_notes_handler_started user_text=%r", message.text)
        existing = self._pending_captures.find_active(message.user_id, message.chat_id)
        if existing is not None:
            logger.debug("quick_notes_handler_reprompt_existing_pending")
            return AgentResponse(
                text=format_capture_preview(existing.draft),
                provider=NOTES_HANDLER_NAME,
                buttons=_note_buttons(existing.token),
            )

        try:
            note_draft = await self._parser.parse(message=message, context=context)
        except NovaAgentError as exc:
            logger.exception(
                '❌ [Quick Notes Handler] Failed to parse note. user_text="%s"',
                message.text,
            )
            detail = str(exc).strip()
            return _reply(detail or CAPTURE_REQUEST_UNCLEAR_MESSAGE)

        capture_draft = quick_note_draft_to_capture(note_draft)
        pending = self._pending_captures.reserve(
            draft=capture_draft,
            user_id=context.user_id,
            chat_id=context.chat_id,
        )
        logger.info("⏳ [Quick Notes Handler] Note draft ready — awaiting user confirmation.")
        logger.debug("quick_notes_handler_draft_awaiting_confirmation token=%s", pending.token)
        return AgentResponse(
            text=format_capture_preview(capture_draft),
            provider=NOTES_HANDLER_NAME,
            buttons=_note_buttons(pending.token),
        )


def _note_buttons(token: str) -> tuple[ResponseButton, ...]:
    return (
        ResponseButton(
            label=CAPTURE_NOTE_BUTTON_LABEL,
            callback_data=build_callback_data(CallbackAction.CAPTURE_SAVE_NOTE, token),
        ),
    )


def _reply(text: str) -> AgentResponse:
    return AgentResponse(text=text, provider=NOTES_HANDLER_NAME)
