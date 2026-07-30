import logging
import secrets
from collections.abc import Callable, Sequence
from datetime import datetime, timedelta, timezone

from nova_agent.models.calendar import EventDraft, PendingEvent, TimeWindow

logger = logging.getLogger(__name__)

TOKEN_BYTES = 16
DEFAULT_TTL_SECONDS = 900.0
DEFAULT_MAX_ENTRIES = 500


class PendingEventStore:
    """In-memory registry of event drafts waiting for a button press.

    Four properties make the confirmation loop safe to expose in a chat:

    * tokens come from ``secrets``, so a draft cannot be guessed by a bystander;
    * ``claim`` only succeeds for the user and chat that created the draft, which
      matters in group chats where everyone can see the buttons;
    * ``claim`` removes the draft, so a double tap cannot create two events;
    * drafts expire and the store is capacity-bounded, so an abandoned
      conversation cannot pin event details in memory forever.

    ``peek`` / ``set_alternative_slots`` let conflict resolution enrich a draft
    without consuming it, so Find Alternatives can rewrite the keyboard while
    Book Anyway and Decline remain valid.

    Every method is synchronous and awaits nothing, so it runs to completion
    between event-loop steps; concurrent updates cannot interleave inside a claim.
    State is per-process and deliberately lost on restart - a stale draft is
    better re-stated by the user than silently booked later.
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
        self._entries: dict[str, PendingEvent] = {}

    @property
    def pending_count(self) -> int:
        return len(self._entries)

    def reserve(
        self,
        draft: EventDraft,
        user_id: int,
        chat_id: int,
        alternative_slots: Sequence[TimeWindow] | None = None,
    ) -> PendingEvent:
        """Store a draft under a fresh token and return the stored record."""
        now = self._clock()
        self._purge_expired(now)
        self._enforce_capacity()

        pending = PendingEvent(
            token=secrets.token_urlsafe(TOKEN_BYTES),
            user_id=user_id,
            chat_id=chat_id,
            draft=draft,
            expires_at=now + self._ttl,
            alternative_slots=list(alternative_slots) if alternative_slots is not None else None,
        )
        self._entries[pending.token] = pending
        logger.info(
            "pending_event_reserved expires_at=%s pending_count=%s",
            pending.expires_at.isoformat(timespec="seconds"),
            len(self._entries),
        )
        return pending

    def peek(self, token: str, user_id: int, chat_id: int) -> PendingEvent | None:
        """Return the draft without consuming it, or ``None`` if it cannot be used."""
        pending = self._entries.get(token)
        if pending is None:
            logger.warning("pending_event_peek_unknown_token")
            return None

        if not pending.belongs_to(user_id=user_id, chat_id=chat_id):
            logger.warning(
                "pending_event_peek_owner_mismatch owner_user_id=%s peek_user_id=%s",
                pending.user_id,
                user_id,
            )
            return None

        if pending.is_expired(self._clock()):
            del self._entries[token]
            logger.info("pending_event_peek_expired")
            return None

        return pending

    def set_alternative_slots(
        self,
        token: str,
        user_id: int,
        chat_id: int,
        slots: Sequence[TimeWindow],
    ) -> PendingEvent | None:
        """Attach free alternatives to a still-pending draft without consuming it."""
        pending = self.peek(token=token, user_id=user_id, chat_id=chat_id)
        if pending is None:
            return None

        updated = pending.model_copy(update={"alternative_slots": list(slots)})
        self._entries[token] = updated
        logger.info(
            "pending_event_alternatives_set count=%s pending_count=%s",
            len(slots),
            len(self._entries),
        )
        return updated

    def claim(self, token: str, user_id: int, chat_id: int) -> PendingEvent | None:
        """Take the draft for ``token`` if this user may act on it, else ``None``.

        A single lookup-and-delete, so the second of two concurrent claims for the
        same token always returns ``None``.
        """
        pending = self._entries.pop(token, None)
        if pending is None:
            logger.warning("pending_event_claim_unknown_token")
            return None

        if not pending.belongs_to(user_id=user_id, chat_id=chat_id):
            # Someone else's button. Drop the record rather than restore it: the
            # draft has been exposed, so it should not stay claimable.
            logger.warning(
                "pending_event_claim_owner_mismatch owner_user_id=%s claim_user_id=%s",
                pending.user_id,
                user_id,
            )
            return None

        if pending.is_expired(self._clock()):
            logger.info("pending_event_claim_expired")
            return None

        logger.info("pending_event_claimed pending_count=%s", len(self._entries))
        return pending

    def discard(self, token: str) -> None:
        """Forget a token, whether or not it is still there."""
        self._entries.pop(token, None)

    def _purge_expired(self, now: datetime) -> None:
        expired = [token for token, entry in self._entries.items() if entry.is_expired(now)]
        for token in expired:
            del self._entries[token]
        if expired:
            logger.info("pending_events_purged count=%s", len(expired))

    def _enforce_capacity(self) -> None:
        """Evict the drafts closest to expiry until there is room for one more."""
        while len(self._entries) >= self._max_entries:
            oldest = min(self._entries.values(), key=lambda entry: entry.expires_at)
            del self._entries[oldest.token]
            logger.warning("pending_event_evicted_at_capacity max_entries=%s", self._max_entries)
