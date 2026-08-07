import logging
import secrets
from collections.abc import Callable, Sequence
from datetime import datetime, timedelta, timezone

from nova_agent.models.reminders import (
    PendingReminderAction,
    ReminderAction,
    ReminderAwaiting,
    ReminderMatch,
)

logger = logging.getLogger(__name__)

TOKEN_BYTES = 16
DEFAULT_TTL_SECONDS = 900.0
DEFAULT_MAX_ENTRIES = 500


class PendingReminderActionStore:
    """In-memory registry of reminder action candidates waiting for a button press."""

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
        self._entries: dict[str, PendingReminderAction] = {}

    @property
    def pending_count(self) -> int:
        return len(self._entries)

    def reserve(
        self,
        query: str,
        matches: Sequence[ReminderMatch],
        user_id: int,
        chat_id: int,
        action: ReminderAction,
        new_title: str | None = None,
        new_due: str | None = None,
        *,
        selected_index: int | None = None,
        apply_all: bool = False,
        awaiting: ReminderAwaiting | None = None,
    ) -> PendingReminderAction:
        if not matches:
            raise ValueError("matches must not be empty")
        if (
            action is ReminderAction.UPDATE
            and awaiting is None
            and not (new_title or "").strip()
            and not (new_due or "").strip()
        ):
            raise ValueError("new_title, new_due, or awaiting is required for update actions")

        now = self._clock()
        self._purge_expired(now)
        self._enforce_capacity()
        self._drop_user_awaiting(user_id, chat_id)

        pending = PendingReminderAction(
            token=secrets.token_urlsafe(TOKEN_BYTES),
            user_id=user_id,
            chat_id=chat_id,
            query=query,
            action=action,
            matches=list(matches),
            new_title=new_title.strip() if new_title else None,
            new_due=new_due.strip() if new_due else None,
            selected_index=selected_index,
            apply_all=apply_all,
            awaiting=awaiting,
            expires_at=now + self._ttl,
        )
        self._entries[pending.token] = pending
        logger.info(
            "pending_reminder_action_reserved action=%s match_count=%s apply_all=%s awaiting=%s",
            action.value,
            len(matches),
            apply_all,
            awaiting,
        )
        return pending

    def select(
        self,
        token: str,
        user_id: int,
        chat_id: int,
        index: int,
    ) -> PendingReminderAction | None:
        pending = self.peek(token=token, user_id=user_id, chat_id=chat_id)
        if pending is None:
            return None
        if index < 0 or index >= len(pending.matches):
            return None
        updated = pending.model_copy(
            update={"selected_index": index, "apply_all": False, "awaiting": None}
        )
        self._entries[token] = updated
        return updated

    def mark_apply_all(
        self,
        token: str,
        user_id: int,
        chat_id: int,
    ) -> PendingReminderAction | None:
        pending = self.peek(token=token, user_id=user_id, chat_id=chat_id)
        if pending is None:
            return None
        updated = pending.model_copy(
            update={"apply_all": True, "selected_index": None, "awaiting": None}
        )
        self._entries[token] = updated
        return updated

    def set_awaiting(
        self,
        token: str,
        user_id: int,
        chat_id: int,
        awaiting: ReminderAwaiting,
        *,
        action: ReminderAction | None = None,
    ) -> PendingReminderAction | None:
        pending = self.peek(token=token, user_id=user_id, chat_id=chat_id)
        if pending is None:
            return None
        updates: dict[str, object] = {"awaiting": awaiting}
        if action is not None:
            updates["action"] = action
        updated = pending.model_copy(update=updates)
        self._entries[token] = updated
        return updated

    def set_action(
        self,
        token: str,
        user_id: int,
        chat_id: int,
        action: ReminderAction,
    ) -> PendingReminderAction | None:
        pending = self.peek(token=token, user_id=user_id, chat_id=chat_id)
        if pending is None:
            return None
        updated = pending.model_copy(update={"action": action, "awaiting": None})
        self._entries[token] = updated
        return updated

    def find_awaiting(self, user_id: int, chat_id: int) -> PendingReminderAction | None:
        now = self._clock()
        self._purge_expired(now)
        for pending in self._entries.values():
            if (
                pending.belongs_to(user_id, chat_id)
                and pending.awaiting is not None
                and not pending.is_expired(now)
            ):
                return pending
        return None

    def has_awaiting(self, user_id: int, chat_id: int) -> bool:
        return self.find_awaiting(user_id, chat_id) is not None

    def peek(self, token: str, user_id: int, chat_id: int) -> PendingReminderAction | None:
        pending = self._entries.get(token)
        if pending is None:
            return None
        if not pending.belongs_to(user_id=user_id, chat_id=chat_id):
            return None
        if pending.is_expired(self._clock()):
            del self._entries[token]
            return None
        return pending

    def claim(self, token: str, user_id: int, chat_id: int) -> PendingReminderAction | None:
        pending = self._entries.pop(token, None)
        if pending is None:
            return None
        if not pending.belongs_to(user_id=user_id, chat_id=chat_id):
            return None
        if pending.is_expired(self._clock()):
            return None
        return pending

    def _drop_user_awaiting(self, user_id: int, chat_id: int) -> None:
        stale = [
            token
            for token, entry in self._entries.items()
            if entry.belongs_to(user_id, chat_id) and entry.awaiting is not None
        ]
        for token in stale:
            del self._entries[token]

    def _purge_expired(self, now: datetime) -> None:
        expired = [token for token, entry in self._entries.items() if entry.is_expired(now)]
        for token in expired:
            del self._entries[token]

    def _enforce_capacity(self) -> None:
        while len(self._entries) >= self._max_entries:
            oldest = min(self._entries.values(), key=lambda entry: entry.expires_at)
            del self._entries[oldest.token]
