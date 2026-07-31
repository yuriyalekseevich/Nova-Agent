import logging
import secrets
from collections.abc import Callable, Sequence
from datetime import datetime, timedelta, timezone

from nova_agent.models.notes import NoteMatch, PendingNoteDeletion

logger = logging.getLogger(__name__)

TOKEN_BYTES = 16
DEFAULT_TTL_SECONDS = 900.0
DEFAULT_MAX_ENTRIES = 500


class PendingNoteDeletionStore:
    """In-memory registry of note delete candidates waiting for a button press."""

    def __init__(
        self,
        ttl_seconds: float = DEFAULT_TTL_SECONDS,
        max_entries: int = DEFAULT_MAX_ENTRIES,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be positive")
        if max_entries <= 0:
            raise ValueError("max_entries must be positive")

        self._ttl = timedelta(seconds=ttl_seconds)
        self._max_entries = max_entries
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._entries: dict[str, PendingNoteDeletion] = {}

    @property
    def pending_count(self) -> int:
        return len(self._entries)

    def reserve(
        self,
        query: str,
        matches: Sequence[NoteMatch],
        user_id: int,
        chat_id: int,
        selected_index: int | None = None,
        *,
        delete_all: bool = False,
    ) -> PendingNoteDeletion:
        if not matches:
            raise ValueError("matches must not be empty")

        now = self._clock()
        self._purge_expired(now)
        self._enforce_capacity()

        pending = PendingNoteDeletion(
            token=secrets.token_urlsafe(TOKEN_BYTES),
            user_id=user_id,
            chat_id=chat_id,
            query=query,
            matches=list(matches),
            selected_index=selected_index,
            delete_all=delete_all,
            expires_at=now + self._ttl,
        )
        self._entries[pending.token] = pending
        logger.info(
            "pending_note_deletion_reserved match_count=%s delete_all=%s",
            len(matches),
            delete_all,
        )
        return pending

    def select(
        self,
        token: str,
        user_id: int,
        chat_id: int,
        index: int,
    ) -> PendingNoteDeletion | None:
        pending = self.peek(token=token, user_id=user_id, chat_id=chat_id)
        if pending is None:
            return None
        if index < 0 or index >= len(pending.matches):
            return None
        updated = pending.model_copy(update={"selected_index": index, "delete_all": False})
        self._entries[token] = updated
        return updated

    def mark_delete_all(
        self,
        token: str,
        user_id: int,
        chat_id: int,
    ) -> PendingNoteDeletion | None:
        pending = self.peek(token=token, user_id=user_id, chat_id=chat_id)
        if pending is None:
            return None
        updated = pending.model_copy(update={"delete_all": True, "selected_index": None})
        self._entries[token] = updated
        return updated

    def peek(self, token: str, user_id: int, chat_id: int) -> PendingNoteDeletion | None:
        pending = self._entries.get(token)
        if pending is None:
            return None
        if not pending.belongs_to(user_id=user_id, chat_id=chat_id):
            return None
        if pending.is_expired(self._clock()):
            del self._entries[token]
            return None
        return pending

    def claim(self, token: str, user_id: int, chat_id: int) -> PendingNoteDeletion | None:
        pending = self._entries.pop(token, None)
        if pending is None:
            return None
        if not pending.belongs_to(user_id=user_id, chat_id=chat_id):
            return None
        if pending.is_expired(self._clock()):
            return None
        return pending

    def _purge_expired(self, now: datetime) -> None:
        expired = [token for token, entry in self._entries.items() if entry.is_expired(now)]
        for token in expired:
            del self._entries[token]

    def _enforce_capacity(self) -> None:
        while len(self._entries) >= self._max_entries:
            oldest = min(self._entries.values(), key=lambda entry: entry.expires_at)
            del self._entries[oldest.token]
