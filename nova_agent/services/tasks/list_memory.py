import logging
from collections.abc import Callable, Sequence
from datetime import datetime, timedelta, timezone
from typing import Literal

from nova_agent.models.reminders import ReminderMatch

logger = logging.getLogger(__name__)

DEFAULT_TTL_SECONDS = 1800.0
DEFAULT_MAX_ENTRIES = 500

ReminderDueFilter = Literal["past"]


class RemindersSnapshot:
    """The last reminder list shown in a chat, for follow-up commands."""

    __slots__ = ("user_id", "chat_id", "matches", "due_filter", "expires_at")

    def __init__(
        self,
        user_id: int,
        chat_id: int,
        matches: Sequence[ReminderMatch],
        expires_at: datetime,
        due_filter: ReminderDueFilter | None = None,
    ) -> None:
        self.user_id = user_id
        self.chat_id = chat_id
        self.matches = list(matches)
        self.due_filter = due_filter
        self.expires_at = expires_at

    def is_expired(self, now: datetime) -> bool:
        return now >= self.expires_at


class LastRemindersStore:
    """Remembers the most recent listed reminders per conversation.

    Lets the user say "delete it", paste a listed title, or name a fragment
    from a title when the preview doesn't include the reminder they want.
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
        self._entries: dict[tuple[int, int], RemindersSnapshot] = {}

    def remember(
        self,
        user_id: int,
        chat_id: int,
        matches: Sequence[ReminderMatch],
        *,
        due_filter: ReminderDueFilter | None = None,
    ) -> RemindersSnapshot:
        now = self._clock()
        self._purge_expired(now)
        self._enforce_capacity()
        snapshot = RemindersSnapshot(
            user_id=user_id,
            chat_id=chat_id,
            matches=matches,
            due_filter=due_filter,
            expires_at=now + self._ttl,
        )
        self._entries[(user_id, chat_id)] = snapshot
        logger.info(
            "reminders_memory_remembered match_count=%s due_filter=%s expires_at=%s",
            len(matches),
            due_filter,
            snapshot.expires_at.isoformat(timespec="seconds"),
        )
        return snapshot

    def peek(self, user_id: int, chat_id: int) -> RemindersSnapshot | None:
        key = (user_id, chat_id)
        snapshot = self._entries.get(key)
        if snapshot is None:
            return None
        if snapshot.is_expired(self._clock()):
            del self._entries[key]
            logger.info("reminders_memory_expired")
            return None
        return snapshot

    def clear(self, user_id: int, chat_id: int) -> None:
        self._entries.pop((user_id, chat_id), None)

    def has_context(self, user_id: int, chat_id: int) -> bool:
        return self.peek(user_id, chat_id) is not None

    def matches_followup(self, user_id: int, chat_id: int, text: str) -> bool:
        """True when ``text`` looks like a title pasted from the last list."""
        snapshot = self.peek(user_id, chat_id)
        if snapshot is None or not snapshot.matches:
            return False
        return _match_remembered_title(text, snapshot.matches) is not None

    def _purge_expired(self, now: datetime) -> None:
        expired = [key for key, entry in self._entries.items() if entry.is_expired(now)]
        for key in expired:
            del self._entries[key]

    def _enforce_capacity(self) -> None:
        while len(self._entries) >= self._max_entries:
            oldest_key = min(self._entries, key=lambda key: self._entries[key].expires_at)
            del self._entries[oldest_key]
            logger.warning(
                "reminders_memory_evicted_at_capacity max_entries=%s",
                self._max_entries,
            )


def _match_remembered_title(text: str, matches: Sequence[ReminderMatch]) -> ReminderMatch | None:
    cleaned = " ".join(text.strip().split())
    if not cleaned:
        return None
    # Strip trailing "· due" display suffix from a pasted list line.
    title = cleaned.split("·", 1)[0].strip().casefold()
    if not title:
        return None
    for match in matches:
        name = match.name.casefold()
        if title == name or title in name or name in title:
            return match
    return None
