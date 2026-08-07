import logging
from datetime import timedelta

from nova_agent.config.constants import (
    CAPTURE_CALLBACK_HANDLER_NAME,
    CAPTURE_CONFIRMATION_EXPIRED_MESSAGE,
    CAPTURE_EVENT_BUTTON_LABEL,
    CAPTURE_EVENT_FAILED_MESSAGE,
    CAPTURE_EVENT_SAVED_MESSAGE,
    CAPTURE_HANDLER_NAME,
    CAPTURE_NOTE_BUTTON_LABEL,
    CAPTURE_NOTE_FAILED_MESSAGE,
    CAPTURE_NOTE_SAVED_MESSAGE,
    CAPTURE_REQUEST_UNCLEAR_MESSAGE,
    CAPTURE_TASK_BUTTON_LABEL,
    CAPTURE_TASK_FAILED_MESSAGE,
    CAPTURE_TASK_SAVED_MESSAGE,
    DEFAULT_EVENT_DURATION_MINUTES,
)
from nova_agent.core.exceptions import NovaAgentError
from nova_agent.models.callback import CallbackAction, IncomingCallback, build_callback_data
from nova_agent.models.capture import CaptureCategory, CaptureDraft
from nova_agent.models.context import RequestContext
from nova_agent.models.message import IncomingMessage
from nova_agent.models.response import AgentResponse, ResponseButton
from nova_agent.services.calendar.service import CalendarService
from nova_agent.services.capture.parser import CaptureRequestParser
from nova_agent.services.capture.state import PendingCaptureStore
from nova_agent.services.notes.apple_notes import NotesService
from nova_agent.services.tasks.apple_reminders import RemindersService

logger = logging.getLogger(__name__)


class CaptureHandler:
    """Parses a universal-capture message and offers triage buttons.

    Shows the model's multilingual ``confirmation_text``. Destination is still
    chosen by the user via Note / Task / Event buttons (suggested category only
    orders those buttons). Persistence happens in ``CaptureCallbackHandler``.
    """

    def __init__(
        self,
        parser: CaptureRequestParser,
        pending_captures: PendingCaptureStore,
    ) -> None:
        self._parser = parser
        self._pending_captures = pending_captures

    async def handle(self, message: IncomingMessage, context: RequestContext) -> AgentResponse:
        logger.info(
            "capture_handler_started current_datetime=%s",
            context.current_datetime.isoformat(timespec="seconds"),
        )

        try:
            draft = await self._parser.parse(message=message, context=context)
        except NovaAgentError as exc:
            logger.exception("capture_handler_parse_failed")
            detail = str(exc).strip()
            return _reply(detail or CAPTURE_REQUEST_UNCLEAR_MESSAGE)

        pending = self._pending_captures.reserve(
            draft=draft,
            user_id=context.user_id,
            chat_id=context.chat_id,
        )
        logger.info(
            "capture_handler_draft_awaiting_triage category=%s",
            draft.suggested_category.value,
        )
        return AgentResponse(
            text=draft.confirmation_text,
            provider=CAPTURE_HANDLER_NAME,
            buttons=_triage_buttons(pending.token, draft.suggested_category),
        )


class CaptureCallbackHandler:
    """Applies the user's triage choice on a pending capture draft.

    Each action claims the token once (double-tap safe), then writes to the
    destination for that choice. A failed write does not restore the token —
    safer than risking a duplicate Note/Task/Event on retry of a flaky backend.
    """

    def __init__(
        self,
        pending_captures: PendingCaptureStore,
        notes_service: NotesService,
        reminders_service: RemindersService,
        calendar_service: CalendarService,
    ) -> None:
        self._pending_captures = pending_captures
        self._notes_service = notes_service
        self._reminders_service = reminders_service
        self._calendar_service = calendar_service

    async def handle(self, callback: IncomingCallback, context: RequestContext) -> AgentResponse:
        logger.info("capture_callback_started action=%s", callback.action.value)

        pending = self._pending_captures.claim(
            token=callback.token,
            user_id=callback.user_id,
            chat_id=callback.chat_id,
        )
        if pending is None:
            logger.info("capture_callback_draft_unavailable action=%s", callback.action.value)
            return _reply(
                CAPTURE_CONFIRMATION_EXPIRED_MESSAGE,
                CAPTURE_CALLBACK_HANDLER_NAME,
            )

        draft = pending.draft
        if callback.action is CallbackAction.CAPTURE_SAVE_NOTE:
            return await self._save_note(draft)
        if callback.action is CallbackAction.CAPTURE_SAVE_TASK:
            return await self._save_task(draft)
        if callback.action is CallbackAction.CAPTURE_SAVE_EVENT:
            return await self._save_event(draft, context)

        logger.warning("capture_callback_unexpected_action action=%s", callback.action.value)
        return _reply(
            CAPTURE_CONFIRMATION_EXPIRED_MESSAGE,
            CAPTURE_CALLBACK_HANDLER_NAME,
        )

    async def _save_note(self, draft: CaptureDraft) -> AgentResponse:
        saved = await self._notes_service.create_note(title=draft.summary)
        if not saved:
            logger.warning("capture_callback_note_save_failed")
            return _reply(CAPTURE_NOTE_FAILED_MESSAGE, CAPTURE_CALLBACK_HANDLER_NAME)

        logger.info("capture_callback_note_saved")
        return _reply(
            CAPTURE_NOTE_SAVED_MESSAGE.format(summary=draft.summary),
            CAPTURE_CALLBACK_HANDLER_NAME,
        )

    async def _save_task(self, draft: CaptureDraft) -> AgentResponse:
        saved = await self._reminders_service.create_reminder(
            title=draft.summary,
            due_date=draft.extracted_date,
        )
        if not saved:
            logger.warning("capture_callback_reminder_save_failed")
            return _reply(CAPTURE_TASK_FAILED_MESSAGE, CAPTURE_CALLBACK_HANDLER_NAME)

        logger.info("capture_callback_reminder_saved")
        return _reply(
            CAPTURE_TASK_SAVED_MESSAGE.format(summary=draft.summary),
            CAPTURE_CALLBACK_HANDLER_NAME,
        )

    async def _save_event(
        self,
        draft: CaptureDraft,
        context: RequestContext,
    ) -> AgentResponse:
        start = draft.extracted_date or context.current_datetime
        end = start + timedelta(minutes=DEFAULT_EVENT_DURATION_MINUTES)
        try:
            event = await self._calendar_service.create_event(
                summary=draft.summary,
                start_time=start,
                end_time=end,
            )
        except (NovaAgentError, ValueError):
            logger.exception("capture_callback_event_save_failed")
            return _reply(CAPTURE_EVENT_FAILED_MESSAGE, CAPTURE_CALLBACK_HANDLER_NAME)

        logger.info("capture_callback_event_saved event_id=%s", event.get("id"))
        return _reply(
            CAPTURE_EVENT_SAVED_MESSAGE.format(summary=draft.summary),
            CAPTURE_CALLBACK_HANDLER_NAME,
        )


def _reply(text: str, provider: str = CAPTURE_HANDLER_NAME) -> AgentResponse:
    return AgentResponse(text=text, provider=provider)


def _triage_buttons(token: str, category: CaptureCategory) -> tuple[ResponseButton, ...]:
    note = ResponseButton(
        label=CAPTURE_NOTE_BUTTON_LABEL,
        callback_data=build_callback_data(CallbackAction.CAPTURE_SAVE_NOTE, token),
    )
    task = ResponseButton(
        label=CAPTURE_TASK_BUTTON_LABEL,
        callback_data=build_callback_data(CallbackAction.CAPTURE_SAVE_TASK, token),
    )
    event = ResponseButton(
        label=CAPTURE_EVENT_BUTTON_LABEL,
        callback_data=build_callback_data(CallbackAction.CAPTURE_SAVE_EVENT, token),
    )
    if category is CaptureCategory.TASK:
        ordered = (task, note, event)
    elif category is CaptureCategory.EVENT:
        ordered = (event, note, task)
    elif category is CaptureCategory.NOTE:
        ordered = (note, task, event)
    else:
        ordered = (note, task, event)
    return ordered
