import logging
import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from nova_agent.config.constants import (
    CALENDAR_WORKING_HOURS_END,
    CALENDAR_WORKING_HOURS_START,
    CAPTURE_CALLBACK_HANDLER_NAME,
    CAPTURE_CONFIRMATION_EXPIRED_MESSAGE,
    CAPTURE_EVENT_BUTTON_LABEL,
    CAPTURE_EVENT_FAILED_MESSAGE,
    CAPTURE_EVENT_SAVED_MESSAGE,
    CAPTURE_HANDLER_NAME,
    CAPTURE_NOTE_BUTTON_LABEL,
    CAPTURE_NOTE_FAILED_MESSAGE,
    CAPTURE_SPEND_BUTTON_LABEL,
    CAPTURE_NOTE_SCHEMA_FAILED_MESSAGE,
    CAPTURE_NOTE_SAVED_MESSAGE,
    CAPTURE_PREVIEW_DATE_LABEL,
    CAPTURE_REQUEST_UNCLEAR_MESSAGE,
    CAPTURE_TASK_BUTTON_LABEL,
    CAPTURE_TASK_FAILED_MESSAGE,
    CAPTURE_TASK_SAVED_MESSAGE,
    DEFAULT_EVENT_DURATION_MINUTES,
)
from nova_agent.core.exceptions import NovaAgentError, NotionSchemaMismatchError
from nova_agent.models.callback import CallbackAction, IncomingCallback, build_callback_data
from nova_agent.models.calendar import TimeWindow
from nova_agent.models.capture import CaptureCategory, CaptureDraft, NotionCategory
from nova_agent.models.context import RequestContext
from nova_agent.models.message import IncomingMessage
from nova_agent.models.response import AgentResponse, ResponseButton
from nova_agent.services.calendar.service import CalendarService
from nova_agent.services.capture.parser import CaptureRequestParser
from nova_agent.services.capture.state import PendingCaptureStore
from nova_agent.services.notes.base import BaseNotesService
from nova_agent.services.notes.notion import notion_category_label
from nova_agent.services.tasks.base import BaseTasksService

logger = logging.getLogger(__name__)

_AFFIRMATIVE_RE = re.compile(
    r"^\s*(yes|yeah|yep|ok|okay|sure|da|давай|ага|угу|confirm|go ahead|"
    r"please|save it|do it|сохрани|сохранить|запиши)\b",
    re.IGNORECASE,
)
_CALENDAR_DESTINATION_RE = re.compile(
    r"(?:"
    r"calendar|"
    r"календар\w*|"
    r"in calendar|в календар\w*|to calendar|на календар\w*|"
    r"as event|как событ\w*|"
    r"событ\w*.{0,20}календар\w*|календар\w*.{0,20}событ\w*|"
    r"сохран\w*.{0,30}(?:событ\w*|календар\w*|встреч\w*|митинг\w*|events?|calendar)"
    r")",
    re.IGNORECASE,
)


class CaptureFollowupHandler:
    """Routes voice/text confirmations to a pending capture draft.

    Without this, a spoken "yes" is transcribed and parsed as a brand-new capture,
    overwriting the original meeting/expense the user already confirmed.
    """

    def __init__(
        self,
        pending_captures: PendingCaptureStore,
        callback_handler: "CaptureCallbackHandler",
    ) -> None:
        self._pending_captures = pending_captures
        self._callback_handler = callback_handler

    async def try_handle(
        self,
        message: IncomingMessage,
        context: RequestContext,
    ) -> AgentResponse | None:
        pending = self._pending_captures.find_active(message.user_id, message.chat_id)
        if pending is None:
            return None

        action = infer_capture_followup_action(message.text, pending.draft)
        if action is not None:
            logger.debug("capture_followup_routed action=%s", action.value)
            return await self._callback_handler.handle(
                IncomingCallback(
                    user_id=message.user_id,
                    chat_id=message.chat_id,
                    action=action,
                    token=pending.token,
                ),
                context,
            )

        # Never fall through to a fresh capture while a draft is pending — that
        # would discard the original summary/date and re-parse the triage reply.
        logger.debug("capture_followup_reprompt_buttons")
        return AgentResponse(
            text=format_capture_preview(pending.draft),
            provider=CAPTURE_HANDLER_NAME,
            buttons=_capture_buttons(pending.token, pending.draft),
        )


class CaptureHandler:
    """Parses a universal-capture message and offers triage buttons.

    Shows a short preview (summary and date when known). Destination is chosen
    via Note / Task / Event buttons. Persistence happens in ``CaptureCallbackHandler``.
    """

    def __init__(
        self,
        parser: CaptureRequestParser,
        pending_captures: PendingCaptureStore,
    ) -> None:
        self._parser = parser
        self._pending_captures = pending_captures

    async def handle(self, message: IncomingMessage, context: RequestContext) -> AgentResponse:
        logger.info("⚙️ [Capture Handler] Analyzing task/reminder request...")
        logger.debug(
            "capture_handler_started current_datetime=%s user_text=%r",
            context.current_datetime.isoformat(timespec="seconds"),
            message.text,
        )

        existing = self._pending_captures.find_active(message.user_id, message.chat_id)
        if existing is not None:
            logger.debug("capture_handler_reprompt_existing_pending")
            return AgentResponse(
                text=format_capture_preview(existing.draft),
                provider=CAPTURE_HANDLER_NAME,
                buttons=_capture_buttons(existing.token, existing.draft),
            )

        try:
            draft = await self._parser.parse(message=message, context=context)
        except NovaAgentError as exc:
            logger.exception(
                '❌ [Capture Handler] Failed to parse request. user_text="%s"',
                message.text,
            )
            detail = str(exc).strip()
            return _reply(detail or CAPTURE_REQUEST_UNCLEAR_MESSAGE)

        pending = self._pending_captures.reserve(
            draft=draft,
            user_id=context.user_id,
            chat_id=context.chat_id,
        )
        if draft.notion_category is NotionCategory.SPENDS:
            logger.info("⏳ [Capture Handler] Spend draft ready — awaiting confirmation.")
            logger.debug("capture_handler_draft_awaiting_spend_confirmation")
            buttons = _spend_buttons(pending.token)
        else:
            logger.info(
                "⏳ [Capture Handler] Draft ready — awaiting triage (suggested: %s).",
                draft.suggested_category.value,
            )
            logger.debug(
                "capture_handler_draft_awaiting_triage category=%s",
                draft.suggested_category.value,
            )
            buttons = _triage_buttons(pending.token, draft.suggested_category)
        return AgentResponse(
            text=format_capture_preview(draft),
            provider=CAPTURE_HANDLER_NAME,
            buttons=buttons,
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
        notes_service: BaseNotesService,
        tasks_service: BaseTasksService,
        calendar_service: CalendarService,
    ) -> None:
        self._pending_captures = pending_captures
        self._notes_service = notes_service
        self._tasks_service = tasks_service
        self._calendar_service = calendar_service

    async def handle(self, callback: IncomingCallback, context: RequestContext) -> AgentResponse:
        logger.debug("capture_callback_started action=%s", callback.action.value)

        pending = self._pending_captures.claim(
            token=callback.token,
            user_id=callback.user_id,
            chat_id=callback.chat_id,
        )
        if pending is None:
            logger.debug("capture_callback_draft_unavailable action=%s", callback.action.value)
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
        create_kwargs: dict[str, object] = {}
        if draft.notion_category is NotionCategory.SPENDS:
            create_kwargs = {
                "place": draft.place,
                "expense_type": draft.expense_type,
                "amount": draft.amount,
                "currency": draft.currency,
                "spend_date": draft.extracted_date,
                "note": draft.note,
            }

        try:
            saved = await self._notes_service.create_note(
                title=draft.summary,
                category=draft.notion_category.value,
                **create_kwargs,
            )
        except NotionSchemaMismatchError:
            logger.warning("capture_callback_note_schema_mismatch notion_category=spends")
            return _reply(CAPTURE_NOTE_SCHEMA_FAILED_MESSAGE, CAPTURE_CALLBACK_HANDLER_NAME)
        if not saved:
            logger.warning("capture_callback_note_save_failed")
            return _reply(CAPTURE_NOTE_FAILED_MESSAGE, CAPTURE_CALLBACK_HANDLER_NAME)

        display_summary = draft.summary
        if draft.notion_category is NotionCategory.SPENDS and draft.place:
            display_summary = draft.place
        logger.info(
            "✅ [Success] Saved to Notion (%s): %s.",
            notion_category_label(draft.notion_category.value),
            display_summary,
        )
        logger.debug("capture_callback_note_saved notion_category=%s", draft.notion_category.value)
        return _reply(
            CAPTURE_NOTE_SAVED_MESSAGE.format(
                summary=display_summary,
                category_label=notion_category_label(draft.notion_category.value),
            ),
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

        logger.info("✅ [Success] Task saved: %s.", draft.summary)
        logger.debug("capture_callback_task_saved")
        return _reply(
            CAPTURE_TASK_SAVED_MESSAGE.format(summary=draft.summary),
            CAPTURE_CALLBACK_HANDLER_NAME,
        )

    async def _save_event(
        self,
        draft: CaptureDraft,
        context: RequestContext,
    ) -> AgentResponse:
        try:
            start = await self._resolve_capture_event_start(draft, context)
        except NovaAgentError:
            logger.exception("capture_callback_event_slot_lookup_failed")
            return _reply(CAPTURE_EVENT_FAILED_MESSAGE, CAPTURE_CALLBACK_HANDLER_NAME)

        end = start + timedelta(minutes=DEFAULT_EVENT_DURATION_MINUTES)
        try:
            event = await self._calendar_service.create_event(
                summary=draft.summary,
                start_time=start,
                end_time=end,
            )
        except (NovaAgentError, ValueError):
            logger.exception(
                "❌ [Capture Handler] Event save failed. summary=%r extracted_date=%s",
                draft.summary,
                draft.extracted_date,
            )
            return _reply(CAPTURE_EVENT_FAILED_MESSAGE, CAPTURE_CALLBACK_HANDLER_NAME)

        logger.info(
            "✅ [Success] Calendar event saved via capture. Summary: %s. Event ID: %s.",
            draft.summary,
            event.get("id"),
        )
        logger.debug("capture_callback_event_saved event_id=%s", event.get("id"))
        return _reply(
            CAPTURE_EVENT_SAVED_MESSAGE.format(summary=draft.summary),
            CAPTURE_CALLBACK_HANDLER_NAME,
        )

    async def _resolve_capture_event_start(
        self,
        draft: CaptureDraft,
        context: RequestContext,
    ) -> datetime:
        """Book date-only captures at the first free working-hours slot on that day."""
        user_tz = _user_timezone(context)
        if draft.extracted_date is None:
            return await self._calendar_service.find_next_available_slot(
                context.current_datetime.astimezone(user_tz),
                DEFAULT_EVENT_DURATION_MINUTES,
            )

        local = draft.extracted_date.astimezone(user_tz)
        if not _looks_like_date_only_event_time(local):
            return draft.extracted_date

        day_open = local.replace(
            hour=CALENDAR_WORKING_HOURS_START,
            minute=0,
            second=0,
            microsecond=0,
        )
        day_close = local.replace(
            hour=CALENDAR_WORKING_HOURS_END,
            minute=0,
            second=0,
            microsecond=0,
        )
        slots = await self._calendar_service.find_available_slots(
            after=day_open - timedelta(seconds=1),
            duration_minutes=DEFAULT_EVENT_DURATION_MINUTES,
            limit=1,
            search_days=1,
            skip_immediate=False,
            working_hours_only=True,
        )
        for slot in slots:
            if slot.start.date() == local.date() and slot.start < day_close:
                return slot.start
        return day_open


def _reply(text: str, provider: str = CAPTURE_HANDLER_NAME) -> AgentResponse:
    return AgentResponse(text=text, provider=provider)


def _spend_buttons(token: str) -> tuple[ResponseButton, ...]:
    return (
        ResponseButton(
            label=CAPTURE_SPEND_BUTTON_LABEL,
            callback_data=build_callback_data(CallbackAction.CAPTURE_SAVE_NOTE, token),
        ),
    )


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


def _capture_buttons(token: str, draft: CaptureDraft) -> tuple[ResponseButton, ...]:
    if draft.notion_category is NotionCategory.SPENDS:
        return _spend_buttons(token)
    return _triage_buttons(token, draft.suggested_category)


def format_capture_preview(draft: CaptureDraft) -> str:
    """Short preview shown above triage buttons — summary and date only, no questions."""
    lines = [draft.summary]
    if draft.notion_category is NotionCategory.SPENDS and draft.amount is not None:
        currency = draft.currency or "EUR"
        place = f" @ {draft.place}" if draft.place else ""
        lines[0] = f"{draft.amount:g} {currency}{place}"
    if draft.extracted_date is not None:
        when = draft.extracted_date.strftime("%d %b %Y, %H:%M")
        lines.append(CAPTURE_PREVIEW_DATE_LABEL.format(when=when))
    return "\n".join(lines)


def infer_capture_followup_action(text: str, draft: CaptureDraft) -> CallbackAction | None:
    lowered = text.strip().casefold()
    if not lowered:
        return None

    if draft.notion_category is NotionCategory.SPENDS:
        if _looks_like_affirmative(lowered) or "spend" in lowered:
            return CallbackAction.CAPTURE_SAVE_NOTE
        return None

    if _CALENDAR_DESTINATION_RE.search(lowered) or re.search(
        r"\b(events?|meetings?|appointments?|митинг\w*)\b|(?:событ|встреч)\w*",
        lowered,
    ):
        return CallbackAction.CAPTURE_SAVE_EVENT
    if re.search(r"\b(note|notes|заметк|нотатк)\b", lowered):
        return CallbackAction.CAPTURE_SAVE_NOTE
    if re.search(r"\b(reminder|reminders|task|todo|напомин|задач|нагадуван)\b", lowered):
        return CallbackAction.CAPTURE_SAVE_TASK

    if not _looks_like_affirmative(lowered):
        return None

    if draft.suggested_category is CaptureCategory.EVENT:
        return CallbackAction.CAPTURE_SAVE_EVENT
    if draft.suggested_category is CaptureCategory.TASK:
        return CallbackAction.CAPTURE_SAVE_TASK
    if draft.suggested_category is CaptureCategory.NOTE:
        return CallbackAction.CAPTURE_SAVE_NOTE

    summary_lower = draft.summary.casefold()
    if any(marker in summary_lower for marker in ("meeting", "митинг", "встреч", "appointment", "событ")):
        return CallbackAction.CAPTURE_SAVE_EVENT
    if any(marker in summary_lower for marker in ("remind", "напомин")):
        return CallbackAction.CAPTURE_SAVE_TASK
    return None


def _looks_like_affirmative(lowered: str) -> bool:
    return _AFFIRMATIVE_RE.search(lowered) is not None


def _looks_like_date_only_event_time(local: datetime) -> bool:
    return (
        local.minute == 0
        and local.second == 0
        and local.microsecond == 0
        and local.hour in (0, CALENDAR_WORKING_HOURS_START, 12)
    )


def _user_timezone(context: RequestContext) -> ZoneInfo:
    try:
        return ZoneInfo(context.timezone)
    except (ZoneInfoNotFoundError, ValueError):
        tzinfo = context.current_datetime.tzinfo
        if isinstance(tzinfo, ZoneInfo):
            return tzinfo
        return ZoneInfo("UTC")
