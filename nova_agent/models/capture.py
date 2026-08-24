from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, field_validator

from nova_agent.config.constants import (
    CAPTURE_CONFIRMATION_MAX_LENGTH,
    CAPTURE_SUMMARY_MAX_LENGTH,
)
from nova_agent.models.callback import TOKEN_PATTERN


class CaptureCategory(StrEnum):
    """Suggested destination for a capture draft before the user confirms."""

    TASK = "task"
    EVENT = "event"
    NOTE = "note"
    AMBIGUOUS = "ambiguous"


class NotionCategory(StrEnum):
    """Target Notion database category when the user saves a note."""

    DEFAULT = "default"
    IDEA = "idea"
    BOOKMARK = "bookmark"
    FITNESS = "fitness"
    TRAVEL = "travel"
    KNOWLEDGE = "knowledge"
    SPENDS = "spends"


class CaptureDraft(BaseModel):
    """Core information the user asked us to remember, before triage.

    ``extracted_date`` is optional: many notes have no temporal entity. When
    present it must be timezone-aware so display and later Event conversion
    share the same instant semantics as calendar drafts.

    ``confirmation_text`` is the multilingual confirmation the model wrote for
    the user; the handler shows it instead of a fixed English triage card.
    """

    model_config = ConfigDict(frozen=True)

    summary: str = Field(min_length=1, max_length=CAPTURE_SUMMARY_MAX_LENGTH)
    extracted_date: datetime | None = None
    suggested_category: CaptureCategory = CaptureCategory.AMBIGUOUS
    notion_category: NotionCategory = NotionCategory.DEFAULT
    confirmation_text: str = Field(min_length=1, max_length=CAPTURE_CONFIRMATION_MAX_LENGTH)
    amount: float | None = None
    currency: str | None = None
    place: str | None = None
    expense_type: str | None = None
    note: str | None = None

    @field_validator("extracted_date")
    @classmethod
    def _reject_naive_extracted_date(cls, value: datetime | None) -> datetime | None:
        if value is not None and value.utcoffset() is None:
            raise ValueError("extracted_date must be timezone-aware")
        return value


class PendingCapture(BaseModel):
    """A capture draft awaiting triage, addressed by an opaque token.

    ``user_id`` and ``chat_id`` bind the draft to the conversation that produced
    it, matching the calendar confirmation loop.
    """

    model_config = ConfigDict(frozen=True)

    token: str = Field(pattern=TOKEN_PATTERN.pattern)
    user_id: int
    chat_id: int
    draft: CaptureDraft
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
