from datetime import datetime, timedelta
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from nova_agent.config.constants import EVENT_DESCRIPTION_MAX_LENGTH, EVENT_SUMMARY_MAX_LENGTH
from nova_agent.models.callback import TOKEN_PATTERN


class CalendarAction(StrEnum):
    """What the user wants us to do with their calendar."""

    CREATE_EVENT = "create_event"
    CHECK_AVAILABILITY = "check_availability"
    LIST_EVENTS = "list_events"
    FIND_SLOTS = "find_slots"
    DELETE_EVENT = "delete_event"
    UNSUPPORTED = "unsupported"


class TimeWindow(BaseModel):
    """A closed, timezone-aware time range.

    Naive datetimes are rejected here rather than at the Google API boundary:
    a missing offset silently changes which hour gets booked.
    """

    model_config = ConfigDict(frozen=True)

    start: datetime
    end: datetime

    @field_validator("start", "end")
    @classmethod
    def _reject_naive_datetime(cls, value: datetime) -> datetime:
        if value.utcoffset() is None:
            raise ValueError("calendar datetimes must be timezone-aware")
        return value

    @model_validator(mode="after")
    def _require_positive_duration(self) -> "TimeWindow":
        if self.end <= self.start:
            raise ValueError("end must be after start")
        return self

    @property
    def duration(self) -> timedelta:
        return self.end - self.start


class EventDraft(BaseModel):
    """A calendar event that has been understood but not yet created."""

    model_config = ConfigDict(frozen=True)

    summary: str = Field(min_length=1, max_length=EVENT_SUMMARY_MAX_LENGTH)
    window: TimeWindow
    description: str | None = Field(default=None, max_length=EVENT_DESCRIPTION_MAX_LENGTH)


class CalendarEventMatch(BaseModel):
    """An existing calendar event found for deletion (or similar HITL flows)."""

    model_config = ConfigDict(frozen=True)

    event_id: str = Field(min_length=1)
    summary: str = Field(min_length=1, max_length=EVENT_SUMMARY_MAX_LENGTH)
    start: datetime
    end: datetime

    @field_validator("start", "end")
    @classmethod
    def _reject_naive_datetime(cls, value: datetime) -> datetime:
        if value.utcoffset() is None:
            raise ValueError("calendar datetimes must be timezone-aware")
        return value


class ParsedCalendarRequest(BaseModel):
    """The typed result of interpreting one calendar message.

    Exactly one of ``draft``/``window``/``query`` carries the payload, chosen by
    ``action``, so handlers can branch on the action without re-checking for ``None``.
    """

    model_config = ConfigDict(frozen=True)

    action: CalendarAction
    draft: EventDraft | None = None
    window: TimeWindow | None = None
    query: str | None = Field(default=None, min_length=1, max_length=EVENT_SUMMARY_MAX_LENGTH)
    delete_all: bool = False
    clarification: str | None = None

    @model_validator(mode="after")
    def _require_payload_for_action(self) -> "ParsedCalendarRequest":
        if self.action is CalendarAction.CREATE_EVENT and self.draft is None:
            raise ValueError("create_event requires a draft")
        if self.action is CalendarAction.CHECK_AVAILABILITY and self.window is None:
            raise ValueError("check_availability requires a window")
        if self.action is CalendarAction.LIST_EVENTS and self.window is None:
            raise ValueError("list_events requires a window")
        if self.action is CalendarAction.FIND_SLOTS and self.window is None:
            raise ValueError("find_slots requires a window")
        if self.action is CalendarAction.DELETE_EVENT and not self.query and not self.delete_all:
            raise ValueError("delete_event requires a query or delete_all")
        if self.action is CalendarAction.UNSUPPORTED and not self.clarification:
            raise ValueError("unsupported requires a clarification for the user")
        return self


class PendingEvent(BaseModel):
    """An event draft awaiting the user's approval, addressed by an opaque token.

    ``user_id`` and ``chat_id`` are part of the record so a button press can only
    be honoured for the conversation that produced it. ``alternative_slots`` holds
    free windows offered after a conflict, addressed by button index rather than
    being packed into Telegram's 64-byte callback payload.
    """

    model_config = ConfigDict(frozen=True)

    token: str = Field(pattern=TOKEN_PATTERN.pattern)
    user_id: int
    chat_id: int
    draft: EventDraft
    expires_at: datetime
    alternative_slots: list[TimeWindow] | None = None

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


class PendingDeletion(BaseModel):
    """Candidate events awaiting delete confirmation, addressed by an opaque token.

    ``matches`` holds search hits; ``selected_index`` is set when the user picks
    among several before confirming. ``delete_all`` confirms every match at once.
    """

    model_config = ConfigDict(frozen=True)

    token: str = Field(pattern=TOKEN_PATTERN.pattern)
    user_id: int
    chat_id: int
    query: str = Field(min_length=1, max_length=EVENT_SUMMARY_MAX_LENGTH)
    matches: list[CalendarEventMatch] = Field(min_length=1)
    selected_index: int | None = Field(default=None, ge=0, le=9)
    delete_all: bool = False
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

    def selected_match(self) -> CalendarEventMatch | None:
        if self.delete_all:
            return None
        if self.selected_index is None:
            if len(self.matches) == 1:
                return self.matches[0]
            return None
        if self.selected_index < 0 or self.selected_index >= len(self.matches):
            return None
        return self.matches[self.selected_index]

    def targets(self) -> list[CalendarEventMatch]:
        """Events that will be deleted if the user confirms."""
        if self.delete_all:
            return list(self.matches)
        match = self.selected_match()
        return [match] if match is not None else []
