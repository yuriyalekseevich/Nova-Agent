from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from nova_agent.config.constants import (
    NOTES_DELETE_CONFIRM_BUTTON_LABEL,
    NOTES_DELETED_MESSAGE,
    NOTES_LIST_HEADER,
    NOTES_NONE_FOUND_MESSAGE,
)
from nova_agent.models.callback import CallbackAction, IncomingCallback, parse_callback_data
from nova_agent.models.context import RequestContext
from nova_agent.models.message import IncomingMessage
from nova_agent.models.notes import NoteMatch
from nova_agent.services.notes.handlers import NotesCallbackHandler, NotesHandler
from nova_agent.services.notes.state import PendingNoteDeletionStore

KYIV = ZoneInfo("Europe/Kyiv")
USER_ID = 42
CHAT_ID = 77


class _StubNotesService:
    def __init__(self, matches: list[NoteMatch] | None = None) -> None:
        self._matches = matches or []
        self.deleted: list[str] = []
        self.find_queries: list[str] = []

    async def create_note(self, title: str, body: str = "") -> bool:
        _ = (title, body)
        return True

    async def find_notes(self, query: str, *, limit: int = 8) -> list[NoteMatch]:
        self.find_queries.append(query)
        needle = query.casefold()
        return [m for m in self._matches if needle in m.title.casefold()][:limit]

    async def delete_note(self, note_id: str) -> bool:
        self.deleted.append(note_id)
        return True


def _context() -> RequestContext:
    return RequestContext(
        user_id=USER_ID,
        chat_id=CHAT_ID,
        current_datetime=datetime(2026, 7, 31, 20, 50, tzinfo=KYIV),
        timezone="Europe/Kyiv",
    )


@pytest.mark.asyncio
async def test_list_notes_searches_the_notes_service_and_offers_delete() -> None:
    service = _StubNotesService(
        [
            NoteMatch(
                note_id="note-1",
                title="Start reading Atomic Habits on Monday",
            )
        ]
    )
    handler = NotesHandler(notes_service=service, pending_deletions=PendingNoteDeletionStore())

    response = await handler.handle(
        message=IncomingMessage(
            user_id=USER_ID,
            chat_id=CHAT_ID,
            text="do i have notes about atomic habits book?",
        ),
        context=_context(),
    )

    assert NOTES_LIST_HEADER in response.text
    assert "Atomic Habits" in response.text
    assert service.find_queries
    assert "atomic habits" in service.find_queries[0].casefold()
    assert response.buttons
    assert response.buttons[0].label == NOTES_DELETE_CONFIRM_BUTTON_LABEL
    callback = parse_callback_data(USER_ID, CHAT_ID, response.buttons[0].callback_data)
    assert callback.action is CallbackAction.NOTE_DELETE_CONFIRM


@pytest.mark.asyncio
async def test_list_notes_reports_none_found_honestly() -> None:
    handler = NotesHandler(
        notes_service=_StubNotesService([]),
        pending_deletions=PendingNoteDeletionStore(),
    )

    response = await handler.handle(
        message=IncomingMessage(
            user_id=USER_ID,
            chat_id=CHAT_ID,
            text="do i have notes about atomic habits?",
        ),
        context=_context(),
    )

    assert response.text == NOTES_NONE_FOUND_MESSAGE.format(query="atomic habits")
    assert response.buttons == ()


@pytest.mark.asyncio
async def test_delete_notes_request_confirms_then_deletes() -> None:
    service = _StubNotesService(
        [NoteMatch(note_id="note-1", title="Start reading Atomic Habits on Monday")]
    )
    store = PendingNoteDeletionStore()
    handler = NotesHandler(notes_service=service, pending_deletions=store)
    callback_handler = NotesCallbackHandler(notes_service=service, pending_deletions=store)

    propose = await handler.handle(
        message=IncomingMessage(
            user_id=USER_ID,
            chat_id=CHAT_ID,
            text="remove notes about atomic habits",
        ),
        context=_context(),
    )
    confirm = parse_callback_data(USER_ID, CHAT_ID, propose.buttons[0].callback_data)

    result = await callback_handler.handle(
        callback=IncomingCallback(
            user_id=USER_ID,
            chat_id=CHAT_ID,
            action=confirm.action,
            token=confirm.token,
        ),
        context=_context(),
    )

    assert result.text == NOTES_DELETED_MESSAGE.format(
        title="Start reading Atomic Habits on Monday"
    )
    assert service.deleted == ["note-1"]
