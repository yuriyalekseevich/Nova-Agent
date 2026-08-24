"""Executors are where a tool call becomes a row in someone's workspace.

The interesting part is the conversion: which database it lands in, and how the
arguments map onto that database's columns. Failures are covered too, because a
Notion outage must not read to the user as a successful save.
"""

from datetime import date, datetime, timezone

import pytest

from nova_agent.config.constants import (
    AGENT_SAVE_SCHEMA_FAILED_MESSAGE,
    CAPTURE_NOTE_FAILED_MESSAGE,
)
from nova_agent.core.exceptions import NotionSchemaMismatchError
from nova_agent.models.context import RequestContext
from nova_agent.models.message import IncomingMessage
from nova_agent.models.notion import NotionDatabaseKey, SpendType
from nova_agent.models.response import AgentResponse
from nova_agent.models.tools import (
    CreateReminderArgs,
    ManageCalendarArgs,
    SaveBookmarkArgs,
    SaveFitnessLogArgs,
    SaveIdeaArgs,
    SaveKnowledgeEntryArgs,
    SaveQuickNoteArgs,
    SaveSpendArgs,
    SaveTravelLogArgs,
    SearchNotesArgs,
)
from nova_agent.services.agent.delegating_executors import (
    CreateReminderExecutor,
    ManageCalendarExecutor,
    SearchNotesExecutor,
)
from nova_agent.services.agent.notion_executors import (
    SaveBookmarkExecutor,
    SaveFitnessLogExecutor,
    SaveIdeaExecutor,
    SaveKnowledgeEntryExecutor,
    SaveQuickNoteExecutor,
    SaveSpendExecutor,
    SaveTravelLogExecutor,
)

CONTEXT = RequestContext(
    user_id=1,
    chat_id=1,
    current_datetime=datetime(2026, 8, 24, 12, 0, tzinfo=timezone.utc),
    timezone="Europe/Zagreb",
)
MESSAGE = IncomingMessage(user_id=1, chat_id=1, text="original text")


class _StubNotesService:
    def __init__(self, *, succeed: bool = True, schema_error: bool = False) -> None:
        self.pages: list = []
        self.spends: list = []
        self._succeed = succeed
        self._schema_error = schema_error

    async def create_page(self, page) -> bool:
        if self._schema_error:
            raise NotionSchemaMismatchError("missing columns")
        self.pages.append(page)
        return self._succeed

    async def create_spend(self, page) -> bool:
        self.spends.append(page)
        return await self.create_page(page)


class _StubHandler:
    def __init__(self) -> None:
        self.messages: list[IncomingMessage] = []

    async def handle(self, message: IncomingMessage, context: RequestContext) -> AgentResponse:
        _ = context
        self.messages.append(message)
        return AgentResponse(text="handled", provider="stub-handler")


@pytest.mark.asyncio
async def test_a_spend_becomes_a_spends_row_with_the_optional_note() -> None:
    service = _StubNotesService()
    executor = SaveSpendExecutor(service)

    response = await executor.execute(
        SaveSpendArgs(
            place="Studenac",
            amount=23.0,
            spend_type=SpendType.GROCERY,
            spend_date=date(2026, 8, 14),
            note="bread",
        ),
        MESSAGE,
        CONTEXT,
    )

    page = service.spends[0]
    assert type(page).database_key is NotionDatabaseKey.SPENDS
    assert page.to_notion_properties() == {
        "Place": {"title": [{"text": {"content": "Studenac"}}]},
        "Type": {"select": {"name": "Grocery"}},
        "Amount": {"number": 23.0},
        "Currency": {"select": {"name": "EUR"}},
        "Date": {"date": {"start": "2026-08-14"}},
        "Note": {"rich_text": [{"text": {"content": "bread"}}]},
    }
    assert "23 EUR @ Studenac" in response.text
    assert "Spends" in response.text


@pytest.mark.asyncio
async def test_a_spend_without_a_date_is_dated_from_the_session_clock() -> None:
    service = _StubNotesService()

    await SaveSpendExecutor(service).execute(
        SaveSpendArgs(place="Bauhaus", amount=50.0, spend_type=SpendType.TOOLS),
        MESSAGE,
        CONTEXT,
    )

    assert service.spends[0].spend_date.start == date(2026, 8, 24)


@pytest.mark.asyncio
async def test_a_quick_note_is_always_tagged_even_when_the_model_offers_none() -> None:
    service = _StubNotesService()

    await SaveQuickNoteExecutor(service).execute(
        SaveQuickNoteArgs(note="Garage door code is 4920"),
        MESSAGE,
        CONTEXT,
    )

    page = service.pages[0]
    assert type(page).database_key is NotionDatabaseKey.DEFAULT
    assert page.tags == ("default",)
    assert page.source.captured_at == CONTEXT.current_datetime


@pytest.mark.asyncio
async def test_repeated_tags_are_collapsed_rather_than_rejected() -> None:
    """Notion silently de-duplicates a multi-select; the page model refuses to."""
    service = _StubNotesService()

    await SaveQuickNoteExecutor(service).execute(
        SaveQuickNoteArgs(note="Buy milk", tags=("errand", "errand", "  ")),
        MESSAGE,
        CONTEXT,
    )

    assert service.pages[0].tags == ("errand",)


@pytest.mark.asyncio
async def test_an_idea_carries_its_tags_and_capture_source() -> None:
    service = _StubNotesService()

    await SaveIdeaExecutor(service).execute(
        SaveIdeaArgs(note="Ship a Notion schema registry", tags=("Idea", "Reference")),
        MESSAGE,
        CONTEXT,
    )

    properties = service.pages[0].to_notion_properties()
    assert properties["Tags"]["multi_select"] == [{"name": "Idea"}, {"name": "Reference"}]
    assert "Telegram Bot" in properties["Source"]["rich_text"][0]["text"]["content"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("executor_type", "args", "expected_key", "marker"),
    [
        (
            SaveBookmarkExecutor,
            SaveBookmarkArgs(url="https://example.com/post", title="A post"),
            NotionDatabaseKey.BOOKMARKS,
            "url: https://example.com/post",
        ),
        (
            SaveFitnessLogExecutor,
            SaveFitnessLogArgs(workout="Upper body", exercises=("bench 4x8",)),
            NotionDatabaseKey.FITNESS,
            "exercises: bench 4x8",
        ),
        (
            SaveKnowledgeEntryExecutor,
            SaveKnowledgeEntryArgs(topic="Event loops", summary="Cooperative scheduling"),
            NotionDatabaseKey.KNOWLEDGE,
            "topic: Event loops",
        ),
        (
            SaveTravelLogExecutor,
            SaveTravelLogArgs(
                trip="Split → Vienna",
                start_date=date(2026, 9, 1),
                end_date=date(2026, 9, 7),
            ),
            NotionDatabaseKey.TRAVEL,
            "dates: 2026-09-01 - 2026-09-07",
        ),
    ],
)
async def test_journal_tools_write_a_date_title_and_a_structured_log(
    executor_type,
    args,
    expected_key,
    marker,
) -> None:
    service = _StubNotesService()

    await executor_type(service).execute(args, MESSAGE, CONTEXT)

    page = service.pages[0]
    properties = page.to_notion_properties()
    assert type(page).database_key is expected_key
    assert properties["Date"]["title"][0]["text"]["content"] == "2026-08-24 12:00:00 UTC"
    assert marker in properties["Log"]["rich_text"][0]["text"]["content"]


@pytest.mark.asyncio
async def test_a_failed_write_is_reported_as_a_failure() -> None:
    service = _StubNotesService(succeed=False)

    response = await SaveQuickNoteExecutor(service).execute(
        SaveQuickNoteArgs(note="Buy milk"),
        MESSAGE,
        CONTEXT,
    )

    assert response.text == CAPTURE_NOTE_FAILED_MESSAGE


@pytest.mark.asyncio
async def test_a_schema_mismatch_names_the_database_to_fix() -> None:
    service = _StubNotesService(schema_error=True)

    response = await SaveFitnessLogExecutor(service).execute(
        SaveFitnessLogArgs(workout="Legs"),
        MESSAGE,
        CONTEXT,
    )

    assert response.text == AGENT_SAVE_SCHEMA_FAILED_MESSAGE.format(category_label="Fitness")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("executor_type", "args"),
    [
        (ManageCalendarExecutor, ManageCalendarArgs()),
        (CreateReminderExecutor, CreateReminderArgs()),
    ],
)
async def test_delegating_executors_forward_the_untouched_message(executor_type, args) -> None:
    handler = _StubHandler()

    response = await executor_type(handler).execute(args, MESSAGE, CONTEXT)

    assert response.text == "handled"
    assert handler.messages == [MESSAGE]
    assert handler.messages[0].text == "original text"


@pytest.mark.asyncio
async def test_notes_search_passes_the_models_query_instead_of_re_parsing() -> None:
    class _StubNotesHandler:
        def __init__(self) -> None:
            self.requests: list = []

        async def handle_request(self, request, context) -> AgentResponse:
            _ = context
            self.requests.append(request)
            return AgentResponse(text="searched", provider="notes-handler")

    handler = _StubNotesHandler()

    response = await SearchNotesExecutor(handler).execute(
        SearchNotesArgs(query="atomic habits", delete=True),
        IncomingMessage(user_id=1, chat_id=1, text="please remove my notes about atomic habits"),
        CONTEXT,
    )

    assert response.text == "searched"
    assert handler.requests[0].query == "atomic habits"
    assert handler.requests[0].delete is True
