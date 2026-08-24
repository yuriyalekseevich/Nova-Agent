"""Domain-specific drafts produced by isolated content parsers."""

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator

from nova_agent.config.constants import CAPTURE_SUMMARY_MAX_LENGTH


class SpendDraft(BaseModel):
    """Financial spend extracted from user text — Notion Spends only."""

    model_config = ConfigDict(frozen=True)

    summary: str = Field(min_length=1, max_length=CAPTURE_SUMMARY_MAX_LENGTH)
    amount: float | None = None
    currency: str | None = None
    place: str | None = None
    expense_type: str | None = None
    spend_date: datetime | None = None
    note: str | None = None

    @field_validator("spend_date")
    @classmethod
    def _reject_naive_spend_date(cls, value: datetime | None) -> datetime | None:
        if value is not None and value.utcoffset() is None:
            raise ValueError("spend_date must be timezone-aware")
        return value


class IdeaDraft(BaseModel):
    """Creative idea extracted from user text — Notion Ideas only."""

    model_config = ConfigDict(frozen=True)

    title: str = Field(min_length=1, max_length=CAPTURE_SUMMARY_MAX_LENGTH)
    tags: tuple[str, ...] = ()
    body: str | None = None


class QuickNoteDraft(BaseModel):
    """General note or fact — Notion Quick Notes only."""

    model_config = ConfigDict(frozen=True)

    title: str = Field(min_length=1, max_length=CAPTURE_SUMMARY_MAX_LENGTH)
    body: str | None = None
