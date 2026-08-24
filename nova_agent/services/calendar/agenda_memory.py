import logging
from collections.abc import Callable, Sequence
from datetime import datetime, timedelta, timezone

from nova_agent.models.calendar import CalendarEventMatch, TimeWindow

logger = logging.getLogger(__name__)

DEFAULT_TTL_SECONDS = 1800.0
DEFAULT_MAX_ENTRIES = 500


class AgendaSnapshot:
    """The last agenda the user was shown in a chat, for follow-up commands."""

    __slots__ = ("user_id", "chat_id", "matches", "window", "expires_at")

    def __init__(
        self,
        user_id: int,
        chat_id: int,
        matches: Sequence[CalendarEventMatch],
        window: TimeWindow,
        expires_at: datetime,
    ) -> None:
        self.user_id = user_id
        self.chat_id = chat_id
        self.matches = list(matches)
        self.window = window
        self.expires_at = expires_at

    def is_expired(self, now: datetime) -> bool:
        return now >= self.expires_at


class LastAgendaStore:
    """Remembers the most recent listed events per conversation.

    Lets the user say "remove it", "delete this", or "cancel them all" without
    re-stating titles or dates. State is per-process and TTL-bounded.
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
        self._entries: dict[tuple[int, int], AgendaSnapshot] = {}

    def remember(
        self,
        user_id: int,
        chat_id: int,
        matches: Sequence[CalendarEventMatch],
        window: TimeWindow,
    ) -> AgendaSnapshot:
        now = self._clock()
        self._purge_expired(now)
        self._enforce_capacity()
        snapshot = AgendaSnapshot(
            user_id=user_id,
            chat_id=chat_id,
            matches=matches,
            window=window,
            expires_at=now + self._ttl,
        )
        self._entries[(user_id, chat_id)] = snapshot
        logger.debug(
            "agenda_memory_remembered match_count=%s expires_at=%s",
            len(matches),
            snapshot.expires_at.isoformat(timespec="seconds"),
        )
        return snapshot

    def peek(self, user_id: int, chat_id: int) -> AgendaSnapshot | None:
        key = (user_id, chat_id)
        snapshot = self._entries.get(key)
        if snapshot is None:
            return None
        if snapshot.is_expired(self._clock()):
            del self._entries[key]
            logger.debug("agenda_memory_expired")
            return None
        return snapshot

    def clear(self, user_id: int, chat_id: int) -> None:
        self._entries.pop((user_id, chat_id), None)

    def has_context(self, user_id: int, chat_id: int) -> bool:
        return self.peek(user_id, chat_id) is not None

    def _purge_expired(self, now: datetime) -> None:
        expired = [key for key, entry in self._entries.items() if entry.is_expired(now)]
        for key in expired:
            del self._entries[key]

    def _enforce_capacity(self) -> None:
        while len(self._entries) >= self._max_entries:
            oldest_key = min(self._entries, key=lambda key: self._entries[key].expires_at)
            del self._entries[oldest_key]
            logger.warning("agenda_memory_evicted_at_capacity max_entries=%s", self._max_entries)
