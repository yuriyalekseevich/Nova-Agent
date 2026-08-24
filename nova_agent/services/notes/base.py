from datetime import datetime
from typing import Protocol, runtime_checkable

from nova_agent.config.constants import NOTES_SEARCH_MAX_RESULTS
from nova_agent.models.notes import NoteMatch
from nova_agent.models.notion import NotionPage, SpendsPage


@runtime_checkable
class BaseNotesService(Protocol):
    """Capability for creating, finding and deleting notes in a cloud backend."""

    async def create_page(self, page: NotionPage) -> bool:
        """Write one typed row to the database its model is bound to."""
        ...

    async def create_spend(self, page: SpendsPage) -> bool:
        """Write a spend, dropping the optional note when the column is absent."""
        ...

    async def create_note(
        self,
        title: str,
        body: str = "",
        category: str = "default",
        *,
        amount: float | None = None,
        currency: str | None = None,
        place: str | None = None,
        expense_type: str | None = None,
        spend_date: datetime | None = None,
        note: str | None = None,
    ) -> bool:
        """Create a note. Returns ``True`` on success, ``False`` on failure."""
        ...

    async def find_notes(
        self,
        query: str,
        *,
        limit: int = NOTES_SEARCH_MAX_RESULTS,
    ) -> list[NoteMatch]:
        """Return notes whose title or body contains ``query``."""
        ...

    async def delete_note(self, note_id: str) -> bool:
        """Delete one note by id. Returns ``True`` on success."""
        ...
