import logging
from datetime import datetime, timedelta, timezone, tzinfo
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from nova_agent.config.constants import (
    CALENDAR_AGENDA_CLEAR_MESSAGE,
    CALENDAR_AGENDA_DELETE_HINT,
    CALENDAR_AGENDA_HEADER,
    CALENDAR_ALTERNATIVES_PROMPT,
    CALENDAR_APPROVE_BUTTON_LABEL,
    CALENDAR_BOOK_ANYWAY_BUTTON_LABEL,
    CALENDAR_CALLBACK_HANDLER_NAME,
    CALENDAR_CONFIRMATION_EXPIRED_MESSAGE,
    CALENDAR_CONFLICT_DECLINE_BUTTON_LABEL,
    CALENDAR_DECLINE_BUTTON_LABEL,
    CALENDAR_DELETE_ALL_BUTTON_LABEL,
    CALENDAR_DELETE_ALL_CONFIRM_PROMPT,
    CALENDAR_DELETE_CONFIRM_BUTTON_LABEL,
    CALENDAR_DELETE_CONFIRM_PROMPT,
    CALENDAR_DELETE_DECLINED_MESSAGE,
    CALENDAR_DELETE_FAILED_MESSAGE,
    CALENDAR_DELETE_KEEP_BUTTON_LABEL,
    CALENDAR_DELETE_MAX_MATCHES,
    CALENDAR_DELETE_NOT_FOUND_MESSAGE,
    CALENDAR_DELETE_PICK_PROMPT,
    CALENDAR_DELETE_SEARCH_FUTURE_DAYS,
    CALENDAR_DELETE_SEARCH_PAST_DAYS,
    CALENDAR_DELETE_SELECT_BUTTON_LABEL,
    CALENDAR_EVENT_CANCELLED_MESSAGE,
    CALENDAR_EVENT_CREATE_FAILED_MESSAGE,
    CALENDAR_EVENT_CREATED_AT_MESSAGE,
    CALENDAR_EVENT_CREATED_MESSAGE,
    CALENDAR_EVENT_DELETED_MESSAGE,
    CALENDAR_EVENT_RESCHEDULE_BUSY_MESSAGE,
    CALENDAR_EVENT_RESCHEDULE_UNCLEAR_MESSAGE,
    CALENDAR_EVENT_RESCHEDULED_MESSAGE,
    CALENDAR_EVENTS_DELETED_MESSAGE,
    CALENDAR_FIND_ALTERNATIVES_BUTTON_LABEL,
    CALENDAR_HANDLER_NAME,
    CALENDAR_NO_ALTERNATIVES_MESSAGE,
    CALENDAR_NO_SLOTS_MESSAGE,
    CALENDAR_REQUEST_UNCLEAR_MESSAGE,
    CALENDAR_SELECT_ALT_BUTTON_LABEL,
    CALENDAR_SLOTS_HEADER,
    CALENDAR_UNAVAILABLE_MESSAGE,
    EVENT_SUMMARY_MAX_LENGTH,
)
from nova_agent.core.exceptions import NovaAgentError
from nova_agent.models.calendar import (
    CalendarAction,
    CalendarEventMatch,
    EventDraft,
    TimeWindow,
)
from nova_agent.models.callback import CallbackAction, IncomingCallback, build_callback_data
from nova_agent.models.context import RequestContext
from nova_agent.models.message import IncomingMessage
from nova_agent.models.response import AgentResponse, ResponseButton
from nova_agent.services.calendar.agenda_memory import LastAgendaStore
from nova_agent.services.calendar.deletion_state import PendingDeletionStore
from nova_agent.services.calendar.parser import CalendarRequestParser
from nova_agent.services.calendar.service import CalendarService
from nova_agent.services.calendar.reschedule_parse import (
    looks_like_agenda_reschedule,
    parse_reschedule_target,
)
from nova_agent.services.calendar.state import PendingEventStore

logger = logging.getLogger(__name__)

_DATE_FORMAT = "%a %d %b %Y"
_TIME_FORMAT = "%H:%M"


class CalendarHandler:
    """Answers calendar intents, and never writes to the calendar on its own.

    A booking request produces a draft plus confirmation buttons: the model
    resolved the date, but only the user can confirm it. Writes happen in
    ``CalendarCallbackHandler`` after that confirmation. A busy slot offers
    overlap / find-alternatives / decline instead of a blind approve. Deletes
    search by title and also require an explicit confirmation tap.
    """

    def __init__(
        self,
        parser: CalendarRequestParser,
        calendar_service: CalendarService,
        pending_events: PendingEventStore,
        pending_deletions: PendingDeletionStore,
        agenda_memory: LastAgendaStore,
    ) -> None:
        self._parser = parser
        self._calendar_service = calendar_service
        self._pending_events = pending_events
        self._pending_deletions = pending_deletions
        self._agenda_memory = agenda_memory

    async def handle(self, message: IncomingMessage, context: RequestContext) -> AgentResponse:
        logger.info("⚙️ [Calendar Handler] Analyzing request...")
        logger.debug(
            "calendar_handler_started current_datetime=%s user_text=%r",
            context.current_datetime.isoformat(timespec="seconds"),
            message.text,
        )

        reschedule = await self._try_reschedule_from_agenda(message, context)
        if reschedule is not None:
            return reschedule

        try:
            request = await self._parser.parse(message=message, context=context)
        except NovaAgentError:
            logger.exception(
                '❌ [Calendar Handler] Failed to parse request. user_text="%s"',
                message.text,
            )
            return _reply(CALENDAR_REQUEST_UNCLEAR_MESSAGE)

        if request.action is CalendarAction.CREATE_EVENT and request.draft is not None:
            return await self._propose_event(request.draft, context)
        if request.action is CalendarAction.CHECK_AVAILABILITY and request.window is not None:
            return await self._report_availability(request.window, context)
        if request.action is CalendarAction.LIST_EVENTS and request.window is not None:
            return await self._report_agenda(request.window, context)
        if request.action is CalendarAction.FIND_SLOTS and request.window is not None:
            return await self._suggest_slots(request.window, context)
        if request.action is CalendarAction.DELETE_EVENT:
            return await self._propose_deletion(
                query=request.query,
                window=request.window,
                context=context,
                delete_all=request.delete_all,
            )

        logger.debug("calendar_handler_unsupported_request")
        return _reply(request.clarification or CALENDAR_REQUEST_UNCLEAR_MESSAGE)

    async def _try_reschedule_from_agenda(
        self,
        message: IncomingMessage,
        context: RequestContext,
    ) -> AgentResponse | None:
        if not looks_like_agenda_reschedule(message.text):
            return None

        remembered = self._agenda_memory.peek(context.user_id, context.chat_id)
        if remembered is None or not remembered.matches:
            return None

        user_tz = _user_tz(context)
        match = remembered.matches[0]
        if len(remembered.matches) > 1:
            return _reply(CALENDAR_DELETE_PICK_PROMPT)

        new_start = parse_reschedule_target(
            message.text,
            event_start=match.start,
            tzinfo=user_tz,
        )
        if new_start is None:
            return _reply(CALENDAR_EVENT_RESCHEDULE_UNCLEAR_MESSAGE)

        duration = match.end - match.start
        if duration <= timedelta(0):
            duration = timedelta(hours=1)
        new_end = new_start + duration

        if new_start == match.start and new_end == match.end:
            when = _render_window(TimeWindow(start=new_start, end=new_end), user_tz=user_tz)
            return _reply(CALENDAR_EVENT_RESCHEDULED_MESSAGE.format(summary=match.summary, when=when))

        try:
            is_free = await self._calendar_service.is_window_free_excluding(
                match.event_id,
                new_start,
                new_end,
            )
        except NovaAgentError:
            logger.exception("calendar_handler_reschedule_availability_failed")
            return _reply(CALENDAR_UNAVAILABLE_MESSAGE)

        when = _render_window(TimeWindow(start=new_start, end=new_end), user_tz=user_tz)
        if not is_free:
            logger.debug("calendar_handler_reschedule_blocked_busy when=%s", when)
            return _reply(CALENDAR_EVENT_RESCHEDULE_BUSY_MESSAGE.format(when=when))

        try:
            await self._calendar_service.update_event(
                event_id=match.event_id,
                summary=match.summary,
                start_time=new_start,
                end_time=new_end,
            )
        except (NovaAgentError, ValueError):
            logger.exception("calendar_handler_reschedule_update_failed")
            return _reply(CALENDAR_UNAVAILABLE_MESSAGE)

        updated_match = match.model_copy(update={"start": new_start, "end": new_end})
        self._agenda_memory.remember(
            user_id=context.user_id,
            chat_id=context.chat_id,
            matches=[updated_match],
            window=TimeWindow(start=new_start, end=new_end),
        )
        logger.info(
            "✅ [Success] Event rescheduled. Event ID: %s. Summary: %s. When: %s.",
            match.event_id,
            match.summary,
            when,
        )
        logger.debug("calendar_handler_reschedule_completed event_id=%s", match.event_id)
        return _reply(CALENDAR_EVENT_RESCHEDULED_MESSAGE.format(summary=match.summary, when=when))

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
        logger.info("⏳ [Calendar Handler] Free slot found — awaiting user confirmation.")
        logger.debug("calendar_handler_draft_awaiting_confirmation is_free=True")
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
        logger.info("⏳ [Calendar Handler] Slot conflict — offering alternatives.")
        logger.debug("calendar_handler_draft_awaiting_conflict_resolution")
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

        logger.debug("calendar_handler_availability_reported is_free=%s", is_free)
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
            self._agenda_memory.clear(context.user_id, context.chat_id)
            logger.debug("calendar_handler_agenda_clear")
            return _reply(CALENDAR_AGENDA_CLEAR_MESSAGE)

        matches = _matches_from_events(events)[:CALENDAR_DELETE_MAX_MATCHES]
        user_tz = _user_tz(context)
        if not matches:
            # Rare: Google returned events we cannot address (no id). Still show them.
            logger.debug("calendar_handler_agenda_reported_unactionable count=%s", len(events))
            return _reply(_render_agenda(events, user_tz=user_tz))

        self._agenda_memory.remember(
            user_id=context.user_id,
            chat_id=context.chat_id,
            matches=matches,
            window=window,
        )
        if len(matches) == 1:
            pending = self._pending_deletions.reserve(
                query="agenda",
                matches=matches,
                user_id=context.user_id,
                chat_id=context.chat_id,
                selected_index=0,
            )
            buttons = _delete_confirm_buttons(pending.token)
        else:
            pending = self._pending_deletions.reserve(
                query="agenda",
                matches=matches,
                user_id=context.user_id,
                chat_id=context.chat_id,
            )
            buttons = _agenda_action_buttons(pending.token, matches, user_tz=user_tz)
        logger.info("📅 [Calendar Handler] Agenda loaded — %s event(s) found.", len(matches))
        logger.debug("calendar_handler_agenda_reported count=%s", len(matches))
        return AgentResponse(
            text=_render_agenda_with_actions(matches, user_tz=user_tz),
            provider=CALENDAR_HANDLER_NAME,
            buttons=buttons,
            buttons_per_row=1,
        )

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
            logger.debug("calendar_handler_no_working_hour_slots")
            return _reply(CALENDAR_NO_SLOTS_MESSAGE)

        logger.info("📅 [Calendar Handler] Suggesting %s free slot(s).", len(slots))
        logger.debug("calendar_handler_slots_suggested count=%s", len(slots))
        return _reply(_render_slots(slots, user_tz=_user_tz(context)))

    async def _propose_deletion(
        self,
        query: str | None,
        window: TimeWindow | None,
        context: RequestContext,
        *,
        delete_all: bool = False,
    ) -> AgentResponse:
        matches = await self._resolve_deletion_matches(
            query=query,
            window=window,
            context=context,
            delete_all=delete_all,
        )
        if not matches:
            logger.debug("calendar_handler_delete_not_found")
            return _reply(CALENDAR_DELETE_NOT_FOUND_MESSAGE)

        user_tz = _user_tz(context)
        label = query or ("all" if delete_all else "event")

        if delete_all or (len(matches) > 1 and _is_pronoun_query(query)):
            pending = self._pending_deletions.reserve(
                query=label,
                matches=matches,
                user_id=context.user_id,
                chat_id=context.chat_id,
                delete_all=True,
            )
            logger.debug("calendar_handler_delete_all_awaiting_confirmation count=%s", len(matches))
            return AgentResponse(
                text=_render_delete_all_confirm(matches, user_tz=user_tz),
                provider=CALENDAR_HANDLER_NAME,
                buttons=_delete_confirm_buttons(pending.token),
            )

        if len(matches) == 1:
            pending = self._pending_deletions.reserve(
                query=label,
                matches=matches,
                user_id=context.user_id,
                chat_id=context.chat_id,
                selected_index=0,
            )
            logger.debug("calendar_handler_delete_awaiting_confirmation match_count=1")
            return AgentResponse(
                text=_render_delete_confirm(matches[0], user_tz=user_tz),
                provider=CALENDAR_HANDLER_NAME,
                buttons=_delete_confirm_buttons(pending.token),
            )

        pending = self._pending_deletions.reserve(
            query=label,
            matches=matches,
            user_id=context.user_id,
            chat_id=context.chat_id,
        )
        logger.debug("calendar_handler_delete_awaiting_selection match_count=%s", len(matches))
        return AgentResponse(
            text=CALENDAR_DELETE_PICK_PROMPT,
            provider=CALENDAR_HANDLER_NAME,
            buttons=_delete_pick_buttons(pending.token, matches, user_tz=user_tz),
            buttons_per_row=1,
        )

    async def _resolve_deletion_matches(
        self,
        query: str | None,
        window: TimeWindow | None,
        context: RequestContext,
        *,
        delete_all: bool,
    ) -> list[CalendarEventMatch]:
        remembered = self._agenda_memory.peek(context.user_id, context.chat_id)

        if delete_all:
            if window is not None and _is_plausible_window(window, context):
                return await self._search_matches(query=None, window=window, context=context)
            if remembered is not None and remembered.matches:
                return remembered.matches[:CALENDAR_DELETE_MAX_MATCHES]
            if window is not None:
                return await self._search_matches(query=None, window=window, context=context)
            return []

        if _is_pronoun_query(query) and remembered is not None and remembered.matches:
            return remembered.matches[:CALENDAR_DELETE_MAX_MATCHES]

        if query and remembered is not None:
            fuzzy = _fuzzy_matches(remembered.matches, query)
            if fuzzy:
                return fuzzy

        return await self._search_matches(query=query, window=window, context=context)

    async def _search_matches(
        self,
        query: str | None,
        window: TimeWindow | None,
        context: RequestContext,
    ) -> list[CalendarEventMatch]:
        # Title search uses a wide window so a hallucinated year (e.g. 2021) cannot
        # hide a real event. Day-scoped bulk deletes list that day directly.
        wide = _default_delete_search_window(context)
        plausible = window is not None and _is_plausible_window(window, context)
        if query:
            search_window = wide
        elif plausible and window is not None:
            search_window = window
        else:
            search_window = wide

        try:
            events = await self._calendar_service.find_events(
                start_time=search_window.start,
                end_time=search_window.end,
                query=query,
            )
        except NovaAgentError:
            logger.exception("calendar_handler_delete_search_failed")
            return []

        matches = _matches_from_events(events)[:CALENDAR_DELETE_MAX_MATCHES]
        if query and plausible and window is not None:
            day_matches = [match for match in matches if _overlaps_window(match, window)]
            if day_matches:
                return day_matches
        return matches


class CalendarCallbackHandler:
    """Applies the user's verdict on a pending create or delete.

    Find-alternatives and delete-select peek without consuming the token.
    Approve / overlap / select-alt / decline / delete-confirm claim so a double
    tap cannot create or delete twice.
    """

    def __init__(
        self,
        calendar_service: CalendarService,
        pending_events: PendingEventStore,
        pending_deletions: PendingDeletionStore,
        agenda_memory: LastAgendaStore | None = None,
    ) -> None:
        self._calendar_service = calendar_service
        self._pending_events = pending_events
        self._pending_deletions = pending_deletions
        self._agenda_memory = agenda_memory

    async def handle(self, callback: IncomingCallback, context: RequestContext) -> AgentResponse:
        user_tz = _user_tz(context)
        logger.debug("calendar_callback_started action=%s", callback.action.value)

        if callback.action is CallbackAction.CALENDAR_FIND_ALTERNATIVES:
            return await self._offer_alternatives(callback, user_tz=user_tz)
        if callback.action is CallbackAction.CALENDAR_DELETE_SELECT:
            return self._select_deletion(callback, user_tz=user_tz)
        if callback.action is CallbackAction.CALENDAR_DELETE_ALL:
            return self._confirm_delete_all(callback, user_tz=user_tz)
        if callback.action in {
            CallbackAction.CALENDAR_DELETE_CONFIRM,
            CallbackAction.CALENDAR_DELETE_DECLINE,
        }:
            return await self._handle_deletion(callback)

        pending = self._pending_events.claim(
            token=callback.token,
            user_id=callback.user_id,
            chat_id=callback.chat_id,
        )
        if pending is None:
            logger.debug("calendar_callback_draft_unavailable action=%s", callback.action.value)
            return _reply(CALENDAR_CONFIRMATION_EXPIRED_MESSAGE, CALENDAR_CALLBACK_HANDLER_NAME)

        if callback.action is CallbackAction.CALENDAR_DECLINE:
            logger.debug("calendar_callback_declined")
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
            logger.exception(
                "❌ [Calendar Handler] Event creation failed. summary=%r start=%s end=%s",
                draft.summary,
                draft.window.start.isoformat(),
                draft.window.end.isoformat(),
            )
            return _reply(CALENDAR_EVENT_CREATE_FAILED_MESSAGE, CALENDAR_CALLBACK_HANDLER_NAME)

        logger.info(
            "✅ [Success] Event created. Event ID: %s. Summary: %s.",
            event.get("id"),
            draft.summary,
        )
        logger.debug("calendar_callback_event_created event_id=%s", event.get("id"))
        if callback.action is CallbackAction.CALENDAR_SELECT_ALT:
            return _reply(
                CALENDAR_EVENT_CREATED_AT_MESSAGE.format(
                    when=_render_window(draft.window, user_tz=user_tz)
                ),
                CALENDAR_CALLBACK_HANDLER_NAME,
            )
        return _reply(CALENDAR_EVENT_CREATED_MESSAGE, CALENDAR_CALLBACK_HANDLER_NAME)

    def _select_deletion(
        self,
        callback: IncomingCallback,
        *,
        user_tz: tzinfo | None,
    ) -> AgentResponse:
        if callback.option is None:
            return _reply(CALENDAR_CONFIRMATION_EXPIRED_MESSAGE, CALENDAR_CALLBACK_HANDLER_NAME)

        pending = self._pending_deletions.select(
            token=callback.token,
            user_id=callback.user_id,
            chat_id=callback.chat_id,
            index=callback.option,
        )
        if pending is None:
            return _reply(CALENDAR_CONFIRMATION_EXPIRED_MESSAGE, CALENDAR_CALLBACK_HANDLER_NAME)

        match = pending.selected_match()
        if match is None:
            return _reply(CALENDAR_CONFIRMATION_EXPIRED_MESSAGE, CALENDAR_CALLBACK_HANDLER_NAME)

        logger.debug("calendar_callback_delete_selected index=%s", callback.option)
        return AgentResponse(
            text=_render_delete_confirm(match, user_tz=user_tz),
            provider=CALENDAR_CALLBACK_HANDLER_NAME,
            buttons=_delete_confirm_buttons(pending.token),
        )

    def _confirm_delete_all(
        self,
        callback: IncomingCallback,
        *,
        user_tz: tzinfo | None,
    ) -> AgentResponse:
        pending = self._pending_deletions.mark_delete_all(
            token=callback.token,
            user_id=callback.user_id,
            chat_id=callback.chat_id,
        )
        if pending is None:
            return _reply(CALENDAR_CONFIRMATION_EXPIRED_MESSAGE, CALENDAR_CALLBACK_HANDLER_NAME)

        logger.debug("calendar_callback_delete_all_confirm count=%s", len(pending.matches))
        return AgentResponse(
            text=_render_delete_all_confirm(pending.matches, user_tz=user_tz),
            provider=CALENDAR_CALLBACK_HANDLER_NAME,
            buttons=_delete_confirm_buttons(pending.token),
        )

    async def _handle_deletion(self, callback: IncomingCallback) -> AgentResponse:
        pending = self._pending_deletions.claim(
            token=callback.token,
            user_id=callback.user_id,
            chat_id=callback.chat_id,
        )
        if pending is None:
            return _reply(CALENDAR_CONFIRMATION_EXPIRED_MESSAGE, CALENDAR_CALLBACK_HANDLER_NAME)

        if callback.action is CallbackAction.CALENDAR_DELETE_DECLINE:
            logger.debug("calendar_callback_delete_declined")
            return _reply(CALENDAR_DELETE_DECLINED_MESSAGE, CALENDAR_CALLBACK_HANDLER_NAME)

        targets = pending.targets()
        if not targets:
            logger.warning("calendar_callback_delete_missing_selection")
            return _reply(CALENDAR_DELETE_FAILED_MESSAGE, CALENDAR_CALLBACK_HANDLER_NAME)

        deleted: list[str] = []
        try:
            for match in targets:
                await self._calendar_service.delete_event(match.event_id)
                deleted.append(match.summary)
        except (NovaAgentError, ValueError):
            logger.exception("calendar_callback_delete_failed deleted_before_failure=%s", len(deleted))
            return _reply(CALENDAR_DELETE_FAILED_MESSAGE, CALENDAR_CALLBACK_HANDLER_NAME)

        if self._agenda_memory is not None:
            self._agenda_memory.clear(callback.user_id, callback.chat_id)

        logger.info(
            "✅ [Success] Event(s) deleted. Count: %s. Titles: %s.",
            len(deleted),
            ", ".join(deleted) or "none",
        )
        logger.debug("calendar_callback_event_deleted count=%s", len(deleted))
        if len(deleted) == 1:
            return _reply(
                CALENDAR_EVENT_DELETED_MESSAGE.format(summary=deleted[0]),
                CALENDAR_CALLBACK_HANDLER_NAME,
            )
        return _reply(
            CALENDAR_EVENTS_DELETED_MESSAGE.format(count=len(deleted)),
            CALENDAR_CALLBACK_HANDLER_NAME,
        )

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
            logger.debug("calendar_callback_no_alternatives_found")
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
        logger.debug("calendar_callback_alternatives_offered count=%s", len(slots))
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


def _default_delete_search_window(context: RequestContext) -> TimeWindow:
    start = context.current_datetime - timedelta(days=CALENDAR_DELETE_SEARCH_PAST_DAYS)
    end = context.current_datetime + timedelta(days=CALENDAR_DELETE_SEARCH_FUTURE_DAYS)
    return TimeWindow(start=start, end=end)


def _is_plausible_window(window: TimeWindow, context: RequestContext) -> bool:
    """Reject hallucinated far-past windows (e.g. August 2021 when today is 2026)."""
    now = context.current_datetime
    if window.end < now - timedelta(days=30):
        return False
    if abs(window.start.year - now.year) > 1:
        return False
    return True


def _overlaps_window(match: CalendarEventMatch, window: TimeWindow) -> bool:
    return match.start < window.end and match.end > window.start


def _is_pronoun_query(query: str | None) -> bool:
    if query is None:
        return True
    return query.casefold() in {
        "it",
        "this",
        "that",
        "them",
        "these",
        "this event",
        "that event",
        "the event",
        "this meeting",
        "that meeting",
        "the meeting",
    }


def _fuzzy_matches(matches: list[CalendarEventMatch], query: str) -> list[CalendarEventMatch]:
    needle = query.casefold().strip()
    if not needle:
        return []
    return [match for match in matches if needle in match.summary.casefold()]


def _matches_from_events(events: list[dict[str, Any]]) -> list[CalendarEventMatch]:
    matches: list[CalendarEventMatch] = []
    for event in events:
        match = _match_from_event(event)
        if match is not None:
            matches.append(match)
    return matches


def _match_from_event(event: dict[str, Any]) -> CalendarEventMatch | None:
    event_id = str(event.get("id") or "").strip()
    summary = str(event.get("summary") or "").strip() or "Untitled"
    if not event_id:
        return None

    start_payload = event.get("start")
    end_payload = event.get("end")
    if not isinstance(start_payload, dict) or not isinstance(end_payload, dict):
        return None

    try:
        start = _parse_google_event_boundary(start_payload)
        end = _parse_google_event_boundary(end_payload)
    except ValueError:
        return None

    if end <= start:
        end = start + timedelta(minutes=1)

    return CalendarEventMatch(
        event_id=event_id,
        summary=summary[:EVENT_SUMMARY_MAX_LENGTH],
        start=start,
        end=end,
    )


def _parse_google_event_boundary(payload: dict[str, Any]) -> datetime:
    date_time = payload.get("dateTime")
    if isinstance(date_time, str) and date_time.strip():
        return _parse_event_datetime(date_time)

    date_only = payload.get("date")
    if isinstance(date_only, str) and date_only.strip():
        # All-day events are date-only; treat as local midnight UTC-tagged for matching.
        return datetime.fromisoformat(f"{date_only.strip()}T00:00:00+00:00")

    raise ValueError("event boundary missing dateTime/date")


def _render_delete_confirm(match: CalendarEventMatch, user_tz: tzinfo | None) -> str:
    return CALENDAR_DELETE_CONFIRM_PROMPT.format(
        summary=match.summary,
        when=_render_window(TimeWindow(start=match.start, end=match.end), user_tz=user_tz),
    )


def _render_delete_all_confirm(
    matches: list[CalendarEventMatch],
    user_tz: tzinfo | None,
) -> str:
    lines = [
        f"• {_format_slot_label(match.start, user_tz=user_tz)} | {match.summary}"
        for match in matches
    ]
    return CALENDAR_DELETE_ALL_CONFIRM_PROMPT.format(count=len(matches), list="\n".join(lines))


def _render_agenda_with_actions(
    matches: list[CalendarEventMatch],
    user_tz: tzinfo | None,
) -> str:
    lines = [CALENDAR_AGENDA_HEADER, ""]
    for match in matches:
        if _is_all_day_match(match):
            lines.append(f"• All day | {match.summary}")
            continue
        start = _to_local(match.start, user_tz)
        end = _to_local(match.end, user_tz)
        lines.append(
            f"• {start.strftime(_TIME_FORMAT)} - {end.strftime(_TIME_FORMAT)} | {match.summary}"
        )
    lines.extend(["", CALENDAR_AGENDA_DELETE_HINT])
    return "\n".join(lines)


def _is_all_day_match(match: CalendarEventMatch) -> bool:
    local_start = match.start
    return (
        local_start.hour == 0
        and local_start.minute == 0
        and local_start.second == 0
        and match.end - match.start >= timedelta(days=1)
    )


def _delete_confirm_buttons(token: str) -> tuple[ResponseButton, ...]:
    return (
        ResponseButton(
            label=CALENDAR_DELETE_CONFIRM_BUTTON_LABEL,
            callback_data=build_callback_data(CallbackAction.CALENDAR_DELETE_CONFIRM, token),
        ),
        ResponseButton(
            label=CALENDAR_DELETE_KEEP_BUTTON_LABEL,
            callback_data=build_callback_data(CallbackAction.CALENDAR_DELETE_DECLINE, token),
        ),
    )


def _agenda_action_buttons(
    token: str,
    matches: list[CalendarEventMatch],
    user_tz: tzinfo | None,
) -> tuple[ResponseButton, ...]:
    return _delete_pick_buttons(token, matches, user_tz=user_tz)


def _delete_pick_buttons(
    token: str,
    matches: list[CalendarEventMatch],
    user_tz: tzinfo | None,
) -> tuple[ResponseButton, ...]:
    buttons = [
        ResponseButton(
            label=CALENDAR_DELETE_SELECT_BUTTON_LABEL.format(
                title=_truncate_label(match.summary, 28),
                when=_format_slot_label(match.start, user_tz=user_tz),
            ),
            callback_data=build_callback_data(
                CallbackAction.CALENDAR_DELETE_SELECT,
                token,
                index=index,
            ),
        )
        for index, match in enumerate(matches)
    ]
    if len(matches) > 1:
        buttons.append(
            ResponseButton(
                label=CALENDAR_DELETE_ALL_BUTTON_LABEL,
                callback_data=build_callback_data(CallbackAction.CALENDAR_DELETE_ALL, token),
            )
        )
    buttons.append(
        ResponseButton(
            label=CALENDAR_DELETE_KEEP_BUTTON_LABEL,
            callback_data=build_callback_data(CallbackAction.CALENDAR_DELETE_DECLINE, token),
        )
    )
    return tuple(buttons)


def _truncate_label(value: str, limit: int) -> str:
    text = value.strip()
    if len(text) <= limit:
        return text
    return f"{text[: max(1, limit - 1)].rstrip()}…"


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
