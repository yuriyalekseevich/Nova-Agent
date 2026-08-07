import logging
import re
from datetime import datetime
from zoneinfo import ZoneInfo

from nova_agent.config.constants import (
    REMINDERS_ACTION_DELETE_LABEL,
    REMINDERS_ACTION_RENAME_LABEL,
    REMINDERS_ACTION_RESCHEDULE_LABEL,
    REMINDERS_APPLY_ALL_BUTTON_LABEL,
    REMINDERS_ASK_NEW_DUE_MESSAGE,
    REMINDERS_ASK_NEW_TITLE_MESSAGE,
    REMINDERS_BROWSE_FOOTER,
    REMINDERS_BROWSE_LIST_INTRO,
    REMINDERS_BROWSE_OVERDUE_INTRO,
    REMINDERS_BROWSE_SEARCH_INTRO,
    REMINDERS_CALLBACK_HANDLER_NAME,
    REMINDERS_CANCEL_BUTTON_LABEL,
    REMINDERS_CANCELLED_MESSAGE,
    REMINDERS_COMPLETED_MESSAGE,
    REMINDERS_CONFIRM_BUTTON_LABEL,
    REMINDERS_DELETE_ALL_CONFIRM_PROMPT,
    REMINDERS_DELETE_CONFIRM_PROMPT,
    REMINDERS_DELETED_ALL_MESSAGE,
    REMINDERS_DELETED_MESSAGE,
    REMINDERS_FAILED_MESSAGE,
    REMINDERS_HANDLER_NAME,
    REMINDERS_NONE_FOUND_MESSAGE,
    REMINDERS_NONE_OVERDUE_MESSAGE,
    REMINDERS_PICK_PROMPT,
    REMINDERS_PREVIEW_LIMIT,
    REMINDERS_QUERY_UNCLEAR_MESSAGE,
    REMINDERS_RESCHEDULED_MESSAGE,
    REMINDERS_SEARCH_HINT_MESSAGE,
    REMINDERS_SELECT_COMPLETE_LABEL,
    REMINDERS_SELECT_DELETE_LABEL,
    REMINDERS_SELECT_LABEL,
    REMINDERS_SELECT_PROMPT,
    REMINDERS_SELECT_UPDATE_LABEL,
    REMINDERS_UNAVAILABLE_MESSAGE,
    REMINDERS_UPDATE_DUE_UNCLEAR_MESSAGE,
    REMINDERS_UPDATE_MISSING_DUE_MESSAGE,
    REMINDERS_UPDATE_MISSING_TITLE_MESSAGE,
    REMINDERS_UPDATED_MESSAGE,
)
from nova_agent.models.callback import CallbackAction, IncomingCallback, build_callback_data
from nova_agent.models.context import RequestContext
from nova_agent.models.message import IncomingMessage
from nova_agent.models.reminders import ReminderAction, ReminderMatch
from nova_agent.models.response import AgentResponse, ResponseButton
from nova_agent.services.tasks.apple_reminders import RemindersService, format_reminder_due
from nova_agent.services.tasks.due_parse import parse_reminder_due
from nova_agent.services.tasks.list_memory import LastRemindersStore, _match_remembered_title
from nova_agent.services.tasks.query import (
    ReminderRequest,
    is_pronoun_delete,
    parse_reminder_request,
)
from nova_agent.services.tasks.state import PendingReminderActionStore

logger = logging.getLogger(__name__)


class RemindersHandler:
    """Browse / find → pick → delete or edit Apple Reminders."""

    def __init__(
        self,
        reminders_service: RemindersService,
        pending_actions: PendingReminderActionStore,
        list_memory: LastRemindersStore | None = None,
    ) -> None:
        self._reminders_service = reminders_service
        self._pending_actions = pending_actions
        self._list_memory = list_memory or LastRemindersStore()

    async def handle(self, message: IncomingMessage, context: RequestContext) -> AgentResponse:
        logger.info("reminders_handler_started")

        awaiting = self._pending_actions.find_awaiting(context.user_id, context.chat_id)
        if awaiting is not None:
            return await self._apply_awaiting_reply(awaiting.token, message.text, context)

        request = parse_reminder_request(message.text)
        if request is None:
            request = self._followup_request(message.text, context)
        if request is None:
            return _reply(REMINDERS_QUERY_UNCLEAR_MESSAGE)

        if request.kind == "list":
            return await self._browse(request, context)

        if request.kind == "update" and not (request.new_title or "").strip():
            # Find the reminder first, then ask what to rename it to.
            matches = await self._resolve_matches(request, context, message.text)
            if not matches:
                return _reply(_none_found_message(request))
            if len(matches) == 1:
                return self._ask_rename(matches[0], context, query=_request_label(request))
            return self._offer_selection(
                request=request,
                action=ReminderAction.UPDATE,
                matches=matches,
                context=context,
            )

        if not request.query and request.due_filter is None and not request.apply_all:
            if not is_pronoun_delete(message.text):
                return _reply(REMINDERS_QUERY_UNCLEAR_MESSAGE)

        action = ReminderAction(request.kind)
        matches = await self._resolve_matches(request, context, message.text)
        if not matches:
            logger.info(
                "reminders_handler_none_found action=%s query=%s due_filter=%s",
                action.value,
                request.query,
                request.due_filter,
            )
            if request.query and self._list_memory.has_context(context.user_id, context.chat_id):
                return _reply(REMINDERS_SEARCH_HINT_MESSAGE.format(query=request.query))
            return _reply(_none_found_message(request))

        if request.apply_all and action is ReminderAction.DELETE:
            return self._propose_delete_all(request, matches, context)

        if len(matches) == 1 and action is ReminderAction.DELETE:
            return self._propose_delete_one(request, matches[0], context)

        if len(matches) == 1:
            return await _execute_action(
                reminders_service=self._reminders_service,
                action=action,
                match=matches[0],
                new_title=request.new_title,
                now=context.current_datetime,
            )

        return self._offer_selection(
            request=request,
            action=action,
            matches=matches,
            context=context,
        )

    async def _apply_awaiting_reply(
        self,
        token: str,
        text: str,
        context: RequestContext,
    ) -> AgentResponse:
        pending = self._pending_actions.peek(
            token=token,
            user_id=context.user_id,
            chat_id=context.chat_id,
        )
        if pending is None or pending.awaiting is None:
            return _reply(REMINDERS_UNAVAILABLE_MESSAGE)

        match = pending.selected()
        if match is None:
            self._pending_actions.claim(token, context.user_id, context.chat_id)
            return _reply(REMINDERS_FAILED_MESSAGE)

        cleaned = " ".join(text.strip().split())
        if pending.awaiting == "title":
            if not cleaned:
                return _reply(REMINDERS_UPDATE_MISSING_TITLE_MESSAGE)
            claimed = self._pending_actions.claim(token, context.user_id, context.chat_id)
            if claimed is None:
                return _reply(REMINDERS_UNAVAILABLE_MESSAGE)
            return await _execute_action(
                reminders_service=self._reminders_service,
                action=ReminderAction.UPDATE,
                match=match,
                new_title=cleaned,
                now=context.current_datetime,
            )

        if not cleaned:
            return _reply(REMINDERS_UPDATE_MISSING_DUE_MESSAGE)
        due = parse_reminder_due(cleaned, now=context.current_datetime)
        if due is None:
            return _reply(REMINDERS_UPDATE_DUE_UNCLEAR_MESSAGE)
        claimed = self._pending_actions.claim(token, context.user_id, context.chat_id)
        if claimed is None:
            return _reply(REMINDERS_UNAVAILABLE_MESSAGE)
        return await _execute_action(
            reminders_service=self._reminders_service,
            action=ReminderAction.UPDATE,
            match=match,
            new_due=due,
            now=context.current_datetime,
        )

    def _followup_request(
        self,
        text: str,
        context: RequestContext,
    ) -> ReminderRequest | None:
        remembered = self._list_memory.peek(context.user_id, context.chat_id)
        if remembered is None or not remembered.matches:
            return None

        if is_pronoun_delete(text):
            apply_all = bool(re.search(r"\b(all|every|them all|все)\b", text, re.IGNORECASE))
            return ReminderRequest(query="", kind="delete", apply_all=apply_all)

        matched = _match_remembered_title(text, remembered.matches)
        if matched is not None:
            # Open the pick/edit flow for that reminder rather than deleting immediately.
            return ReminderRequest(query=matched.name, kind="list")

        cleaned = " ".join(text.strip().split())
        if not cleaned:
            return None
        needle = cleaned.split("·", 1)[0].strip()
        if not needle:
            return None
        return ReminderRequest(
            query=needle,
            kind="list",
            due_filter=remembered.due_filter,
        )

    async def _browse(
        self,
        request: ReminderRequest,
        context: RequestContext,
    ) -> AgentResponse:
        matches = await self._find(request, context.current_datetime)
        if not matches:
            had_context = self._list_memory.has_context(context.user_id, context.chat_id)
            self._list_memory.clear(context.user_id, context.chat_id)
            if request.query and had_context:
                return _reply(REMINDERS_SEARCH_HINT_MESSAGE.format(query=request.query))
            return _reply(_none_found_message(request))

        self._list_memory.remember(
            user_id=context.user_id,
            chat_id=context.chat_id,
            matches=matches,
            due_filter=request.due_filter,
        )

        preview = matches[:REMINDERS_PREVIEW_LIMIT]
        if len(preview) == 1:
            return self._offer_action_menu(
                match=preview[0],
                context=context,
                query=_request_label(request),
                intro=_browse_intro(request, total=len(matches), shown=1),
            )

        pending = self._pending_actions.reserve(
            query=_request_label(request),
            matches=preview,
            user_id=context.user_id,
            chat_id=context.chat_id,
            action=ReminderAction.CHOOSE,
        )
        lines = [
            _browse_intro(request, total=len(matches), shown=len(preview)),
            "",
            *[f"• {_format_match(match, context)}" for match in preview],
            "",
            REMINDERS_BROWSE_FOOTER,
        ]
        buttons = [
            ResponseButton(
                label=REMINDERS_SELECT_LABEL.format(title=_truncate(match.name, 40)),
                callback_data=build_callback_data(
                    CallbackAction.REMINDER_SELECT,
                    pending.token,
                    index=index,
                ),
            )
            for index, match in enumerate(preview)
        ]
        buttons.append(
            ResponseButton(
                label=REMINDERS_CANCEL_BUTTON_LABEL,
                callback_data=build_callback_data(
                    CallbackAction.REMINDER_CANCEL,
                    pending.token,
                ),
            )
        )
        logger.info(
            "reminders_handler_browse total=%s shown=%s due_filter=%s",
            len(matches),
            len(preview),
            request.due_filter,
        )
        return AgentResponse(
            text="\n".join(lines),
            provider=REMINDERS_HANDLER_NAME,
            buttons=tuple(buttons),
            buttons_per_row=1,
        )

    def _offer_action_menu(
        self,
        match: ReminderMatch,
        context: RequestContext,
        *,
        query: str,
        intro: str | None = None,
    ) -> AgentResponse:
        pending = self._pending_actions.reserve(
            query=query,
            matches=[match],
            user_id=context.user_id,
            chat_id=context.chat_id,
            action=ReminderAction.CHOOSE,
            selected_index=0,
        )
        prompt = REMINDERS_PICK_PROMPT.format(name=match.name)
        text = f"{intro}\n\n{prompt}" if intro else prompt
        logger.info("reminders_handler_action_menu name=%s", match.name)
        return AgentResponse(
            text=text,
            provider=REMINDERS_HANDLER_NAME,
            buttons=_action_menu_buttons(pending.token),
            buttons_per_row=1,
        )

    def _ask_rename(
        self,
        match: ReminderMatch,
        context: RequestContext,
        *,
        query: str,
    ) -> AgentResponse:
        pending = self._pending_actions.reserve(
            query=query,
            matches=[match],
            user_id=context.user_id,
            chat_id=context.chat_id,
            action=ReminderAction.UPDATE,
            selected_index=0,
            awaiting="title",
        )
        return AgentResponse(
            text=REMINDERS_ASK_NEW_TITLE_MESSAGE.format(name=match.name),
            provider=REMINDERS_HANDLER_NAME,
            buttons=(
                ResponseButton(
                    label=REMINDERS_CANCEL_BUTTON_LABEL,
                    callback_data=build_callback_data(
                        CallbackAction.REMINDER_CANCEL,
                        pending.token,
                    ),
                ),
            ),
        )

    async def _resolve_matches(
        self,
        request: ReminderRequest,
        context: RequestContext,
        raw_text: str,
    ) -> list[ReminderMatch]:
        remembered = self._list_memory.peek(context.user_id, context.chat_id)

        if request.kind == "delete" and remembered is not None and remembered.matches:
            if is_pronoun_delete(raw_text) or (not request.query and request.due_filter is None):
                if request.apply_all:
                    return list(remembered.matches)
                if len(remembered.matches) == 1:
                    return list(remembered.matches)
                return list(remembered.matches)

            if request.query:
                fuzzy = [
                    match
                    for match in remembered.matches
                    if request.query.casefold() in match.name.casefold()
                    or match.name.casefold() in request.query.casefold()
                ]
                if fuzzy:
                    return fuzzy

            pasted = _match_remembered_title(raw_text, remembered.matches)
            if pasted is not None:
                return [pasted]

        return await self._find(request, context.current_datetime)

    async def _find(
        self,
        request: ReminderRequest,
        now: datetime,
    ) -> list[ReminderMatch]:
        due_before = now if request.due_filter == "past" else None
        return _to_matches(
            await self._reminders_service.list_reminders(
                request.query or None,
                due_before=due_before,
            )
        )

    def _propose_delete_one(
        self,
        request: ReminderRequest,
        match: ReminderMatch,
        context: RequestContext,
    ) -> AgentResponse:
        pending = self._pending_actions.reserve(
            query=_request_label(request),
            matches=[match],
            user_id=context.user_id,
            chat_id=context.chat_id,
            action=ReminderAction.DELETE,
            selected_index=0,
        )
        logger.info("reminders_handler_delete_awaiting_confirmation count=1")
        return AgentResponse(
            text=REMINDERS_DELETE_CONFIRM_PROMPT.format(name=match.name),
            provider=REMINDERS_HANDLER_NAME,
            buttons=_confirm_delete_buttons(pending.token),
        )

    def _propose_delete_all(
        self,
        request: ReminderRequest,
        matches: list[ReminderMatch],
        context: RequestContext,
    ) -> AgentResponse:
        pending = self._pending_actions.reserve(
            query=_request_label(request),
            matches=matches,
            user_id=context.user_id,
            chat_id=context.chat_id,
            action=ReminderAction.DELETE,
            apply_all=True,
        )
        logger.info("reminders_handler_delete_all_awaiting_confirmation count=%s", len(matches))
        return AgentResponse(
            text=_render_delete_all_confirm(matches, context),
            provider=REMINDERS_HANDLER_NAME,
            buttons=_confirm_delete_buttons(pending.token),
        )

    def _offer_selection(
        self,
        request: ReminderRequest,
        action: ReminderAction,
        matches: list[ReminderMatch],
        context: RequestContext,
    ) -> AgentResponse:
        # Keep enough matches for delete-all; buttons only cover the preview.
        stored = matches[:50] if action is ReminderAction.DELETE else matches[:REMINDERS_PREVIEW_LIMIT]
        preview = stored[:REMINDERS_PREVIEW_LIMIT]
        pending = self._pending_actions.reserve(
            query=_request_label(request),
            matches=stored,
            user_id=context.user_id,
            chat_id=context.chat_id,
            action=action,
            new_title=request.new_title,
        )
        label_template = {
            ReminderAction.COMPLETE: REMINDERS_SELECT_COMPLETE_LABEL,
            ReminderAction.DELETE: REMINDERS_SELECT_DELETE_LABEL,
            ReminderAction.UPDATE: REMINDERS_SELECT_UPDATE_LABEL,
            ReminderAction.CHOOSE: REMINDERS_SELECT_LABEL,
        }[action]
        buttons = [
            ResponseButton(
                label=label_template.format(title=_truncate(match.name, 40)),
                callback_data=build_callback_data(
                    CallbackAction.REMINDER_SELECT,
                    pending.token,
                    index=index,
                ),
            )
            for index, match in enumerate(preview)
        ]
        if action is ReminderAction.DELETE and len(stored) > 1:
            buttons.append(
                ResponseButton(
                    label=REMINDERS_APPLY_ALL_BUTTON_LABEL,
                    callback_data=build_callback_data(
                        CallbackAction.REMINDER_APPLY_ALL,
                        pending.token,
                    ),
                )
            )
        buttons.append(
            ResponseButton(
                label=REMINDERS_CANCEL_BUTTON_LABEL,
                callback_data=build_callback_data(
                    CallbackAction.REMINDER_CANCEL,
                    pending.token,
                ),
            )
        )
        logger.info(
            "reminders_handler_awaiting_selection action=%s count=%s",
            action.value,
            len(matches),
        )
        return AgentResponse(
            text=REMINDERS_SELECT_PROMPT.format(action=action.value),
            provider=REMINDERS_HANDLER_NAME,
            buttons=tuple(buttons),
            buttons_per_row=1,
        )


class RemindersCallbackHandler:
    """Applies a selected reminder action after the user picks from multiple matches."""

    def __init__(
        self,
        reminders_service: RemindersService,
        pending_actions: PendingReminderActionStore,
        list_memory: LastRemindersStore | None = None,
    ) -> None:
        self._reminders_service = reminders_service
        self._pending_actions = pending_actions
        self._list_memory = list_memory

    async def handle(self, callback: IncomingCallback, context: RequestContext) -> AgentResponse:
        logger.info("reminders_callback_started action=%s", callback.action.value)

        if callback.action is CallbackAction.REMINDER_CANCEL:
            pending = self._pending_actions.claim(
                token=callback.token,
                user_id=callback.user_id,
                chat_id=callback.chat_id,
            )
            if pending is None:
                return _reply(REMINDERS_UNAVAILABLE_MESSAGE, REMINDERS_CALLBACK_HANDLER_NAME)
            return _reply(REMINDERS_CANCELLED_MESSAGE, REMINDERS_CALLBACK_HANDLER_NAME)

        if callback.action is CallbackAction.REMINDER_APPLY_ALL:
            return self._confirm_all(callback, context)

        if callback.action is CallbackAction.REMINDER_CONFIRM:
            return await self._finish(callback)

        if callback.action is CallbackAction.REMINDER_SELECT:
            return await self._select(callback, context)

        if callback.action is CallbackAction.REMINDER_DELETE:
            return self._begin_delete(callback)

        if callback.action is CallbackAction.REMINDER_RENAME:
            return self._begin_rename(callback)

        if callback.action is CallbackAction.REMINDER_RESCHEDULE:
            return self._begin_reschedule(callback)

        logger.warning(
            "reminders_callback_unexpected_action action=%s",
            callback.action.value,
        )
        return _reply(REMINDERS_UNAVAILABLE_MESSAGE, REMINDERS_CALLBACK_HANDLER_NAME)

    def _confirm_all(
        self,
        callback: IncomingCallback,
        context: RequestContext,
    ) -> AgentResponse:
        pending = self._pending_actions.mark_apply_all(
            token=callback.token,
            user_id=callback.user_id,
            chat_id=callback.chat_id,
        )
        if pending is None:
            return _reply(REMINDERS_UNAVAILABLE_MESSAGE, REMINDERS_CALLBACK_HANDLER_NAME)
        return AgentResponse(
            text=_render_delete_all_confirm(pending.matches, context),
            provider=REMINDERS_CALLBACK_HANDLER_NAME,
            buttons=_confirm_delete_buttons(pending.token),
        )

    async def _select(
        self,
        callback: IncomingCallback,
        context: RequestContext,
    ) -> AgentResponse:
        if callback.option is None:
            return _reply(REMINDERS_UNAVAILABLE_MESSAGE, REMINDERS_CALLBACK_HANDLER_NAME)

        pending = self._pending_actions.select(
            token=callback.token,
            user_id=callback.user_id,
            chat_id=callback.chat_id,
            index=callback.option,
        )
        if pending is None:
            return _reply(REMINDERS_UNAVAILABLE_MESSAGE, REMINDERS_CALLBACK_HANDLER_NAME)

        match = pending.matches[callback.option]

        if pending.action is ReminderAction.CHOOSE:
            return AgentResponse(
                text=REMINDERS_PICK_PROMPT.format(name=match.name),
                provider=REMINDERS_CALLBACK_HANDLER_NAME,
                buttons=_action_menu_buttons(pending.token),
                buttons_per_row=1,
            )

        if pending.action is ReminderAction.DELETE:
            updated = self._pending_actions.set_action(
                token=callback.token,
                user_id=callback.user_id,
                chat_id=callback.chat_id,
                action=ReminderAction.DELETE,
            )
            if updated is None:
                return _reply(REMINDERS_UNAVAILABLE_MESSAGE, REMINDERS_CALLBACK_HANDLER_NAME)
            return AgentResponse(
                text=REMINDERS_DELETE_CONFIRM_PROMPT.format(name=match.name),
                provider=REMINDERS_CALLBACK_HANDLER_NAME,
                buttons=_confirm_delete_buttons(pending.token),
            )

        if pending.action is ReminderAction.UPDATE and not (pending.new_title or "").strip():
            updated = self._pending_actions.set_awaiting(
                token=callback.token,
                user_id=callback.user_id,
                chat_id=callback.chat_id,
                awaiting="title",
                action=ReminderAction.UPDATE,
            )
            if updated is None:
                return _reply(REMINDERS_UNAVAILABLE_MESSAGE, REMINDERS_CALLBACK_HANDLER_NAME)
            return AgentResponse(
                text=REMINDERS_ASK_NEW_TITLE_MESSAGE.format(name=match.name),
                provider=REMINDERS_CALLBACK_HANDLER_NAME,
                buttons=(
                    ResponseButton(
                        label=REMINDERS_CANCEL_BUTTON_LABEL,
                        callback_data=build_callback_data(
                            CallbackAction.REMINDER_CANCEL,
                            pending.token,
                        ),
                    ),
                ),
            )

        claimed = self._pending_actions.claim(
            token=callback.token,
            user_id=callback.user_id,
            chat_id=callback.chat_id,
        )
        if claimed is None:
            return _reply(REMINDERS_UNAVAILABLE_MESSAGE, REMINDERS_CALLBACK_HANDLER_NAME)

        response = await _execute_action(
            reminders_service=self._reminders_service,
            action=claimed.action,
            match=match,
            new_title=claimed.new_title,
            now=context.current_datetime,
            provider=REMINDERS_CALLBACK_HANDLER_NAME,
        )
        if claimed.action is ReminderAction.DELETE and self._list_memory is not None:
            self._list_memory.clear(callback.user_id, callback.chat_id)
        return response

    def _begin_delete(self, callback: IncomingCallback) -> AgentResponse:
        pending = self._pending_actions.set_action(
            token=callback.token,
            user_id=callback.user_id,
            chat_id=callback.chat_id,
            action=ReminderAction.DELETE,
        )
        if pending is None:
            return _reply(REMINDERS_UNAVAILABLE_MESSAGE, REMINDERS_CALLBACK_HANDLER_NAME)
        match = pending.selected()
        if match is None:
            return _reply(REMINDERS_FAILED_MESSAGE, REMINDERS_CALLBACK_HANDLER_NAME)
        return AgentResponse(
            text=REMINDERS_DELETE_CONFIRM_PROMPT.format(name=match.name),
            provider=REMINDERS_CALLBACK_HANDLER_NAME,
            buttons=_confirm_delete_buttons(pending.token),
        )

    def _begin_rename(self, callback: IncomingCallback) -> AgentResponse:
        pending = self._pending_actions.set_awaiting(
            token=callback.token,
            user_id=callback.user_id,
            chat_id=callback.chat_id,
            awaiting="title",
            action=ReminderAction.UPDATE,
        )
        if pending is None:
            return _reply(REMINDERS_UNAVAILABLE_MESSAGE, REMINDERS_CALLBACK_HANDLER_NAME)
        match = pending.selected()
        if match is None:
            return _reply(REMINDERS_FAILED_MESSAGE, REMINDERS_CALLBACK_HANDLER_NAME)
        return AgentResponse(
            text=REMINDERS_ASK_NEW_TITLE_MESSAGE.format(name=match.name),
            provider=REMINDERS_CALLBACK_HANDLER_NAME,
            buttons=(
                ResponseButton(
                    label=REMINDERS_CANCEL_BUTTON_LABEL,
                    callback_data=build_callback_data(
                        CallbackAction.REMINDER_CANCEL,
                        pending.token,
                    ),
                ),
            ),
        )

    def _begin_reschedule(self, callback: IncomingCallback) -> AgentResponse:
        pending = self._pending_actions.set_awaiting(
            token=callback.token,
            user_id=callback.user_id,
            chat_id=callback.chat_id,
            awaiting="due",
            action=ReminderAction.UPDATE,
        )
        if pending is None:
            return _reply(REMINDERS_UNAVAILABLE_MESSAGE, REMINDERS_CALLBACK_HANDLER_NAME)
        match = pending.selected()
        if match is None:
            return _reply(REMINDERS_FAILED_MESSAGE, REMINDERS_CALLBACK_HANDLER_NAME)
        return AgentResponse(
            text=REMINDERS_ASK_NEW_DUE_MESSAGE.format(name=match.name),
            provider=REMINDERS_CALLBACK_HANDLER_NAME,
            buttons=(
                ResponseButton(
                    label=REMINDERS_CANCEL_BUTTON_LABEL,
                    callback_data=build_callback_data(
                        CallbackAction.REMINDER_CANCEL,
                        pending.token,
                    ),
                ),
            ),
        )

    async def _finish(self, callback: IncomingCallback) -> AgentResponse:
        pending = self._pending_actions.claim(
            token=callback.token,
            user_id=callback.user_id,
            chat_id=callback.chat_id,
        )
        if pending is None:
            return _reply(REMINDERS_UNAVAILABLE_MESSAGE, REMINDERS_CALLBACK_HANDLER_NAME)

        targets = pending.targets()
        if not targets:
            return _reply(REMINDERS_FAILED_MESSAGE, REMINDERS_CALLBACK_HANDLER_NAME)

        deleted: list[str] = []
        for match in targets:
            ok = await self._reminders_service.delete_reminder(match.reminder_id)
            if not ok:
                logger.warning(
                    "reminders_callback_delete_failed deleted_before=%s",
                    len(deleted),
                )
                return _reply(REMINDERS_FAILED_MESSAGE, REMINDERS_CALLBACK_HANDLER_NAME)
            deleted.append(match.name)

        if self._list_memory is not None:
            self._list_memory.clear(callback.user_id, callback.chat_id)

        if len(deleted) == 1:
            return _reply(
                REMINDERS_DELETED_MESSAGE.format(name=deleted[0]),
                REMINDERS_CALLBACK_HANDLER_NAME,
            )
        return _reply(
            REMINDERS_DELETED_ALL_MESSAGE.format(count=len(deleted)),
            REMINDERS_CALLBACK_HANDLER_NAME,
        )


async def _execute_action(
    reminders_service: RemindersService,
    action: ReminderAction,
    match: ReminderMatch,
    new_title: str | None = None,
    new_due: datetime | None = None,
    *,
    now: datetime,
    provider: str = REMINDERS_HANDLER_NAME,
) -> AgentResponse:
    ok = False
    if action is ReminderAction.COMPLETE:
        ok = await reminders_service.complete_reminder(match.reminder_id)
        if ok:
            return _reply(REMINDERS_COMPLETED_MESSAGE.format(name=match.name), provider)
    elif action is ReminderAction.DELETE:
        ok = await reminders_service.delete_reminder(match.reminder_id)
        if ok:
            return _reply(REMINDERS_DELETED_MESSAGE.format(name=match.name), provider)
    elif action is ReminderAction.UPDATE:
        if new_due is not None:
            ok = await reminders_service.update_reminder_due(match.reminder_id, new_due)
            if ok:
                when = f"{new_due.day} {new_due.strftime('%b %Y, %H:%M')}"
                return _reply(
                    REMINDERS_RESCHEDULED_MESSAGE.format(name=match.name, when=when),
                    provider,
                )
        title = (new_title or "").strip()
        if not title:
            return _reply(REMINDERS_UPDATE_MISSING_TITLE_MESSAGE, provider)
        ok = await reminders_service.update_reminder(match.reminder_id, title)
        if ok:
            return _reply(
                REMINDERS_UPDATED_MESSAGE.format(old_name=match.name, new_name=title),
                provider,
            )

    logger.warning(
        "reminders_action_failed action=%s reminder_id=%s",
        action.value,
        match.reminder_id,
    )
    return _reply(REMINDERS_FAILED_MESSAGE, provider)


def _to_matches(raw: list[dict[str, str]]) -> list[ReminderMatch]:
    matches: list[ReminderMatch] = []
    for item in raw:
        reminder_id = (item.get("id") or "").strip()
        name = (item.get("name") or "").strip() or "Untitled"
        due = (item.get("due") or "").strip() or None
        if not reminder_id:
            continue
        matches.append(ReminderMatch(reminder_id=reminder_id, name=name, due=due))
    return matches


def _reply(text: str, provider: str = REMINDERS_HANDLER_NAME) -> AgentResponse:
    return AgentResponse(text=text, provider=provider)


def _request_label(request: ReminderRequest) -> str:
    if request.query:
        return request.query
    if request.due_filter == "past":
        return "past due"
    return "reminders"


def _none_found_message(request: ReminderRequest) -> str:
    if request.due_filter == "past" and not request.query:
        return REMINDERS_NONE_OVERDUE_MESSAGE
    if request.due_filter == "past":
        return REMINDERS_NONE_FOUND_MESSAGE.format(
            query=f"{request.query} (past due)"
        )
    return REMINDERS_NONE_FOUND_MESSAGE.format(
        query=request.query or "your incomplete reminders"
    )


def _browse_intro(request: ReminderRequest, *, total: int, shown: int) -> str:
    plural = "" if total == 1 else "s"
    if request.due_filter == "past" and not request.query:
        return REMINDERS_BROWSE_OVERDUE_INTRO.format(total=total, shown=shown, s=plural)
    if request.query:
        return REMINDERS_BROWSE_SEARCH_INTRO.format(
            total=total,
            shown=shown,
            s=plural,
            query=request.query,
        )
    return REMINDERS_BROWSE_LIST_INTRO.format(total=total, shown=shown, s=plural)


def _format_match(match: ReminderMatch, context: RequestContext) -> str:
    if not match.due:
        return match.name
    tz = _context_tz(context)
    return f"{match.name} · {format_reminder_due(match.due, tz=tz)}"


def _context_tz(context: RequestContext) -> ZoneInfo | None:
    try:
        return ZoneInfo(context.timezone)
    except Exception:
        tz = context.current_datetime.tzinfo
        return tz if isinstance(tz, ZoneInfo) else None


def _render_delete_all_confirm(
    matches: list[ReminderMatch],
    context: RequestContext,
) -> str:
    preview = matches[:REMINDERS_PREVIEW_LIMIT]
    listing = "\n".join(f"• {_format_match(match, context)}" for match in preview)
    if len(matches) > len(preview):
        listing = f"{listing}\n… and {len(matches) - len(preview)} more"
    return REMINDERS_DELETE_ALL_CONFIRM_PROMPT.format(count=len(matches), list=listing)


def _confirm_delete_buttons(token: str) -> tuple[ResponseButton, ...]:
    return (
        ResponseButton(
            label=REMINDERS_CONFIRM_BUTTON_LABEL,
            callback_data=build_callback_data(CallbackAction.REMINDER_CONFIRM, token),
        ),
        ResponseButton(
            label=REMINDERS_CANCEL_BUTTON_LABEL,
            callback_data=build_callback_data(CallbackAction.REMINDER_CANCEL, token),
        ),
    )


def _action_menu_buttons(token: str) -> tuple[ResponseButton, ...]:
    return (
        ResponseButton(
            label=REMINDERS_ACTION_DELETE_LABEL,
            callback_data=build_callback_data(CallbackAction.REMINDER_DELETE, token),
        ),
        ResponseButton(
            label=REMINDERS_ACTION_RENAME_LABEL,
            callback_data=build_callback_data(CallbackAction.REMINDER_RENAME, token),
        ),
        ResponseButton(
            label=REMINDERS_ACTION_RESCHEDULE_LABEL,
            callback_data=build_callback_data(CallbackAction.REMINDER_RESCHEDULE, token),
        ),
        ResponseButton(
            label=REMINDERS_CANCEL_BUTTON_LABEL,
            callback_data=build_callback_data(CallbackAction.REMINDER_CANCEL, token),
        ),
    )


def _truncate(value: str, limit: int) -> str:
    text = value.strip()
    if len(text) <= limit:
        return text
    return f"{text[: max(1, limit - 1)].rstrip()}…"
