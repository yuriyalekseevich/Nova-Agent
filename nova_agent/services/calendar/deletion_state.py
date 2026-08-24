import logging
import secrets
from collections.abc import Callable, Sequence
from datetime import datetime, timedelta, timezone

from nova_agent.models.calendar import CalendarEventMatch, PendingDeletion

logger = logging.getLogger(__name__)

TOKEN_BYTES = 16
DEFAULT_TTL_SECONDS = 900.0
DEFAULT_MAX_ENTRIES = 500


class PendingDeletionStore:
    """In-memory registry of delete candidates waiting for a button press.

    Same safety properties as ``PendingEventStore``: unguessable tokens, owner
    binding, one-shot ``claim``, TTL and capacity bounds.
    """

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
        self._entries: dict[str, PendingDeletion] = {}

    @property
    def pending_count(self) -> int:
        return len(self._entries)

    def reserve(
        self,
        query: str,
        matches: Sequence[CalendarEventMatch],
        user_id: int,
        chat_id: int,
        selected_index: int | None = None,
        *,
        delete_all: bool = False,
    ) -> PendingDeletion:
        """Store delete candidates under a fresh token."""
        if not matches:
            raise ValueError("matches must not be empty")

        now = self._clock()
        self._purge_expired(now)
        self._enforce_capacity()

        pending = PendingDeletion(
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
        logger.debug(
            "pending_deletion_reserved match_count=%s delete_all=%s expires_at=%s",
            len(matches),
            delete_all,
            pending.expires_at.isoformat(timespec="seconds"),
        )
        return pending

    def select(
        self,
        token: str,
        user_id: int,
        chat_id: int,
        index: int,
    ) -> PendingDeletion | None:
        """Record which match the user picked without consuming the token."""
        pending = self.peek(token=token, user_id=user_id, chat_id=chat_id)
        if pending is None:
            return None
        if index < 0 or index >= len(pending.matches):
            logger.warning("pending_deletion_select_invalid_index index=%s", index)
            return None

        updated = pending.model_copy(update={"selected_index": index, "delete_all": False})
        self._entries[token] = updated
        logger.debug("pending_deletion_selected index=%s", index)
        return updated

    def mark_delete_all(
        self,
        token: str,
        user_id: int,
        chat_id: int,
    ) -> PendingDeletion | None:
        """Switch the pending draft to bulk-delete without consuming the token."""
        pending = self.peek(token=token, user_id=user_id, chat_id=chat_id)
        if pending is None:
            return None

        updated = pending.model_copy(update={"delete_all": True, "selected_index": None})
        self._entries[token] = updated
        logger.debug("pending_deletion_marked_delete_all count=%s", len(updated.matches))
        return updated

    def peek(self, token: str, user_id: int, chat_id: int) -> PendingDeletion | None:
        pending = self._entries.get(token)
        if pending is None:
            logger.warning("pending_deletion_peek_unknown_token")
            return None

        if not pending.belongs_to(user_id=user_id, chat_id=chat_id):
            logger.warning(
                "pending_deletion_peek_owner_mismatch owner_user_id=%s peek_user_id=%s",
                pending.user_id,
                user_id,
            )
            return None

        if pending.is_expired(self._clock()):
            del self._entries[token]
            logger.debug("pending_deletion_peek_expired")
            return None

        return pending

    def claim(self, token: str, user_id: int, chat_id: int) -> PendingDeletion | None:
        pending = self._entries.pop(token, None)
        if pending is None:
            logger.warning("pending_deletion_claim_unknown_token")
            return None

        if not pending.belongs_to(user_id=user_id, chat_id=chat_id):
            logger.warning(
                "pending_deletion_claim_owner_mismatch owner_user_id=%s claim_user_id=%s",
                pending.user_id,
                user_id,
            )
            return None

        if pending.is_expired(self._clock()):
            logger.debug("pending_deletion_claim_expired")
            return None

        logger.debug("pending_deletion_claimed pending_count=%s", len(self._entries))
        return pending

    def discard(self, token: str) -> None:
        self._entries.pop(token, None)

    def _purge_expired(self, now: datetime) -> None:
        expired = [token for token, entry in self._entries.items() if entry.is_expired(now)]
        for token in expired:
            del self._entries[token]
        if expired:
            logger.debug("pending_deletions_purged count=%s", len(expired))

    def _enforce_capacity(self) -> None:
        while len(self._entries) >= self._max_entries:
            oldest = min(self._entries.values(), key=lambda entry: entry.expires_at)
            del self._entries[oldest.token]
            logger.warning(
                "pending_deletion_evicted_at_capacity max_entries=%s",
                self._max_entries,
            )
