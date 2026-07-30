import logging
from datetime import datetime, timezone, tzinfo
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from nova_agent.config.constants import (
    CALENDAR_AGENDA_CLEAR_MESSAGE,
    CALENDAR_AGENDA_HEADER,
    CALENDAR_ALTERNATIVES_PROMPT,
    CALENDAR_APPROVE_BUTTON_LABEL,
    CALENDAR_BOOK_ANYWAY_BUTTON_LABEL,
    CALENDAR_CALLBACK_HANDLER_NAME,
    CALENDAR_CONFIRMATION_EXPIRED_MESSAGE,
    CALENDAR_CONFLICT_DECLINE_BUTTON_LABEL,
    CALENDAR_DECLINE_BUTTON_LABEL,
    CALENDAR_EVENT_CANCELLED_MESSAGE,
    CALENDAR_EVENT_CREATE_FAILED_MESSAGE,
    CALENDAR_EVENT_CREATED_AT_MESSAGE,
    CALENDAR_EVENT_CREATED_MESSAGE,
    CALENDAR_FIND_ALTERNATIVES_BUTTON_LABEL,
    CALENDAR_HANDLER_NAME,
    CALENDAR_NO_ALTERNATIVES_MESSAGE,
    CALENDAR_NO_SLOTS_MESSAGE,
    CALENDAR_REQUEST_UNCLEAR_MESSAGE,
    CALENDAR_SELECT_ALT_BUTTON_LABEL,
    CALENDAR_SLOTS_HEADER,
    CALENDAR_UNAVAILABLE_MESSAGE,
)
from nova_agent.core.exceptions import NovaAgentError
from nova_agent.models.calendar import CalendarAction, EventDraft, TimeWindow
from nova_agent.models.callback import CallbackAction, IncomingCallback, build_callback_data
from nova_agent.models.context import RequestContext
from nova_agent.models.message import IncomingMessage
from nova_agent.models.response import AgentResponse, ResponseButton
from nova_agent.services.calendar.parser import CalendarRequestParser
from nova_agent.services.calendar.service import CalendarService
from nova_agent.services.calendar.state import PendingEventStore

logger = logging.getLogger(__name__)

_DATE_FORMAT = "%a %d %b %Y"
_TIME_FORMAT = "%H:%M"


class CalendarHandler:
    """Answers calendar intents, and never writes to the calendar on its own.

    A booking request produces a draft plus confirmation buttons: the model
    resolved the date, but only the user can confirm it. Writes happen in
    ``CalendarCallbackHandler`` after that confirmation. A busy slot offers
    overlap / find-alternatives / decline instead of a blind approve.
    """

    def __init__(
        self,
        parser: CalendarRequestParser,
        calendar_service: CalendarService,
        pending_events: PendingEventStore,
    ) -> None:
        self._parser = parser
        self._calendar_service = calendar_service
        self._pending_events = pending_events

    async def handle(self, message: IncomingMessage, context: RequestContext) -> AgentResponse:
        logger.info(
            "calendar_handler_started current_datetime=%s",
            context.current_datetime.isoformat(timespec="seconds"),
        )

        try:
            request = await self._parser.parse(message=message, context=context)
        except NovaAgentError:
            logger.exception("calendar_handler_parse_failed")
            return _reply(CALENDAR_REQUEST_UNCLEAR_MESSAGE)

        if request.action is CalendarAction.CREATE_EVENT and request.draft is not None:
            return await self._propose_event(request.draft, context)
        if request.action is CalendarAction.CHECK_AVAILABILITY and request.window is not None:
            return await self._report_availability(request.window, context)
        if request.action is CalendarAction.LIST_EVENTS and request.window is not None:
            return await self._report_agenda(request.window, context)
        if request.action is CalendarAction.FIND_SLOTS and request.window is not None:
            return await self._suggest_slots(request.window, context)

        logger.info("calendar_handler_unsupported_request")
        return _reply(request.clarification or CALENDAR_REQUEST_UNCLEAR_MESSAGE)

    async def _propose_event(self, draft: EventDraft, context: RequestContext) -> AgentResponse:
        try:
            is_free = await self._calendar_service.check_availability(
                start_time=draft.window.start,
                end_time=draft.window.end,
            )
        except NovaAgentError:
            logger.exception("calendar_handler_availability_check_failed")
            return _reply(CALENDAR_UNAVAILABLE_MESSAGE)

        if is_free:
            return self._propose_free_slot(draft, context)

        return self._propose_conflict_resolution(draft, context)

    def _propose_free_slot(self, draft: EventDraft, context: RequestContext) -> AgentResponse:
        pending = self._pending_events.reserve(
            draft=draft,
            user_id=context.user_id,
            chat_id=context.chat_id,
        )
        logger.info("calendar_handler_draft_awaiting_confirmation is_free=True")
        return AgentResponse(
            text=_render_draft(draft, is_free=True, user_tz=_user_tz(context)),
            provider=CALENDAR_HANDLER_NAME,
            buttons=(
                ResponseButton(
                    label=CALENDAR_APPROVE_BUTTON_LABEL,
                    callback_data=build_callback_data(
                        CallbackAction.CALENDAR_APPROVE, pending.token
                    ),
                ),
                ResponseButton(
                    label=CALENDAR_DECLINE_BUTTON_LABEL,
                    callback_data=build_callback_data(
                        CallbackAction.CALENDAR_DECLINE, pending.token
                    ),
                ),
            ),
        )

    def _propose_conflict_resolution(
        self,
        draft: EventDraft,
        context: RequestContext,
    ) -> AgentResponse:
        pending = self._pending_events.reserve(
            draft=draft,
            user_id=context.user_id,
            chat_id=context.chat_id,
        )
        logger.info("calendar_handler_draft_awaiting_conflict_resolution")
        return AgentResponse(
            text=_render_draft(draft, is_free=False, user_tz=_user_tz(context)),
            provider=CALENDAR_HANDLER_NAME,
            buttons=(
                ResponseButton(
                    label=CALENDAR_BOOK_ANYWAY_BUTTON_LABEL,
                    callback_data=build_callback_data(
                        CallbackAction.CALENDAR_APPROVE_OVERLAP, pending.token
                    ),
                ),
                ResponseButton(
                    label=CALENDAR_FIND_ALTERNATIVES_BUTTON_LABEL,
                    callback_data=build_callback_data(
                        CallbackAction.CALENDAR_FIND_ALTERNATIVES, pending.token
                    ),
                ),
                ResponseButton(
                    label=CALENDAR_CONFLICT_DECLINE_BUTTON_LABEL,
                    callback_data=build_callback_data(
                        CallbackAction.CALENDAR_DECLINE, pending.token
                    ),
                ),
            ),
        )

    async def _report_availability(
        self,
        window: TimeWindow,
        context: RequestContext,
    ) -> AgentResponse:
        try:
            is_free = await self._calendar_service.check_availability(
                start_time=window.start,
                end_time=window.end,
            )
        except NovaAgentError:
            logger.exception("calendar_handler_availability_report_failed")
            return _reply(CALENDAR_UNAVAILABLE_MESSAGE)

        logger.info("calendar_handler_availability_reported is_free=%s", is_free)
        state = "free" if is_free else "already busy"
        when = _render_window(window, user_tz=_user_tz(context))
        return _reply(f"You are {state} on {when}.")

    async def _report_agenda(
        self,
        window: TimeWindow,
        context: RequestContext,
    ) -> AgentResponse:
        try:
            events = await self._calendar_service.list_events(
                start_time=window.start,
                end_time=window.end,
            )
        except NovaAgentError:
            logger.exception("calendar_handler_agenda_list_failed")
            return _reply(CALENDAR_UNAVAILABLE_MESSAGE)

        if not events:
            logger.info("calendar_handler_agenda_clear")
            return _reply(CALENDAR_AGENDA_CLEAR_MESSAGE)

        logger.info("calendar_handler_agenda_reported count=%s", len(events))
        return _reply(_render_agenda(events, user_tz=_user_tz(context)))

    async def _suggest_slots(
        self,
        window: TimeWindow,
        context: RequestContext,
    ) -> AgentResponse:
        duration_minutes = max(1, int(window.duration.total_seconds() // 60))
        try:
            slots = await self._calendar_service.find_available_slots(
                after=window.start,
                duration_minutes=duration_minutes,
                working_hours_only=True,
            )
        except NovaAgentError:
            logger.exception("calendar_handler_slot_search_failed")
            return _reply(CALENDAR_UNAVAILABLE_MESSAGE)

        if not slots:
            logger.info("calendar_handler_no_working_hour_slots")
            return _reply(CALENDAR_NO_SLOTS_MESSAGE)

        logger.info("calendar_handler_slots_suggested count=%s", len(slots))
        return _reply(_render_slots(slots, user_tz=_user_tz(context)))


class CalendarCallbackHandler:
    """Applies the user's verdict on a pending event draft.

    Find-alternatives peeks without consuming the token so the user can still
    overlap or decline. Approve, overlap, select-alt and decline claim the token
    so a double tap cannot create two events.
    """

    def __init__(
        self,
        calendar_service: CalendarService,
        pending_events: PendingEventStore,
    ) -> None:
        self._calendar_service = calendar_service
        self._pending_events = pending_events

    async def handle(self, callback: IncomingCallback, context: RequestContext) -> AgentResponse:
        user_tz = _user_tz(context)
        logger.info("calendar_callback_started action=%s", callback.action.value)

        if callback.action is CallbackAction.CALENDAR_FIND_ALTERNATIVES:
            return await self._offer_alternatives(callback, user_tz=user_tz)

        pending = self._pending_events.claim(
            token=callback.token,
            user_id=callback.user_id,
            chat_id=callback.chat_id,
        )
        if pending is None:
            logger.info("calendar_callback_draft_unavailable action=%s", callback.action.value)
            return _reply(CALENDAR_CONFIRMATION_EXPIRED_MESSAGE, CALENDAR_CALLBACK_HANDLER_NAME)

        if callback.action is CallbackAction.CALENDAR_DECLINE:
            logger.info("calendar_callback_declined")
            return _reply(CALENDAR_EVENT_CANCELLED_MESSAGE, CALENDAR_CALLBACK_HANDLER_NAME)

        draft = pending.draft
        if callback.action is CallbackAction.CALENDAR_SELECT_ALT:
            selected = _draft_for_selected_alternative(
                pending.alternative_slots, callback.option, draft
            )
            if selected is None:
                logger.warning(
                    "calendar_callback_invalid_alternative option=%s",
                    callback.option,
                )
                return _reply(CALENDAR_EVENT_CREATE_FAILED_MESSAGE, CALENDAR_CALLBACK_HANDLER_NAME)
            draft = selected

        try:
            event = await self._calendar_service.create_event(
                summary=draft.summary,
                start_time=draft.window.start,
                end_time=draft.window.end,
                description=draft.description,
            )
        except (NovaAgentError, ValueError):
            # The draft is already consumed; the user retries by restating it, which
            # is safer than leaving a token that might double-book on a retry.
            logger.exception("calendar_callback_event_creation_failed")
            return _reply(CALENDAR_EVENT_CREATE_FAILED_MESSAGE, CALENDAR_CALLBACK_HANDLER_NAME)

        logger.info("calendar_callback_event_created event_id=%s", event.get("id"))
        if callback.action is CallbackAction.CALENDAR_SELECT_ALT:
            return _reply(
                CALENDAR_EVENT_CREATED_AT_MESSAGE.format(
                    when=_render_window(draft.window, user_tz=user_tz)
                ),
                CALENDAR_CALLBACK_HANDLER_NAME,
            )
        return _reply(CALENDAR_EVENT_CREATED_MESSAGE, CALENDAR_CALLBACK_HANDLER_NAME)

    async def _offer_alternatives(
        self,
        callback: IncomingCallback,
        *,
        user_tz: tzinfo | None,
    ) -> AgentResponse:
        pending = self._pending_events.peek(
            token=callback.token,
            user_id=callback.user_id,
            chat_id=callback.chat_id,
        )
        if pending is None:
            return _reply(CALENDAR_CONFIRMATION_EXPIRED_MESSAGE, CALENDAR_CALLBACK_HANDLER_NAME)

        duration_minutes = max(1, int(pending.draft.window.duration.total_seconds() // 60))
        try:
            slots = await self._calendar_service.find_available_slots(
                after=pending.draft.window.start,
                duration_minutes=duration_minutes,
            )
        except NovaAgentError:
            logger.exception("calendar_callback_alternatives_search_failed")
            return AgentResponse(
                text=CALENDAR_NO_ALTERNATIVES_MESSAGE,
                provider=CALENDAR_CALLBACK_HANDLER_NAME,
                buttons=_conflict_buttons(pending.token),
            )

        if not slots:
            logger.info("calendar_callback_no_alternatives_found")
            return AgentResponse(
                text=CALENDAR_NO_ALTERNATIVES_MESSAGE,
                provider=CALENDAR_CALLBACK_HANDLER_NAME,
                buttons=_conflict_buttons(pending.token),
            )

        updated = self._pending_events.set_alternative_slots(
            token=callback.token,
            user_id=callback.user_id,
            chat_id=callback.chat_id,
            slots=slots,
        )
        if updated is None:
            return _reply(CALENDAR_CONFIRMATION_EXPIRED_MESSAGE, CALENDAR_CALLBACK_HANDLER_NAME)

        buttons = [
            ResponseButton(
                label=CALENDAR_SELECT_ALT_BUTTON_LABEL.format(
                    time=_format_slot_label(slot.start, user_tz=user_tz)
                ),
                callback_data=build_callback_data(
                    CallbackAction.CALENDAR_SELECT_ALT,
                    updated.token,
                    index=index,
                ),
            )
            for index, slot in enumerate(slots)
        ]
        buttons.append(
            ResponseButton(
                label=CALENDAR_CONFLICT_DECLINE_BUTTON_LABEL,
                callback_data=build_callback_data(
                    CallbackAction.CALENDAR_DECLINE, updated.token
                ),
            )
        )
        logger.info("calendar_callback_alternatives_offered count=%s", len(slots))
        return AgentResponse(
            text=CALENDAR_ALTERNATIVES_PROMPT,
            provider=CALENDAR_CALLBACK_HANDLER_NAME,
            buttons=tuple(buttons),
        )


def _conflict_buttons(token: str) -> tuple[ResponseButton, ...]:
    return (
        ResponseButton(
            label=CALENDAR_BOOK_ANYWAY_BUTTON_LABEL,
            callback_data=build_callback_data(CallbackAction.CALENDAR_APPROVE_OVERLAP, token),
        ),
        ResponseButton(
            label=CALENDAR_CONFLICT_DECLINE_BUTTON_LABEL,
            callback_data=build_callback_data(CallbackAction.CALENDAR_DECLINE, token),
        ),
    )


def _draft_for_selected_alternative(
    slots: list[TimeWindow] | None,
    option: int | None,
    draft: EventDraft,
) -> EventDraft | None:
    if slots is None or option is None or option < 0 or option >= len(slots):
        return None
    return draft.model_copy(update={"window": slots[option]})


def _reply(text: str, provider: str = CALENDAR_HANDLER_NAME) -> AgentResponse:
    return AgentResponse(text=text, provider=provider)


def _user_tz(context: RequestContext) -> tzinfo:
    """Resolve the session IANA zone for display; never trust a bare UTC default silently."""
    try:
        return ZoneInfo(context.timezone)
    except (ZoneInfoNotFoundError, ValueError):
        return context.current_datetime.tzinfo or timezone.utc


def _render_draft(
    draft: EventDraft,
    is_free: bool,
    user_tz: tzinfo | None,
) -> str:
    """Render the confirmation card as plain text.

    No markup is used on purpose: the summary comes from a language model working
    on user input, and plain text cannot be broken by stray formatting characters.
    """
    lines = [
        "Please confirm this event:",
        "",
        f"Title: {draft.summary}",
        f"When: {_render_window(draft.window, user_tz=user_tz)}",
    ]
    if draft.description:
        lines.append(f"Details: {draft.description}")
    lines.append("")
    if is_free:
        lines.append("That slot looks free.")
    else:
        lines.append(
            "That slot overlaps an existing event on your calendar. "
            "Book anyway, find free alternatives, or decline."
        )
    return "\n".join(lines)


def _render_window(window: TimeWindow, user_tz: tzinfo | None) -> str:
    """Describe a window in the user's local timezone, collapsing same-day ranges.

    Conversion happens only for display; ``window`` itself is left untouched.
    """
    start = _to_local(window.start, user_tz)
    end = _to_local(window.end, user_tz)
    if start.date() == end.date():
        return (
            f"{_format_date(start)}, {start.strftime(_TIME_FORMAT)}"
            f"-{end.strftime(_TIME_FORMAT)} ({_zone_label(start)})"
        )
    return (
        f"{_format_date(start)} {start.strftime(_TIME_FORMAT)}"
        f" - {_format_date(end)} {end.strftime(_TIME_FORMAT)} ({_zone_label(start)})"
    )


def _render_agenda(events: list[dict[str, Any]], user_tz: tzinfo | None) -> str:
    lines = [CALENDAR_AGENDA_HEADER, ""]
    lines.extend(f"• {_format_agenda_event(event, user_tz=user_tz)}" for event in events)
    return "\n".join(lines)


def _render_slots(slots: list[TimeWindow], user_tz: tzinfo | None) -> str:
    lines = [CALENDAR_SLOTS_HEADER, ""]
    lines.extend(f"• {_render_window(slot, user_tz=user_tz)}" for slot in slots)
    return "\n".join(lines)


def _format_agenda_event(event: dict[str, Any], user_tz: tzinfo | None) -> str:
    summary = str(event.get("summary") or "Untitled").strip() or "Untitled"
    start = event.get("start")
    end = event.get("end")
    if not isinstance(start, dict) or not isinstance(end, dict):
        return summary

    if "date" in start:
        return f"All day | {summary}"

    start_text = start.get("dateTime")
    end_text = end.get("dateTime")
    if not isinstance(start_text, str) or not isinstance(end_text, str):
        return summary

    try:
        start_dt = _to_local(_parse_event_datetime(start_text), user_tz)
        end_dt = _to_local(_parse_event_datetime(end_text), user_tz)
    except ValueError:
        return summary

    return (
        f"{start_dt.strftime(_TIME_FORMAT)} - {end_dt.strftime(_TIME_FORMAT)} | {summary}"
    )


def _parse_event_datetime(value: str) -> datetime:
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = f"{text[:-1]}+00:00"
    return datetime.fromisoformat(text)


def _to_local(value: datetime, user_tz: tzinfo | None) -> datetime:
    """Convert ``value`` for display only; never mutates the stored instant."""
    if user_tz is None:
        return value
    return value.astimezone(user_tz)


def _format_slot_label(value: datetime, user_tz: tzinfo | None) -> str:
    local = _to_local(value, user_tz)
    return f"{_format_date(local)}, {local.strftime(_TIME_FORMAT)}"


def _format_date(value: datetime) -> str:
    return value.strftime(_DATE_FORMAT)


def _zone_label(value: datetime) -> str:
    return value.tzname() or value.strftime("%z")
