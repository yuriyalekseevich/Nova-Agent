from datetime import date, datetime, timezone

import pytest
from pydantic import ValidationError

from nova_agent.config.settings import Settings
from nova_agent.models.notion import (
    ApplicationLog,
    BookmarkLog,
    BookmarksPage,
    FitnessLog,
    FitnessPage,
    IdeasPage,
    IdeaTag,
    KnowledgeLog,
    KnowledgePage,
    LogsPage,
    LogStatus,
    NoteSource,
    NotionDatabaseKey,
    NotionDateValue,
    QuickNotesPage,
    SpendCurrency,
    SpendsPage,
    SpendType,
    TravelLog,
    TravelPage,
    default_notion_databases,
)

_SOURCE = NoteSource(channel="Telegram Bot")
_WHEN = datetime(2026, 8, 24, 12, 30, 5, tzinfo=timezone.utc)


def test_database_keys_cover_every_supported_database() -> None:
    assert set(default_notion_databases()) == {
        "default",
        "ideas",
        "spends",
        "bookmarks",
        "fitness",
        "travel",
        "knowledge",
        "logs",
    }
    assert all(value == "" for value in default_notion_databases().values())


def test_resolve_maps_singular_capture_categories_to_plural_env_keys() -> None:
    assert NotionDatabaseKey.resolve("idea") is NotionDatabaseKey.IDEAS
    assert NotionDatabaseKey.resolve("bookmark") is NotionDatabaseKey.BOOKMARKS
    assert NotionDatabaseKey.resolve("log") is NotionDatabaseKey.LOGS
    assert NotionDatabaseKey.resolve(" Spends ") is NotionDatabaseKey.SPENDS
    assert NotionDatabaseKey.resolve("unknown") is NotionDatabaseKey.DEFAULT
    assert NotionDatabaseKey.try_resolve("unknown") is None


def test_database_labels_stay_user_facing() -> None:
    assert NotionDatabaseKey.IDEAS.label == "Ideas Hub"
    assert NotionDatabaseKey.KNOWLEDGE.label == "Knowledge Base"
    assert NotionDatabaseKey.LOGS.label == "Logs"


def test_settings_separate_notion_timeout_from_calendar() -> None:
    settings = Settings(_env_file=None)

    assert settings.notion_timeout_seconds == 20.0

    overridden = Settings(_env_file=None, NOTION_TIMEOUT_SECONDS=5.5)

    assert overridden.notion_timeout_seconds == 5.5
    assert overridden.calendar_timeout_seconds == 20.0


def test_settings_canonicalize_and_complete_notion_databases() -> None:
    settings = Settings(
        _env_file=None,
        NOTION_DATABASES='{"Ideas":"db-ideas","idea":"db-ideas-alias","custom":"db-custom"}',
    )

    assert settings.notion_databases["ideas"] == "db-ideas-alias"
    assert settings.notion_databases["custom"] == "db-custom"
    assert settings.notion_databases["logs"] == ""
    assert set(default_notion_databases()) <= set(settings.notion_databases)


def test_structured_log_renders_ordered_lines_and_skips_empty_fields() -> None:
    log = BookmarkLog(
        url="https://example.com/post",
        title="A post worth keeping",
        tags=("python", "architecture"),
    )

    assert log.to_log_text() == "\n".join(
        [
            "type: bookmark",
            "url: https://example.com/post",
            "title: A post worth keeping",
            "tags: python, architecture",
            "status: ok",
        ]
    )


def test_structured_log_renders_status_and_error_last() -> None:
    log = FitnessLog(
        workout="Upper body",
        exercises=("bench 4x8",),
        status=LogStatus.ERROR,
        error="watch lost the heart-rate stream",
    )

    lines = log.to_log_text().splitlines()

    assert lines[0] == "type: fitness"
    assert lines[-2:] == ["status: error", "error: watch lost the heart-rate stream"]


def test_structured_log_requires_error_and_status_to_agree() -> None:
    with pytest.raises(ValidationError):
        FitnessLog(workout="Legs", status=LogStatus.ERROR)

    with pytest.raises(ValidationError):
        FitnessLog(workout="Legs", error="something broke")


def test_structured_log_rejects_unknown_fields() -> None:
    with pytest.raises(ValidationError):
        KnowledgeLog(topic="CAP theorem", summary="Pick two", unexpected="nope")


def test_bookmark_log_requires_an_http_url() -> None:
    with pytest.raises(ValidationError):
        BookmarkLog(url="example.com", title="No scheme")


def test_journal_pages_write_date_title_and_log_text() -> None:
    page = KnowledgePage(
        occurred_at=_WHEN,
        log=KnowledgeLog(
            topic="Event loops",
            summary="Cooperative scheduling, not threads",
            key_points=("one loop per process", "never block"),
            sources=("https://docs.python.org/3/library/asyncio.html",),
            terms=("coroutine",),
            next_actions=("audit blocking calls",),
        ),
    )

    properties = page.to_notion_properties()

    assert page.database_key is NotionDatabaseKey.KNOWLEDGE
    assert properties["Date"]["title"][0]["text"]["content"] == "2026-08-24 12:30:05 UTC"
    log_text = properties["Log"]["rich_text"][0]["text"]["content"]
    assert log_text.startswith("type: knowledge\ntopic: Event loops")
    assert "key_points: one loop per process, never block" in log_text


def test_journal_pages_bind_each_log_type_to_its_database() -> None:
    assert BookmarksPage.database_key is NotionDatabaseKey.BOOKMARKS
    assert TravelPage.database_key is NotionDatabaseKey.TRAVEL
    assert FitnessPage.database_key is NotionDatabaseKey.FITNESS
    assert LogsPage.database_key is NotionDatabaseKey.LOGS

    with pytest.raises(ValidationError):
        BookmarksPage(log=FitnessLog(workout="Legs"))


def test_travel_log_renders_a_date_range() -> None:
    page = TravelPage(
        occurred_at=_WHEN,
        log=TravelLog(
            trip="Split → Vienna",
            location="Vienna",
            dates=NotionDateValue(start=date(2026, 9, 1), end=date(2026, 9, 7)),
            plan=("museums", "coffee"),
            budget="900 EUR incl. flights",
        ),
    )

    log_text = page.to_notion_properties()["Log"]["rich_text"][0]["text"]["content"]

    assert "dates: 2026-09-01 - 2026-09-07" in log_text


def test_application_log_renders_request_context_pairs() -> None:
    page = LogsPage(
        occurred_at=_WHEN,
        log=ApplicationLog(
            category="telegram",
            message="Message processing failed",
            context={"request_id": "abc123", "chat_id": "42"},
            status=LogStatus.ERROR,
            error="AIProviderError",
        ),
    )

    log_text = page.to_notion_properties()["Log"]["rich_text"][0]["text"]["content"]

    assert "context: request_id=abc123, chat_id=42" in log_text


def test_journal_pages_reject_naive_timestamps() -> None:
    with pytest.raises(ValidationError):
        LogsPage(
            occurred_at=datetime(2026, 8, 24, 12, 0),
            log=ApplicationLog(category="telegram", message="boom"),
        )


def test_spends_page_matches_workspace_property_payload() -> None:
    page = SpendsPage(
        place="Bauhaus",
        spend_type=SpendType.TOOLS,
        amount=50.0,
        spend_date=NotionDateValue(start=date(2026, 8, 14)),
    )

    properties = page.to_notion_properties()

    assert page.database_key is NotionDatabaseKey.SPENDS
    assert page.currency is SpendCurrency.EUR
    assert properties == {
        "Place": {"title": [{"text": {"content": "Bauhaus"}}]},
        "Type": {"select": {"name": "Tools"}},
        "Amount": {"number": 50.0},
        "Currency": {"select": {"name": "EUR"}},
        "Date": {"date": {"start": "2026-08-14"}},
    }


def test_spends_page_omits_the_optional_note_column_when_unset() -> None:
    without_note = SpendsPage(
        place="Studenac",
        spend_type=SpendType.GROCERY,
        amount=10.0,
        spend_date=NotionDateValue(start=date(2026, 8, 14)),
    )
    with_note = without_note.model_copy(update={"note": "bread"})

    assert "Note" not in without_note.to_notion_properties()
    assert with_note.to_notion_properties()["Note"] == {
        "rich_text": [{"text": {"content": "bread"}}]
    }


def test_spends_page_rejects_options_the_workspace_does_not_offer() -> None:
    with pytest.raises(ValidationError):
        SpendsPage(
            place="Studenac",
            spend_type="Groceries",
            amount=10.0,
            spend_date=NotionDateValue(start=date(2026, 8, 14)),
        )

    with pytest.raises(ValidationError):
        SpendsPage(
            place="Studenac",
            spend_type=SpendType.GROCERY,
            amount=10.0,
            currency="USD",
            spend_date=NotionDateValue(start=date(2026, 8, 14)),
        )


def test_notion_date_value_rejects_reversed_ranges() -> None:
    with pytest.raises(ValidationError):
        NotionDateValue(start=date(2026, 9, 7), end=date(2026, 9, 1))

    # The API infers precision from ``start`` and rejects both a null ``end``
    # and the ``is_datetime`` flag the model carries internally.
    assert NotionDateValue.from_datetime(_WHEN).to_notion_value() == {"start": "2026-08-24"}
    assert NotionDateValue(start=date(2026, 9, 1), end=date(2026, 9, 7)).to_notion_value() == {
        "start": "2026-09-01",
        "end": "2026-09-07",
    }


def test_ideas_page_matches_workspace_property_payload() -> None:
    page = IdeasPage(
        note="Ship a Notion schema registry",
        tags=(IdeaTag.IDEA, IdeaTag.REFERENCE),
        source=NoteSource(channel="Telegram Bot", captured_at=_WHEN, reference="msg-17"),
    )

    properties = page.to_notion_properties()

    assert page.database_key is NotionDatabaseKey.IDEAS
    assert properties["Note"]["title"][0]["text"]["content"] == "Ship a Notion schema registry"
    assert properties["Tags"]["multi_select"] == [{"name": "Idea"}, {"name": "Reference"}]
    assert properties["Source"]["rich_text"][0]["text"]["content"] == "\n".join(
        [
            "type: source",
            "channel: Telegram Bot",
            "captured_at: 2026-08-24T12:30:05+00:00",
            "reference: msg-17",
            "status: ok",
        ]
    )


def test_ideas_page_rejects_unknown_tags_and_repeats() -> None:
    with pytest.raises(ValidationError):
        IdeasPage(note="Idea", tags=("Someday",), source=_SOURCE)

    with pytest.raises(ValidationError):
        IdeasPage(note="Idea", tags=(IdeaTag.IDEA, IdeaTag.IDEA), source=_SOURCE)


def test_quick_notes_page_keeps_tags_free_form_but_clean() -> None:
    page = QuickNotesPage(note="Buy milk", tags=("default",), source=_SOURCE)

    properties = page.to_notion_properties()

    assert page.database_key is NotionDatabaseKey.DEFAULT
    assert properties["Tags"]["multi_select"] == [{"name": "default"}]

    with pytest.raises(ValidationError):
        QuickNotesPage(note="Buy milk", tags=("  ",), source=_SOURCE)

    with pytest.raises(ValidationError):
        QuickNotesPage(note="Buy milk", tags=("a", "a"), source=_SOURCE)


def test_note_source_rejects_naive_capture_time() -> None:
    with pytest.raises(ValidationError):
        NoteSource(channel="Telegram Bot", captured_at=datetime(2026, 8, 24, 12, 0))
