import logging
from datetime import datetime

from nova_agent.config.constants import (
    CALENDAR_APPROVE_BUTTON_LABEL,
    CALENDAR_BOOK_ANYWAY_BUTTON_LABEL,
    CALENDAR_BOOK_NEXT_SLOT_BUTTON_LABEL,
    CALENDAR_CALLBACK_HANDLER_NAME,
    CALENDAR_CONFIRMATION_EXPIRED_MESSAGE,
    CALENDAR_CONFLICT_DECLINE_BUTTON_LABEL,
    CALENDAR_DECLINE_BUTTON_LABEL,
    CALENDAR_EVENT_CANCELLED_MESSAGE,
    CALENDAR_EVENT_CREATE_FAILED_MESSAGE,
    CALENDAR_EVENT_CREATED_MESSAGE,
    CALENDAR_HANDLER_NAME,
    CALENDAR_REQUEST_UNCLEAR_MESSAGE,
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
    overlap / next-free-slot / decline instead of a blind approve.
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
            return await self._report_availability(request.window)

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

        return await self._propose_conflict_resolution(draft, context)

    def _propose_free_slot(self, draft: EventDraft, context: RequestContext) -> AgentResponse:
        pending = self._pending_events.reserve(
            draft=draft,
            user_id=context.user_id,
            chat_id=context.chat_id,
        )
        logger.info("calendar_handler_draft_awaiting_confirmation is_free=True")
        return AgentResponse(
            text=_render_draft(draft, is_free=True),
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

    async def _propose_conflict_resolution(
        self,
        draft: EventDraft,
        context: RequestContext,
    ) -> AgentResponse:
        duration_minutes = max(1, int(draft.window.duration.total_seconds() // 60))
        next_slot: datetime | None = None
        try:
            next_slot = await self._calendar_service.find_next_available_slot(
                start_time=draft.window.start,
                duration_minutes=duration_minutes,
            )
        except NovaAgentError:
            logger.exception("calendar_handler_next_slot_search_failed")

        pending = self._pending_events.reserve(
            draft=draft,
            user_id=context.user_id,
            chat_id=context.chat_id,
            alternative_start=next_slot,
        )
        logger.info(
            "calendar_handler_draft_awaiting_conflict_resolution next_slot=%s",
            None if next_slot is None else next_slot.isoformat(timespec="seconds"),
        )

        buttons: list[ResponseButton] = [
            ResponseButton(
                label=CALENDAR_BOOK_ANYWAY_BUTTON_LABEL,
                callback_data=build_callback_data(
                    CallbackAction.CALENDAR_APPROVE_OVERLAP, pending.token
                ),
            ),
        ]
        if next_slot is not None:
            buttons.append(
                ResponseButton(
                    label=CALENDAR_BOOK_NEXT_SLOT_BUTTON_LABEL.format(
                        time=_format_slot_label(next_slot)
                    ),
                    callback_data=build_callback_data(
                        CallbackAction.CALENDAR_BOOK_NEXT_SLOT, pending.token
                    ),
                )
            )
        buttons.append(
            ResponseButton(
                label=CALENDAR_CONFLICT_DECLINE_BUTTON_LABEL,
                callback_data=build_callback_data(
                    CallbackAction.CALENDAR_DECLINE, pending.token
                ),
            )
        )

        return AgentResponse(
            text=_render_draft(draft, is_free=False, next_available_slot=next_slot),
            provider=CALENDAR_HANDLER_NAME,
            buttons=tuple(buttons),
        )

    async def _report_availability(self, window: TimeWindow) -> AgentResponse:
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
        return _reply(f"You are {state} on {_render_window(window)}.")


class CalendarCallbackHandler:
    """Applies the user's verdict on a pending event draft.

    Serves approve, overlap, next-slot and decline so a single claim of the token
    decides the outcome: whichever button arrives first consumes the draft, and a
    late or duplicate press finds nothing left to act on.
    """

    def __init__(
        self,
        calendar_service: CalendarService,
        pending_events: PendingEventStore,
    ) -> None:
        self._calendar_service = calendar_service
        self._pending_events = pending_events

    async def handle(self, callback: IncomingCallback, context: RequestContext) -> AgentResponse:
        _ = context
        logger.info("calendar_callback_started action=%s", callback.action.value)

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
        if callback.action is CallbackAction.CALENDAR_BOOK_NEXT_SLOT:
            if pending.alternative_start is None:
                logger.warning("calendar_callback_next_slot_missing")
                return _reply(CALENDAR_EVENT_CREATE_FAILED_MESSAGE, CALENDAR_CALLBACK_HANDLER_NAME)
            draft = draft.model_copy(
                update={
                    "window": TimeWindow(
                        start=pending.alternative_start,
                        end=pending.alternative_start + draft.window.duration,
                    )
                }
            )
            logger.info(
                "calendar_callback_booking_next_slot start=%s",
                pending.alternative_start.isoformat(timespec="seconds"),
            )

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
        return _reply(CALENDAR_EVENT_CREATED_MESSAGE, CALENDAR_CALLBACK_HANDLER_NAME)


def _reply(text: str, provider: str = CALENDAR_HANDLER_NAME) -> AgentResponse:
    return AgentResponse(text=text, provider=provider)


def _render_draft(
    draft: EventDraft,
    is_free: bool,
    next_available_slot: datetime | None = None,
) -> str:
    """Render the confirmation card as plain text.

    No markup is used on purpose: the summary comes from a language model working
    on user input, and plain text cannot be broken by stray formatting characters.
    """
    lines = [
        "Please confirm this event:",
        "",
        f"Title: {draft.summary}",
        f"When: {_render_window(draft.window)}",
    ]
    if draft.description:
        lines.append(f"Details: {draft.description}")
    lines.append("")
    if is_free:
        lines.append("That slot looks free.")
    else:
        lines.append("That slot is busy — your calendar already has something then.")
        if next_available_slot is not None:
            lines.append(f"Nearest free slot: {_format_slot_label(next_available_slot)}.")
        else:
            lines.append("I could not find a nearby free slot to offer instead.")
    return "\n".join(lines)


def _render_window(window: TimeWindow) -> str:
    """Describe a window in its own timezone, collapsing same-day ranges."""
    start, end = window.start, window.end
    if start.date() == end.date():
        return (
            f"{_format_date(start)}, {start.strftime(_TIME_FORMAT)}"
            f"-{end.strftime(_TIME_FORMAT)} ({_zone_label(start)})"
        )
    return (
        f"{_format_date(start)} {start.strftime(_TIME_FORMAT)}"
        f" - {_format_date(end)} {end.strftime(_TIME_FORMAT)} ({_zone_label(start)})"
    )


def _format_slot_label(value: datetime) -> str:
    return f"{_format_date(value)}, {value.strftime(_TIME_FORMAT)}"


def _format_date(value: datetime) -> str:
    return value.strftime(_DATE_FORMAT)


def _zone_label(value: datetime) -> str:
    return value.tzname() or value.strftime("%z")
