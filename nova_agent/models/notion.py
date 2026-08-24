"""Typed mirrors of the Notion databases Nova Agent writes to.

Each page model owns the exact property payload its database expects and renders
it through ``to_notion_properties``, so a workspace schema change shows up as a
validation error here instead of a 400 from the Notion API mid-conversation.

The journal databases (Bookmarks, Knowledge, Travel, Fitness, Logs) share one
physical shape - a ``Date`` title plus a ``Log`` rich-text column - and differ
only in the payload rendered into ``Log``. That payload is a typed model per
database rather than free prose, so entries stay greppable inside Notion and
parseable on the way back out.

Models are frozen and reject unknown fields. They deliberately do not run in
pydantic strict mode: the same schemas are meant to validate model-authored JSON,
where ``"2026-08-14"`` must still coerce into a ``date``.
"""

from collections.abc import Mapping, Sequence
from datetime import date, datetime, timezone
from enum import StrEnum
from typing import Any, ClassVar, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from nova_agent.config.constants import NOTION_LOG_DATE_FORMAT, NOTION_RICH_TEXT_LIMIT


class NotionDatabaseKey(StrEnum):
    """Canonical ``NOTION_DATABASES`` keys.

    Single source of truth for category-to-database routing and for the labels
    shown in user-facing confirmations, so adding a database means adding one
    member here instead of editing parallel dictionaries.
    """

    DEFAULT = "default"
    IDEAS = "ideas"
    SPENDS = "spends"
    BOOKMARKS = "bookmarks"
    FITNESS = "fitness"
    TRAVEL = "travel"
    KNOWLEDGE = "knowledge"
    LOGS = "logs"

    @property
    def label(self) -> str:
        """Human-readable database name for confirmations and logs."""
        return _DATABASE_LABELS[self]

    @classmethod
    def try_resolve(cls, value: str) -> "NotionDatabaseKey | None":
        """Resolve a key or known alias, or ``None`` when it is not one of ours."""
        normalized = value.strip().casefold()
        if not normalized:
            return None
        try:
            return cls(normalized)
        except ValueError:
            return _DATABASE_ALIASES.get(normalized)

    @classmethod
    def resolve(cls, value: str) -> "NotionDatabaseKey":
        """Resolve a capture category, falling back to ``DEFAULT`` for anything unknown."""
        resolved = cls.try_resolve(value)
        return resolved if resolved is not None else cls.DEFAULT


_DATABASE_LABELS: dict[NotionDatabaseKey, str] = {
    NotionDatabaseKey.DEFAULT: "Default",
    NotionDatabaseKey.IDEAS: "Ideas Hub",
    NotionDatabaseKey.SPENDS: "Spends",
    NotionDatabaseKey.BOOKMARKS: "Bookmarks",
    NotionDatabaseKey.FITNESS: "Fitness",
    NotionDatabaseKey.TRAVEL: "Travel",
    NotionDatabaseKey.KNOWLEDGE: "Knowledge Base",
    NotionDatabaseKey.LOGS: "Logs",
}

# Capture categories speak singular ("idea"); the environment dictionary is plural.
_DATABASE_ALIASES: dict[str, NotionDatabaseKey] = {
    "idea": NotionDatabaseKey.IDEAS,
    "spend": NotionDatabaseKey.SPENDS,
    "bookmark": NotionDatabaseKey.BOOKMARKS,
    "log": NotionDatabaseKey.LOGS,
}


def default_notion_databases() -> dict[str, str]:
    """Every supported key, unset - the shape ``NOTION_DATABASES`` is merged onto."""
    return {key.value: "" for key in NotionDatabaseKey}


class LogStatus(StrEnum):
    """Outcome recorded on a journal entry."""

    OK = "ok"
    ERROR = "error"


class NotionDateValue(BaseModel):
    """A Notion ``date`` property value.

    ``end`` stays explicit so a single-day value still serialises as ``null``
    rather than being omitted, and ``is_datetime`` mirrors the workspace payload
    (``0`` for day precision).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    start: date
    end: date | None = None
    is_datetime: int = Field(default=0, ge=0, le=1)

    @model_validator(mode="after")
    def _require_ordered_range(self) -> "NotionDateValue":
        if self.end is not None and self.end < self.start:
            raise ValueError("end must not precede start")
        return self

    @classmethod
    def from_datetime(cls, value: datetime) -> "NotionDateValue":
        """Take the calendar day of ``value`` as-is; convert to the user's zone first."""
        return cls(start=value.date())

    def to_notion_value(self) -> dict[str, Any]:
        """Render the payload the Notion REST API accepts for a ``date`` property.

        ``end`` is omitted rather than sent as ``null`` for a single-day value,
        and ``is_datetime`` stays local to this model: it describes the precision
        we captured, but the API infers that from ``start`` itself and rejects
        the key.
        """
        value: dict[str, Any] = {"start": self.start.isoformat()}
        if self.end is not None:
            value["end"] = self.end.isoformat()
        return value

    def to_text(self) -> str:
        if self.end is None:
            return self.start.isoformat()
        return f"{self.start.isoformat()} - {self.end.isoformat()}"


class StructuredLog(BaseModel):
    """Base for the payload rendered into a journal database's ``Log`` column.

    Subclasses declare fields in the order they should appear; ``status`` and
    ``error`` always render last, whatever order inheritance puts them in.
    """

    model_config = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=True)

    status: LogStatus = LogStatus.OK
    error: str | None = Field(default=None, max_length=NOTION_RICH_TEXT_LIMIT)

    @model_validator(mode="after")
    def _pair_error_with_status(self) -> "StructuredLog":
        if self.status is LogStatus.ERROR and not self.error:
            raise ValueError("status 'error' requires an error message")
        if self.error and self.status is not LogStatus.ERROR:
            raise ValueError("error is only valid together with status 'error'")
        return self

    def to_log_text(self) -> str:
        """Render ``field: value`` lines, skipping anything the caller left empty."""
        lines = [f"{name}: {value}" for name, value in self._rendered_fields()]
        return "\n".join(lines)[:NOTION_RICH_TEXT_LIMIT]

    def _rendered_fields(self) -> list[tuple[str, str]]:
        trailing = ("status", "error")
        names = [name for name in type(self).model_fields if name not in trailing]
        names.extend(trailing)

        rendered: list[tuple[str, str]] = []
        for name in names:
            value = _render_log_value(getattr(self, name))
            if value:
                rendered.append((name, value))
        return rendered


def _render_log_value(value: Any) -> str:
    """Flatten one field to a single line; empty results are dropped by the caller."""
    if value is None:
        return ""
    if isinstance(value, NotionDateValue):
        return value.to_text()
    if isinstance(value, StrEnum):
        return value.value
    if isinstance(value, Mapping):
        return ", ".join(f"{key}={item}" for key, item in value.items() if item)
    if isinstance(value, (list, tuple)):
        return ", ".join(str(item).strip() for item in value if str(item).strip())
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    return str(value).strip()


class BookmarkLog(StructuredLog):
    """``Log`` payload for the Bookmarks database."""

    type: Literal["bookmark"] = "bookmark"
    url: str = Field(min_length=1, max_length=NOTION_RICH_TEXT_LIMIT, pattern=r"^https?://")
    title: str = Field(min_length=1, max_length=NOTION_RICH_TEXT_LIMIT)
    source: str | None = None
    tags: tuple[str, ...] = ()
    notes: str | None = None


class KnowledgeLog(StructuredLog):
    """``Log`` payload for the Knowledge Base database."""

    type: Literal["knowledge"] = "knowledge"
    topic: str = Field(min_length=1, max_length=NOTION_RICH_TEXT_LIMIT)
    summary: str = Field(min_length=1, max_length=NOTION_RICH_TEXT_LIMIT)
    key_points: tuple[str, ...] = ()
    sources: tuple[str, ...] = ()
    terms: tuple[str, ...] = ()
    next_actions: tuple[str, ...] = ()


class TravelLog(StructuredLog):
    """``Log`` payload for the Travel database."""

    type: Literal["travel"] = "travel"
    trip: str = Field(min_length=1, max_length=NOTION_RICH_TEXT_LIMIT)
    location: str | None = None
    dates: NotionDateValue | None = None
    plan: tuple[str, ...] = ()
    bookings: tuple[str, ...] = ()
    budget: str | None = None
    notes: str | None = None


class FitnessLog(StructuredLog):
    """``Log`` payload for the Fitness database."""

    type: Literal["fitness"] = "fitness"
    workout: str = Field(min_length=1, max_length=NOTION_RICH_TEXT_LIMIT)
    exercises: tuple[str, ...] = ()
    cardio: str | None = None
    metrics: tuple[str, ...] = ()
    notes: str | None = None


class ApplicationLog(StructuredLog):
    """``Log`` payload for the Logs database.

    ``context`` carries the request metadata already stamped onto every ERROR
    record (request id, user, chat, update), as ``key=value`` pairs.
    """

    type: Literal["log"] = "log"
    category: str = Field(min_length=1, max_length=NOTION_RICH_TEXT_LIMIT)
    message: str = Field(min_length=1, max_length=NOTION_RICH_TEXT_LIMIT)
    context: dict[str, str] = Field(default_factory=dict)


class NoteSource(StructuredLog):
    """``Source`` payload for the Ideas and Quick Notes databases."""

    type: Literal["source"] = "source"
    channel: str = Field(min_length=1, max_length=NOTION_RICH_TEXT_LIMIT)
    captured_at: datetime | None = None
    reference: str | None = None

    @field_validator("captured_at")
    @classmethod
    def _reject_naive_captured_at(cls, value: datetime | None) -> datetime | None:
        if value is not None and value.utcoffset() is None:
            raise ValueError("captured_at must be timezone-aware")
        return value


class DateLogPage(BaseModel):
    """A journal row: a ``Date`` title plus a structured ``Log`` column.

    Subclasses narrow ``log`` to their database's payload type and name the
    database they belong to, so a fitness log cannot be posted to Bookmarks.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    database_key: ClassVar[NotionDatabaseKey]

    occurred_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    log: StructuredLog

    @field_validator("occurred_at")
    @classmethod
    def _reject_naive_timestamp(cls, value: datetime) -> datetime:
        if value.utcoffset() is None:
            raise ValueError("occurred_at must be timezone-aware")
        return value

    @property
    def date_title(self) -> str:
        return self.occurred_at.astimezone(timezone.utc).strftime(NOTION_LOG_DATE_FORMAT)

    def to_notion_properties(self) -> dict[str, Any]:
        return {
            "Date": _title_property(self.date_title),
            "Log": _rich_text_property(self.log.to_log_text()),
        }


class BookmarksPage(DateLogPage):
    """One row in the Bookmarks database."""

    database_key: ClassVar[NotionDatabaseKey] = NotionDatabaseKey.BOOKMARKS

    log: BookmarkLog


class KnowledgePage(DateLogPage):
    """One row in the Knowledge Base database."""

    database_key: ClassVar[NotionDatabaseKey] = NotionDatabaseKey.KNOWLEDGE

    log: KnowledgeLog


class TravelPage(DateLogPage):
    """One row in the Travel database."""

    database_key: ClassVar[NotionDatabaseKey] = NotionDatabaseKey.TRAVEL

    log: TravelLog


class FitnessPage(DateLogPage):
    """One row in the Fitness database."""

    database_key: ClassVar[NotionDatabaseKey] = NotionDatabaseKey.FITNESS

    log: FitnessLog


class LogsPage(DateLogPage):
    """One row in the Logs database."""

    database_key: ClassVar[NotionDatabaseKey] = NotionDatabaseKey.LOGS

    log: ApplicationLog


class SpendType(StrEnum):
    """Options offered on the Spends ``Type`` select.

    ``OTHER`` is the catch-all the extractor falls back to, so an unfamiliar
    purchase still lands in Spends with a usable amount instead of failing
    validation and dropping to Quick Notes.
    """

    TOOLS = "Tools"
    GROCERY = "Grocery"
    HOUSEHOLD = "Household"
    PETROL = "Petrol"
    SUBSCRIPTION = "Subscription"
    CAFE = "Cafe"
    ENTERTAINMENT = "Entertainment"
    OTHER = "Other"


class SpendCurrency(StrEnum):
    """Options configured on the Spends ``Currency`` select."""

    EUR = "EUR"


class SpendsPage(BaseModel):
    """One row in the Spends database.

    Unlike the journal databases, every field is a first-class Notion property,
    so amounts and categories stay aggregatable inside the workspace.
    """

    model_config = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=True)

    database_key: ClassVar[NotionDatabaseKey] = NotionDatabaseKey.SPENDS

    place: str = Field(min_length=1, max_length=NOTION_RICH_TEXT_LIMIT)
    spend_type: SpendType
    amount: float = Field(ge=0)
    currency: SpendCurrency = SpendCurrency.EUR
    spend_date: NotionDateValue
    note: str | None = Field(default=None, max_length=NOTION_RICH_TEXT_LIMIT)

    def to_notion_properties(self) -> dict[str, Any]:
        properties: dict[str, Any] = {
            "Place": _title_property(self.place),
            "Type": _select_property(self.spend_type.value),
            "Amount": {"number": self.amount},
            "Currency": _select_property(self.currency.value),
            "Date": {"date": self.spend_date.to_notion_value()},
        }
        # "Note" is optional in the workspace; omit it entirely rather than
        # sending an empty rich_text to a database that has no such column.
        if self.note:
            properties["Note"] = _rich_text_property(self.note)
        return properties


class IdeaTag(StrEnum):
    """Options configured on the Ideas ``Tags`` multi-select."""

    IDEA = "Idea"
    TODO = "To-do"
    MEETING = "Meeting"
    REFERENCE = "Reference"
    DEFAULT = "default"


class IdeasPage(BaseModel):
    """One row in the Ideas Hub database."""

    model_config = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=True)

    database_key: ClassVar[NotionDatabaseKey] = NotionDatabaseKey.IDEAS

    note: str = Field(min_length=1, max_length=NOTION_RICH_TEXT_LIMIT)
    tags: tuple[IdeaTag, ...] = ()
    source: NoteSource

    @model_validator(mode="after")
    def _reject_duplicate_tags(self) -> "IdeasPage":
        _require_unique_tags(self.tags)
        return self

    def to_notion_properties(self) -> dict[str, Any]:
        return _note_properties(note=self.note, tags=self.tags, source=self.source)


class QuickNotesPage(BaseModel):
    """One row in the default Quick Notes database.

    ``Tags`` is free-form here on purpose: quick notes are tagged with whatever
    routing category produced them, not a curated option set.
    """

    model_config = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=True)

    database_key: ClassVar[NotionDatabaseKey] = NotionDatabaseKey.DEFAULT

    note: str = Field(min_length=1, max_length=NOTION_RICH_TEXT_LIMIT)
    tags: tuple[str, ...] = ()
    source: NoteSource

    @model_validator(mode="after")
    def _reject_blank_or_duplicate_tags(self) -> "QuickNotesPage":
        if any(not tag.strip() for tag in self.tags):
            raise ValueError("tags must not contain blank entries")
        _require_unique_tags(self.tags)
        return self

    def to_notion_properties(self) -> dict[str, Any]:
        return _note_properties(note=self.note, tags=self.tags, source=self.source)


NotionPage = DateLogPage | SpendsPage | IdeasPage | QuickNotesPage
"""Any typed row the agent can write: each knows its database and its payload."""


def _require_unique_tags(tags: Sequence[str]) -> None:
    """Notion silently de-duplicates a multi-select; refuse rather than lose a tag."""
    if len(set(tags)) != len(tags):
        raise ValueError("tags must not repeat")


def _note_properties(*, note: str, tags: Sequence[str], source: NoteSource) -> dict[str, Any]:
    return {
        "Note": _title_property(note),
        "Tags": _multi_select_property(tags),
        "Source": _rich_text_property(source.to_log_text()),
    }


def _title_property(value: str) -> dict[str, Any]:
    return {"title": [{"text": {"content": value[:NOTION_RICH_TEXT_LIMIT]}}]}


def _rich_text_property(value: str) -> dict[str, Any]:
    return {"rich_text": [{"text": {"content": value[:NOTION_RICH_TEXT_LIMIT]}}]}


def _select_property(value: str) -> dict[str, Any]:
    return {"select": {"name": value}}


def _multi_select_property(values: Sequence[str]) -> dict[str, Any]:
    return {"multi_select": [{"name": str(value)} for value in values]}
