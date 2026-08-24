import logging

from nova_agent.config.constants import (
    NOTES_CALLBACK_HANDLER_NAME,
    NOTES_DELETE_ALL_BUTTON_LABEL,
    NOTES_DELETE_ALL_CONFIRM_PROMPT,
    NOTES_DELETE_CONFIRM_BUTTON_LABEL,
    NOTES_DELETE_CONFIRM_PROMPT,
    NOTES_DELETE_DECLINED_MESSAGE,
    NOTES_DELETE_FAILED_MESSAGE,
    NOTES_DELETE_HINT,
    NOTES_DELETE_KEEP_BUTTON_LABEL,
    NOTES_DELETE_SELECT_BUTTON_LABEL,
    NOTES_DELETED_ALL_MESSAGE,
    NOTES_DELETED_MESSAGE,
    NOTES_HANDLER_NAME,
    NOTES_LIST_HEADER,
    NOTES_NONE_FOUND_MESSAGE,
    NOTES_QUERY_UNCLEAR_MESSAGE,
    NOTES_UNAVAILABLE_MESSAGE,
)
from nova_agent.models.callback import CallbackAction, IncomingCallback, build_callback_data
from nova_agent.models.context import RequestContext
from nova_agent.models.message import IncomingMessage
from nova_agent.models.notes import NoteMatch
from nova_agent.models.response import AgentResponse, ResponseButton
from nova_agent.services.notes.base import BaseNotesService
from nova_agent.services.notes.query import NotesRequest, parse_notes_request
from nova_agent.services.notes.state import PendingNoteDeletionStore

logger = logging.getLogger(__name__)


class NotesHandler:
    """Lists and deletes Notion notes by topic — never invents results."""

    def __init__(
        self,
        notes_service: BaseNotesService,
        pending_deletions: PendingNoteDeletionStore,
    ) -> None:
        self._notes_service = notes_service
        self._pending_deletions = pending_deletions

    async def handle(self, message: IncomingMessage, context: RequestContext) -> AgentResponse:
        logger.info("notes_handler_started")
        request = parse_notes_request(message.text)
        if request is None or not request.query:
            return _reply(NOTES_QUERY_UNCLEAR_MESSAGE)
        return await self.handle_request(request, context)

    async def handle_request(
        self,
        request: NotesRequest,
        context: RequestContext,
    ) -> AgentResponse:
        """Search or delete for an already-interpreted request.

        The agent router reads the topic out of the sentence itself and calls
        this directly, which is strictly better than the regex in ``handle``;
        that path stays for callers that only have raw text.
        """
        if not request.query:
            return _reply(NOTES_QUERY_UNCLEAR_MESSAGE)

        matches = await self._notes_service.find_notes(request.query)
        if not matches:
            logger.info("notes_handler_none_found")
            return _reply(NOTES_NONE_FOUND_MESSAGE.format(query=request.query))

        if request.delete:
            return self._propose_deletion(request.query, matches, context)

        return self._present_matches(request.query, matches, context)

    def _present_matches(
        self,
        query: str,
        matches: list[NoteMatch],
        context: RequestContext,
    ) -> AgentResponse:
        pending = self._pending_deletions.reserve(
            query=query,
            matches=matches,
            user_id=context.user_id,
            chat_id=context.chat_id,
            selected_index=0 if len(matches) == 1 else None,
        )
        lines = [NOTES_LIST_HEADER, ""]
        lines.extend(f"• {match.title}" for match in matches)
        lines.extend(["", NOTES_DELETE_HINT])
        buttons = (
            _delete_confirm_buttons(pending.token)
            if len(matches) == 1
            else _delete_pick_buttons(pending.token, matches)
        )
        logger.info("notes_handler_listed count=%s", len(matches))
        return AgentResponse(
            text="\n".join(lines),
            provider=NOTES_HANDLER_NAME,
            buttons=buttons,
            buttons_per_row=1,
        )

    def _propose_deletion(
        self,
        query: str,
        matches: list[NoteMatch],
        context: RequestContext,
    ) -> AgentResponse:
        if len(matches) == 1:
            pending = self._pending_deletions.reserve(
                query=query,
                matches=matches,
                user_id=context.user_id,
                chat_id=context.chat_id,
                selected_index=0,
            )
            logger.info("notes_handler_delete_awaiting_confirmation count=1")
            return AgentResponse(
                text=NOTES_DELETE_CONFIRM_PROMPT.format(title=matches[0].title),
                provider=NOTES_HANDLER_NAME,
                buttons=_delete_confirm_buttons(pending.token),
            )

        pending = self._pending_deletions.reserve(
            query=query,
            matches=matches,
            user_id=context.user_id,
            chat_id=context.chat_id,
            delete_all=True,
        )
        logger.info("notes_handler_delete_all_awaiting_confirmation count=%s", len(matches))
        return AgentResponse(
            text=_render_delete_all_confirm(matches),
            provider=NOTES_HANDLER_NAME,
            buttons=_delete_confirm_buttons(pending.token),
        )


class NotesCallbackHandler:
    """Applies note delete confirmation taps."""

    def __init__(
        self,
        notes_service: BaseNotesService,
        pending_deletions: PendingNoteDeletionStore,
    ) -> None:
        self._notes_service = notes_service
        self._pending_deletions = pending_deletions

    async def handle(self, callback: IncomingCallback, context: RequestContext) -> AgentResponse:
        _ = context
        logger.info("notes_callback_started action=%s", callback.action.value)

        if callback.action is CallbackAction.NOTE_DELETE_SELECT:
            return self._select(callback)
        if callback.action is CallbackAction.NOTE_DELETE_ALL:
            return self._confirm_all(callback)
        if callback.action in {
            CallbackAction.NOTE_DELETE_CONFIRM,
            CallbackAction.NOTE_DELETE_DECLINE,
        }:
            return await self._finish(callback)

        logger.warning("notes_callback_unexpected_action action=%s", callback.action.value)
        return _reply(NOTES_UNAVAILABLE_MESSAGE, NOTES_CALLBACK_HANDLER_NAME)

    def _select(self, callback: IncomingCallback) -> AgentResponse:
        if callback.option is None:
            return _reply(NOTES_UNAVAILABLE_MESSAGE, NOTES_CALLBACK_HANDLER_NAME)
        pending = self._pending_deletions.select(
            token=callback.token,
            user_id=callback.user_id,
            chat_id=callback.chat_id,
            index=callback.option,
        )
        if pending is None or not pending.targets():
            return _reply(NOTES_UNAVAILABLE_MESSAGE, NOTES_CALLBACK_HANDLER_NAME)
        title = pending.targets()[0].title
        return AgentResponse(
            text=NOTES_DELETE_CONFIRM_PROMPT.format(title=title),
            provider=NOTES_CALLBACK_HANDLER_NAME,
            buttons=_delete_confirm_buttons(pending.token),
        )

    def _confirm_all(self, callback: IncomingCallback) -> AgentResponse:
        pending = self._pending_deletions.mark_delete_all(
            token=callback.token,
            user_id=callback.user_id,
            chat_id=callback.chat_id,
        )
        if pending is None:
            return _reply(NOTES_UNAVAILABLE_MESSAGE, NOTES_CALLBACK_HANDLER_NAME)
        return AgentResponse(
            text=_render_delete_all_confirm(pending.matches),
            provider=NOTES_CALLBACK_HANDLER_NAME,
            buttons=_delete_confirm_buttons(pending.token),
        )

    async def _finish(self, callback: IncomingCallback) -> AgentResponse:
        pending = self._pending_deletions.claim(
            token=callback.token,
            user_id=callback.user_id,
            chat_id=callback.chat_id,
        )
        if pending is None:
            return _reply(NOTES_UNAVAILABLE_MESSAGE, NOTES_CALLBACK_HANDLER_NAME)

        if callback.action is CallbackAction.NOTE_DELETE_DECLINE:
            return _reply(NOTES_DELETE_DECLINED_MESSAGE, NOTES_CALLBACK_HANDLER_NAME)

        targets = pending.targets()
        if not targets:
            return _reply(NOTES_DELETE_FAILED_MESSAGE, NOTES_CALLBACK_HANDLER_NAME)

        deleted: list[str] = []
        for match in targets:
            ok = await self._notes_service.delete_note(match.note_id)
            if not ok:
                logger.warning("notes_callback_delete_failed deleted_before=%s", len(deleted))
                return _reply(NOTES_DELETE_FAILED_MESSAGE, NOTES_CALLBACK_HANDLER_NAME)
            deleted.append(match.title)

        if len(deleted) == 1:
            return _reply(
                NOTES_DELETED_MESSAGE.format(title=deleted[0]),
                NOTES_CALLBACK_HANDLER_NAME,
            )
        return _reply(
            NOTES_DELETED_ALL_MESSAGE.format(count=len(deleted)),
            NOTES_CALLBACK_HANDLER_NAME,
        )


def _reply(text: str, provider: str = NOTES_HANDLER_NAME) -> AgentResponse:
    return AgentResponse(text=text, provider=provider)


def _render_delete_all_confirm(matches: list[NoteMatch]) -> str:
    listing = "\n".join(f"• {match.title}" for match in matches)
    return NOTES_DELETE_ALL_CONFIRM_PROMPT.format(count=len(matches), list=listing)


def _delete_confirm_buttons(token: str) -> tuple[ResponseButton, ...]:
    return (
        ResponseButton(
            label=NOTES_DELETE_CONFIRM_BUTTON_LABEL,
            callback_data=build_callback_data(CallbackAction.NOTE_DELETE_CONFIRM, token),
        ),
        ResponseButton(
            label=NOTES_DELETE_KEEP_BUTTON_LABEL,
            callback_data=build_callback_data(CallbackAction.NOTE_DELETE_DECLINE, token),
        ),
    )


def _delete_pick_buttons(token: str, matches: list[NoteMatch]) -> tuple[ResponseButton, ...]:
    buttons = [
        ResponseButton(
            label=NOTES_DELETE_SELECT_BUTTON_LABEL.format(title=_truncate(match.title, 40)),
            callback_data=build_callback_data(
                CallbackAction.NOTE_DELETE_SELECT,
                token,
                index=index,
            ),
        )
        for index, match in enumerate(matches)
    ]
    if len(matches) > 1:
        buttons.append(
            ResponseButton(
                label=NOTES_DELETE_ALL_BUTTON_LABEL,
                callback_data=build_callback_data(CallbackAction.NOTE_DELETE_ALL, token),
            )
        )
    buttons.append(
        ResponseButton(
            label=NOTES_DELETE_KEEP_BUTTON_LABEL,
            callback_data=build_callback_data(CallbackAction.NOTE_DELETE_DECLINE, token),
        )
    )
    return tuple(buttons)


def _truncate(value: str, limit: int) -> str:
    text = value.strip()
    if len(text) <= limit:
        return text
    return f"{text[: max(1, limit - 1)].rstrip()}…"
