import logging
import secrets
from collections.abc import Callable
from datetime import datetime, timedelta, timezone

from nova_agent.models.capture import CaptureDraft, PendingCapture

logger = logging.getLogger(__name__)

TOKEN_BYTES = 16
DEFAULT_TTL_SECONDS = 900.0
DEFAULT_MAX_ENTRIES = 500


class PendingCaptureStore:
    """In-memory registry of capture drafts waiting for triage.

    Mirrors ``PendingEventStore`` security properties:

    * tokens come from ``secrets``, so a draft cannot be guessed by a bystander;
    * ``claim`` / ``peek`` only succeed for the user and chat that created it;
    * ``claim`` removes the draft, so a double tap cannot save twice;
    * drafts expire and the store is capacity-bounded.

    ``peek`` lets Task/Event WIP callbacks keep the token claimable so the user
    can still choose Note after dismissing the alert.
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
        self._entries: dict[str, PendingCapture] = {}

    @property
    def pending_count(self) -> int:
        return len(self._entries)

    def reserve(
        self,
        draft: CaptureDraft,
        user_id: int,
        chat_id: int,
    ) -> PendingCapture:
        """Store a draft under a fresh token and return the stored record."""
        now = self._clock()
        self._purge_expired(now)
        self._enforce_capacity()
        self.discard_for_user(user_id, chat_id)

        pending = PendingCapture(
            token=secrets.token_urlsafe(TOKEN_BYTES),
            user_id=user_id,
            chat_id=chat_id,
            draft=draft,
            expires_at=now + self._ttl,
        )
        self._entries[pending.token] = pending
        logger.info(
            "pending_capture_reserved expires_at=%s pending_count=%s",
            pending.expires_at.isoformat(timespec="seconds"),
            len(self._entries),
        )
        return pending

    def peek(self, token: str, user_id: int, chat_id: int) -> PendingCapture | None:
        """Return the draft without consuming it, or ``None`` if it cannot be used."""
        pending = self._entries.get(token)
        if pending is None:
            logger.warning("pending_capture_peek_unknown_token")
            return None

        if not pending.belongs_to(user_id=user_id, chat_id=chat_id):
            logger.warning(
                "pending_capture_peek_owner_mismatch owner_user_id=%s peek_user_id=%s",
                pending.user_id,
                user_id,
            )
            return None

        if pending.is_expired(self._clock()):
            del self._entries[token]
            logger.info("pending_capture_peek_expired")
            return None

        return pending

    def claim(self, token: str, user_id: int, chat_id: int) -> PendingCapture | None:
        """Take the draft for ``token`` if this user may act on it, else ``None``."""
        pending = self._entries.pop(token, None)
        if pending is None:
            logger.warning("pending_capture_claim_unknown_token")
            return None

        if not pending.belongs_to(user_id=user_id, chat_id=chat_id):
            logger.warning(
                "pending_capture_claim_owner_mismatch owner_user_id=%s claim_user_id=%s",
                pending.user_id,
                user_id,
            )
            return None

        if pending.is_expired(self._clock()):
            logger.info("pending_capture_claim_expired")
            return None

        logger.info("pending_capture_claimed pending_count=%s", len(self._entries))
        return pending

    def discard(self, token: str) -> None:
        """Forget a token, whether or not it is still there."""
        self._entries.pop(token, None)

    def find_active(self, user_id: int, chat_id: int) -> PendingCapture | None:
        """Return the newest non-expired pending draft for this chat, if any."""
        now = self._clock()
        self._purge_expired(now)
        matches = [
            entry
            for entry in self._entries.values()
            if entry.belongs_to(user_id, chat_id) and not entry.is_expired(now)
        ]
        if not matches:
            return None
        return max(matches, key=lambda entry: entry.expires_at)

    def discard_for_user(self, user_id: int, chat_id: int) -> None:
        """Remove every pending draft owned by this chat."""
        tokens = [
            token
            for token, entry in self._entries.items()
            if entry.belongs_to(user_id, chat_id)
        ]
        for token in tokens:
            del self._entries[token]

    def _purge_expired(self, now: datetime) -> None:
        expired = [token for token, entry in self._entries.items() if entry.is_expired(now)]
        for token in expired:
            del self._entries[token]
        if expired:
            logger.info("pending_captures_purged count=%s", len(expired))

    def _enforce_capacity(self) -> None:
        """Evict the drafts closest to expiry until there is room for one more."""
        while len(self._entries) >= self._max_entries:
            oldest = min(self._entries.values(), key=lambda entry: entry.expires_at)
            del self._entries[oldest.token]
            logger.warning(
                "pending_capture_evicted_at_capacity max_entries=%s",
                self._max_entries,
            )
