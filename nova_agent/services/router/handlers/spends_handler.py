import logging

from nova_agent.config.constants import (
    CAPTURE_REQUEST_UNCLEAR_MESSAGE,
    CAPTURE_SPEND_BUTTON_LABEL,
)
from nova_agent.core.exceptions import NovaAgentError
from nova_agent.models.callback import CallbackAction, build_callback_data
from nova_agent.models.context import RequestContext
from nova_agent.models.message import IncomingMessage
from nova_agent.models.response import AgentResponse, ResponseButton
from nova_agent.services.capture.handlers import format_capture_preview
from nova_agent.services.capture.state import PendingCaptureStore
from nova_agent.services.router.handlers._draft_bridge import spend_draft_to_capture
from nova_agent.services.router.parsers.spends_parser import SpendsParser

logger = logging.getLogger(__name__)

SPENDS_HANDLER_NAME = "spends-handler"


class SpendsHandler:
    """Parses spend messages and confirms before writing to Notion Spends."""

    def __init__(
        self,
        parser: SpendsParser,
        pending_captures: PendingCaptureStore,
    ) -> None:
        self._parser = parser
        self._pending_captures = pending_captures

    async def handle(self, message: IncomingMessage, context: RequestContext) -> AgentResponse:
        logger.info("⚙️ [Spends Handler] Analyzing spend request...")
        logger.debug("spends_handler_started user_text=%r", message.text)
        existing = self._pending_captures.find_active(message.user_id, message.chat_id)
        if existing is not None:
            logger.debug("spends_handler_reprompt_existing_pending")
            return AgentResponse(
                text=format_capture_preview(existing.draft),
                provider=SPENDS_HANDLER_NAME,
                buttons=_spend_buttons(existing.token),
            )

        try:
            spend_draft = await self._parser.parse(message=message, context=context)
        except NovaAgentError as exc:
            logger.exception(
                '❌ [Spends Handler] Failed to parse spend. user_text="%s"',
                message.text,
            )
            detail = str(exc).strip()
            return _reply(detail or CAPTURE_REQUEST_UNCLEAR_MESSAGE)

        capture_draft = spend_draft_to_capture(spend_draft)
        pending = self._pending_captures.reserve(
            draft=capture_draft,
            user_id=context.user_id,
            chat_id=context.chat_id,
        )
        logger.info("⏳ [Spends Handler] Spend draft ready — awaiting user confirmation.")
        logger.debug("spends_handler_draft_awaiting_confirmation token=%s", pending.token)
        return AgentResponse(
            text=format_capture_preview(capture_draft),
            provider=SPENDS_HANDLER_NAME,
            buttons=_spend_buttons(pending.token),
        )


def _spend_buttons(token: str) -> tuple[ResponseButton, ...]:
    return (
        ResponseButton(
            label=CAPTURE_SPEND_BUTTON_LABEL,
            callback_data=build_callback_data(CallbackAction.CAPTURE_SAVE_NOTE, token),
        ),
    )


def _reply(text: str) -> AgentResponse:
    return AgentResponse(text=text, provider=SPENDS_HANDLER_NAME)
