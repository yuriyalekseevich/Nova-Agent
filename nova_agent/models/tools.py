"""Argument schemas for the tools the agent brain may call.

One pydantic model per tool. The model is the contract twice over: it renders
the JSON Schema advertised to the provider, and it validates whatever comes
back. Anything the provider invents that these models reject is treated as an
unusable call, which is what keeps a malformed ``save_fitness_log`` from
reaching Notion as a half-built page.

Fields mirror the Notion page models in ``nova_agent.models.notion`` so a tool
call converts into a typed page without a second interpretation step.
"""

from datetime import date
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from nova_agent.config.constants import CAPTURE_SUMMARY_MAX_LENGTH, NOTION_RICH_TEXT_LIMIT
from nova_agent.models.notion import IdeaTag, SpendType


class AgentToolName(StrEnum):
    """Every tool the router may dispatch.

    Names are part of the provider-facing contract and are matched verbatim
    against the tool call, so they are spelled once, here.
    """

    SAVE_SPEND = "save_spend"
    SAVE_IDEA = "save_idea"
    SAVE_BOOKMARK = "save_bookmark"
    SAVE_FITNESS_LOG = "save_fitness_log"
    SAVE_TRAVEL_LOG = "save_travel_log"
    SAVE_KNOWLEDGE_ENTRY = "save_knowledge_entry"
    SAVE_QUICK_NOTE = "save_quick_note"
    CREATE_REMINDER = "create_reminder"
    SEARCH_NOTES = "search_notes"
    MANAGE_REMINDERS = "manage_reminders"
    MANAGE_CALENDAR = "manage_calendar"


class ToolArgs(BaseModel):
    """Base for tool arguments: reject surprises, keep strings tidy."""

    model_config = ConfigDict(frozen=True, extra="ignore", str_strip_whitespace=True)


class SaveSpendArgs(ToolArgs):
    place: str = Field(
        min_length=1,
        max_length=NOTION_RICH_TEXT_LIMIT,
        description="Shop or service the money went to, e.g. 'Studenac', 'Bauhaus'.",
    )
    amount: float = Field(ge=0, description="Amount paid, as a number.")
    spend_type: SpendType = Field(description="Closest spending category.")
    spend_date: date | None = Field(
        default=None,
        description=(
            "Calendar day of the spend as YYYY-MM-DD, resolved against "
            "current_date from the session context. Null means today."
        ),
    )
    note: str | None = Field(
        default=None,
        max_length=NOTION_RICH_TEXT_LIMIT,
        description="What was bought, when it adds detail beyond the category.",
    )


class SaveIdeaArgs(ToolArgs):
    note: str = Field(
        min_length=1,
        max_length=NOTION_RICH_TEXT_LIMIT,
        description="The idea itself, phrased as a self-contained statement.",
    )
    tags: tuple[IdeaTag, ...] = Field(
        default=(),
        description="Zero or more labels from the fixed option set.",
    )


class SaveQuickNoteArgs(ToolArgs):
    note: str = Field(
        min_length=1,
        max_length=NOTION_RICH_TEXT_LIMIT,
        description="The fact or thought to keep, stripped of conversational filler.",
    )
    tags: tuple[str, ...] = Field(
        default=(),
        description="Optional free-form labels. Must not repeat.",
    )


class SaveBookmarkArgs(ToolArgs):
    url: str = Field(
        min_length=1,
        max_length=NOTION_RICH_TEXT_LIMIT,
        pattern=r"^https?://",
        description="Absolute http(s) link to save.",
    )
    title: str = Field(
        min_length=1,
        max_length=NOTION_RICH_TEXT_LIMIT,
        description="What the link is, in the user's words where possible.",
    )
    source: str | None = Field(default=None, description="Where the link came from.")
    tags: tuple[str, ...] = Field(default=(), description="Optional topic labels.")
    notes: str | None = Field(default=None, description="Why it is worth keeping.")


class SaveFitnessLogArgs(ToolArgs):
    workout: str = Field(
        min_length=1,
        max_length=NOTION_RICH_TEXT_LIMIT,
        description="Session name, e.g. 'Upper body', 'Morning run'.",
    )
    exercises: tuple[str, ...] = Field(
        default=(),
        description="Individual movements with sets/reps, e.g. 'bench 4x8'.",
    )
    cardio: str | None = Field(default=None, description="Cardio portion, e.g. '5 km, 27 min'.")
    metrics: tuple[str, ...] = Field(
        default=(),
        description="Measurements such as 'weight 78 kg', 'avg hr 142'.",
    )
    notes: str | None = Field(default=None, description="How the session felt.")


class SaveTravelLogArgs(ToolArgs):
    trip: str = Field(
        min_length=1,
        max_length=NOTION_RICH_TEXT_LIMIT,
        description="Trip name, e.g. 'Split → Vienna'.",
    )
    location: str | None = Field(default=None, description="Destination.")
    start_date: date | None = Field(default=None, description="First day, YYYY-MM-DD.")
    end_date: date | None = Field(
        default=None,
        description="Last day, YYYY-MM-DD. Must not precede start_date.",
    )
    plan: tuple[str, ...] = Field(default=(), description="Things to do.")
    bookings: tuple[str, ...] = Field(default=(), description="Flights, hotels, tickets.")
    budget: str | None = Field(default=None, description="Budget as the user stated it.")
    notes: str | None = Field(default=None, description="Anything else worth keeping.")


class SaveKnowledgeEntryArgs(ToolArgs):
    topic: str = Field(
        min_length=1,
        max_length=NOTION_RICH_TEXT_LIMIT,
        description="Subject of the entry.",
    )
    summary: str = Field(
        min_length=1,
        max_length=NOTION_RICH_TEXT_LIMIT,
        description="One or two sentences capturing the substance.",
    )
    key_points: tuple[str, ...] = Field(default=(), description="Bullet-sized takeaways.")
    sources: tuple[str, ...] = Field(default=(), description="Where this came from.")
    terms: tuple[str, ...] = Field(default=(), description="Vocabulary worth remembering.")
    next_actions: tuple[str, ...] = Field(default=(), description="Follow-ups this implies.")


class CreateReminderArgs(ToolArgs):
    """Deliberately empty.

    The capture handler re-reads the original message with its own date-aware
    parser and then offers Note / Reminder / Event buttons. Extracting a title
    and due date here would mean two parsers disagreeing about 'next Saturday'.
    """


class SearchNotesArgs(ToolArgs):
    query: str = Field(
        min_length=1,
        max_length=CAPTURE_SUMMARY_MAX_LENGTH,
        description="Topic to search note titles for — the subject only, no verbs.",
    )
    delete: bool = Field(
        default=False,
        description="True when the user asked to remove the matching notes.",
    )


class ManageRemindersArgs(ToolArgs):
    """Empty for the same reason as ``CreateReminderArgs``.

    The reminders handler owns browsing, selection state and its own due-date
    parsing; it needs the untouched message, not a summary of it.
    """


class ManageCalendarArgs(ToolArgs):
    """Empty by design, and load-bearing.

    Everything calendar goes to the calendar handler with the original text so
    the existing extraction, overlap checks and confirmation tokens behave
    exactly as they did before the agent brain existed.
    """
