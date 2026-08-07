from datetime import datetime
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from nova_agent.config.constants import CAPTURE_SUMMARY_MAX_LENGTH
from nova_agent.models.callback import TOKEN_PATTERN

ReminderAwaiting = Literal["title", "due"]


class ReminderAction(StrEnum):
    """Mutating / browse action the reminders workflow can apply."""

    COMPLETE = "complete"
    DELETE = "delete"
    UPDATE = "update"
    CHOOSE = "choose"


class ReminderMatch(BaseModel):
    """An Apple Reminder found by name and/or due-date search."""

    model_config = ConfigDict(frozen=True)

    reminder_id: str = Field(min_length=1)
    name: str = Field(min_length=1, max_length=CAPTURE_SUMMARY_MAX_LENGTH)
    due: str | None = Field(default=None, max_length=64)


class PendingReminderAction(BaseModel):
    """Reminder matches awaiting a selection / edit / confirmation button."""

    model_config = ConfigDict(frozen=True)

    token: str = Field(pattern=TOKEN_PATTERN.pattern)
    user_id: int
    chat_id: int
    query: str = Field(min_length=1, max_length=CAPTURE_SUMMARY_MAX_LENGTH)
    action: ReminderAction
    matches: list[ReminderMatch] = Field(min_length=1)
    new_title: str | None = Field(default=None, max_length=CAPTURE_SUMMARY_MAX_LENGTH)
    new_due: str | None = Field(default=None, max_length=64)
    selected_index: int | None = Field(default=None, ge=0, le=9)
    apply_all: bool = False
    awaiting: ReminderAwaiting | None = None
    expires_at: datetime

    @field_validator("expires_at")
    @classmethod
    def _reject_naive_expiry(cls, value: datetime) -> datetime:
        if value.utcoffset() is None:
            raise ValueError("expires_at must be timezone-aware")
        return value

    def is_expired(self, now: datetime) -> bool:
        return now >= self.expires_at

    def belongs_to(self, user_id: int, chat_id: int) -> bool:
        return self.user_id == user_id and self.chat_id == chat_id

    def selected(self) -> ReminderMatch | None:
        targets = self.targets()
        if len(targets) == 1:
            return targets[0]
        return None

    def targets(self) -> list[ReminderMatch]:
        if self.apply_all:
            return list(self.matches)
        if self.selected_index is None:
            if len(self.matches) == 1:
                return [self.matches[0]]
            return []
        if 0 <= self.selected_index < len(self.matches):
            return [self.matches[self.selected_index]]
        return []
