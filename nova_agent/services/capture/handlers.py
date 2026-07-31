import logging
from datetime import datetime, timedelta, timezone, tzinfo
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from nova_agent.config.constants import (
    CAPTURE_CALLBACK_HANDLER_NAME,
    CAPTURE_CONFIRMATION_EXPIRED_MESSAGE,
    CAPTURE_DATE_FOUND_LABEL,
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
    CAPTURE_TRIAGE_PROMPT,
    DEFAULT_EVENT_DURATION_MINUTES,
)
from nova_agent.core.exceptions import NovaAgentError
from nova_agent.models.callback import CallbackAction, IncomingCallback, build_callback_data
from nova_agent.models.capture import CaptureDraft
from nova_agent.models.context import RequestContext
from nova_agent.models.message import IncomingMessage
from nova_agent.models.response import AgentResponse, ResponseButton
from nova_agent.services.calendar.service import CalendarService
from nova_agent.services.capture.parser import CaptureRequestParser
from nova_agent.services.capture.state import PendingCaptureStore
from nova_agent.services.notes.apple_notes import NotesService
from nova_agent.services.tasks.google_tasks import TasksService

logger = logging.getLogger(__name__)

_DATE_FORMAT = "%a %d %b %Y"
_TIME_FORMAT = "%H:%M"


class CaptureHandler:
    """Parses a universal-capture message and offers triage buttons.

    Never persists anything on this path: Note / Task / Event choices are
    resolved in ``CaptureCallbackHandler``.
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
        logger.info("capture_handler_draft_awaiting_triage")
        return AgentResponse(
            text=_render_triage_card(draft, user_tz=_user_tz(context)),
            provider=CAPTURE_HANDLER_NAME,
            buttons=(
                ResponseButton(
                    label=CAPTURE_NOTE_BUTTON_LABEL,
                    callback_data=build_callback_data(
                        CallbackAction.CAPTURE_SAVE_NOTE, pending.token
                    ),
                ),
                ResponseButton(
                    label=CAPTURE_TASK_BUTTON_LABEL,
                    callback_data=build_callback_data(
                        CallbackAction.CAPTURE_SAVE_TASK, pending.token
                    ),
                ),
                ResponseButton(
                    label=CAPTURE_EVENT_BUTTON_LABEL,
                    callback_data=build_callback_data(
                        CallbackAction.CAPTURE_SAVE_EVENT, pending.token
                    ),
                ),
            ),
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
        tasks_service: TasksService,
        calendar_service: CalendarService,
    ) -> None:
        self._pending_captures = pending_captures
        self._notes_service = notes_service
        self._tasks_service = tasks_service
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
        saved = await self._tasks_service.create_task(
            title=draft.summary,
            due_date=draft.extracted_date,
        )
        if not saved:
            logger.warning("capture_callback_task_save_failed")
            return _reply(CAPTURE_TASK_FAILED_MESSAGE, CAPTURE_CALLBACK_HANDLER_NAME)

        logger.info("capture_callback_task_saved")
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


def _render_triage_card(draft: CaptureDraft, user_tz: tzinfo | None) -> str:
    lines = [draft.summary]
    if draft.extracted_date is not None:
        lines.append(
            CAPTURE_DATE_FOUND_LABEL.format(
                when=_render_datetime(draft.extracted_date, user_tz=user_tz)
            )
        )
    lines.append(CAPTURE_TRIAGE_PROMPT)
    return "\n".join(lines)


def _render_datetime(value: datetime, user_tz: tzinfo | None) -> str:
    local = _to_local(value, user_tz)
    if local.hour == 0 and local.minute == 0 and local.second == 0 and local.microsecond == 0:
        return f"{local.strftime(_DATE_FORMAT)} ({_zone_label(local)})"
    return (
        f"{local.strftime(_DATE_FORMAT)}, {local.strftime(_TIME_FORMAT)}"
        f" ({_zone_label(local)})"
    )


def _user_tz(context: RequestContext) -> tzinfo:
    try:
        return ZoneInfo(context.timezone)
    except (ZoneInfoNotFoundError, ValueError):
        return context.current_datetime.tzinfo or timezone.utc


def _to_local(value: datetime, user_tz: tzinfo | None) -> datetime:
    if user_tz is None:
        return value
    return value.astimezone(user_tz)


def _zone_label(value: datetime) -> str:
    return value.tzname() or value.strftime("%z")
