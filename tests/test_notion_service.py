from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest

from nova_agent.core.exceptions import ConfigurationError, NotionSchemaMismatchError
from nova_agent.services.notes.notion import (
    QUICK_NOTES_SOURCE_VALUE,
    NotionService,
    _build_quick_notes_properties,
    _build_spends_properties,
    notion_category_label,
)


def test_notion_category_label_maps_known_categories() -> None:
    assert notion_category_label("idea") == "Ideas Hub"
    assert notion_category_label("bookmark") == "Bookmarks"
    assert notion_category_label("spends") == "Spends"
    assert notion_category_label("unknown") == "Default"


def test_notion_service_rejects_missing_api_key() -> None:
    with pytest.raises(ConfigurationError):
        NotionService(api_key="", databases={"default": "db-1"})


def test_resolve_database_id_routes_idea_category_to_ideas_database() -> None:
    service = NotionService(
        api_key="secret_test",
        databases={"default": "db-default", "Ideas": "db-ideas"},
    )

    assert service._resolve_database_id("idea") == "db-ideas"  # noqa: SLF001


def test_resolve_database_id_falls_back_to_default_for_placeholder_category() -> None:
    service = NotionService(
        api_key="secret_test",
        databases={
            "default": "db-default",
            "ideas": "db-ideas",
            "knowledge": "<db-id>",
            "bookmarks": "",
        },
    )

    assert service._resolve_database_id("knowledge") == "db-default"  # noqa: SLF001
    assert service._resolve_database_id("bookmark") == "db-default"  # noqa: SLF001


def test_build_quick_notes_properties_matches_workspace_schema() -> None:
    properties = _build_quick_notes_properties(title="Buy milk", category="default")

    assert properties["Note"]["title"][0]["text"]["content"] == "Buy milk"
    assert properties["Tags"]["multi_select"][0]["name"] == "default"
    assert properties["Source"]["rich_text"][0]["text"]["content"] == QUICK_NOTES_SOURCE_VALUE
    assert properties["Created"]["date"]["start"].endswith("+00:00")


@pytest.mark.asyncio
async def test_create_knowledge_note_falls_back_to_default_when_unconfigured() -> None:
    client = MagicMock()
    client.pages.create = AsyncMock(return_value={"id": "page-1"})

    service = NotionService(
        api_key="secret_test",
        databases={"default": "db-default", "knowledge": "<db-id>"},
    )
    service._client = client  # noqa: SLF001

    saved = await service.create_note(title="Repeat Flutter rules", category="knowledge")

    assert saved is True
    payload = client.pages.create.await_args.kwargs
    assert payload["parent"] == {"database_id": "db-default"}
    assert payload["properties"]["Note"]["title"][0]["text"]["content"] == "Repeat Flutter rules"
    client = MagicMock()
    client.pages.create = AsyncMock(return_value={"id": "page-1"})

    service = NotionService(
        api_key="secret_test",
        databases={"default": "db-quick-notes"},
    )
    service._client = client  # noqa: SLF001

    saved = await service.create_note(title="Meeting notes", category="default")

    assert saved is True
    client.pages.create.assert_awaited_once()
    client.databases.retrieve.assert_not_called()
    properties = client.pages.create.await_args.kwargs["properties"]
    assert properties["Note"]["title"][0]["text"]["content"] == "Meeting notes"
    assert properties["Tags"]["multi_select"][0]["name"] == "default"
    assert properties["Source"]["rich_text"][0]["text"]["content"] == QUICK_NOTES_SOURCE_VALUE
    assert "start" in properties["Created"]["date"]


@pytest.mark.asyncio
async def test_create_idea_note_uses_ideas_database_not_quick_notes() -> None:
    client = MagicMock()
    client.databases.retrieve = AsyncMock(
        return_value={"properties": {"Name": {"type": "title"}}}
    )
    client.pages.create = AsyncMock(return_value={"id": "page-1"})

    service = NotionService(
        api_key="secret_test",
        databases={"default": "db-quick-notes", "ideas": "db-ideas"},
    )
    service._client = client  # noqa: SLF001

    saved = await service.create_note(title="Buy ball on Friday", category="idea")

    assert saved is True
    payload = client.pages.create.await_args.kwargs
    assert payload["parent"] == {"database_id": "db-ideas"}
    assert "Tags" not in payload["properties"]


@pytest.mark.asyncio
async def test_create_note_posts_title_and_body_to_non_default_database() -> None:
    client = MagicMock()
    client.databases.retrieve = AsyncMock(
        return_value={"properties": {"Name": {"type": "title"}}}
    )
    client.pages.create = AsyncMock(return_value={"id": "page-1"})

    service = NotionService(
        api_key="secret_test",
        databases={"default": "db-default", "fitness": "db-fitness"},
    )
    service._client = client  # noqa: SLF001

    saved = await service.create_note(
        title="Morning run",
        body="5 km easy pace",
        category="fitness",
    )

    assert saved is True
    client.pages.create.assert_awaited_once()
    payload = client.pages.create.await_args.kwargs
    assert payload["parent"] == {"database_id": "db-fitness"}
    assert payload["properties"]["Name"]["title"][0]["text"]["content"] == "Morning run"
    assert payload["children"][0]["type"] == "paragraph"


@pytest.mark.asyncio
async def test_create_spend_note_uses_spends_database_and_properties() -> None:
    client = MagicMock()
    client.databases.retrieve = AsyncMock(
        return_value={
            "properties": {
                "Name": {"type": "title"},
                "Amount": {"type": "number"},
                "Currency": {"type": "select"},
                "Date": {"type": "date"},
            }
        }
    )
    client.pages.create = AsyncMock(return_value={"id": "page-1"})

    service = NotionService(
        api_key="secret_test",
        databases={"default": "db-default", "spends": "db-spends"},
    )
    service._client = client  # noqa: SLF001

    saved = await service.create_note(
        title="Spent 23 EUR at Studenac market",
        category="spends",
        amount=23.0,
        currency="EUR",
        place="Studenac",
        expense_type="Grocery",
    )

    assert saved is True
    payload = client.pages.create.await_args.kwargs
    assert payload["parent"] == {"database_id": "db-spends"}
    properties = payload["properties"]
    assert properties["Place"]["title"][0]["text"]["content"] == "Studenac"
    assert properties["Type"]["select"]["name"] == "Grocery"
    assert properties["Amount"]["number"] == 23.0
    assert properties["Currency"]["select"]["name"] == "EUR"
    assert "start" in properties["Date"]["date"]


@pytest.mark.asyncio
async def test_create_spend_note_skips_note_column_when_not_in_database() -> None:
    client = MagicMock()
    client.databases.retrieve = AsyncMock(
        return_value={
            "properties": {
                "Place": {"type": "title"},
                "Type": {"type": "select"},
                "Amount": {"type": "number"},
                "Currency": {"type": "select"},
                "Date": {"type": "date"},
            }
        }
    )
    client.pages.create = AsyncMock(return_value={"id": "page-1"})

    service = NotionService(
        api_key="secret_test",
        databases={"default": "db-default", "spends": "db-spends"},
    )
    service._client = client  # noqa: SLF001

    saved = await service.create_note(
        title="Spent 23 EUR at Studenac",
        category="spends",
        amount=23.0,
        currency="EUR",
        place="Studenac",
        expense_type="Grocery",
        note="bread",
    )

    assert saved is True
    properties = client.pages.create.await_args.kwargs["properties"]
    assert "Note" not in properties


@pytest.mark.asyncio
async def test_create_spend_note_raises_schema_mismatch_on_required_column_error() -> None:
    from notion_client.errors import APIResponseError

    client = MagicMock()
    client.pages.create = AsyncMock(
        side_effect=APIResponseError(
            response=MagicMock(status_code=400),
            message="Type is not a property that exists.",
            code="validation_error",
        )
    )

    service = NotionService(
        api_key="secret_test",
        databases={"default": "db-default", "spends": "db-spends"},
    )
    service._client = client  # noqa: SLF001

    with pytest.raises(NotionSchemaMismatchError):
        await service.create_note(
            title="Spent 23 EUR",
            category="spends",
            amount=23.0,
            currency="EUR",
            place="Studenac",
            expense_type="Grocery",
        )


def test_build_spends_properties_maps_exact_notion_schema() -> None:
    properties = _build_spends_properties(
        place="Bauhaus",
        expense_type="Tools",
        amount=50.0,
        currency="EUR",
        spend_date=datetime(2026, 8, 14, 12, 0, tzinfo=timezone.utc),
        note="bought a new drill",
    )

    assert properties["Place"]["title"][0]["text"]["content"] == "Bauhaus"
    assert properties["Type"]["select"]["name"] == "Tools"
    assert properties["Amount"]["number"] == 50.0
    assert properties["Currency"]["select"]["name"] == "EUR"
    assert properties["Date"]["date"]["start"] == "2026-08-14"
    assert properties["Note"]["rich_text"][0]["text"]["content"] == "bought a new drill"


def test_build_spends_properties_omits_note_when_empty() -> None:
    properties = _build_spends_properties(
        place="Studenac",
        expense_type=None,
        amount=10.0,
        currency="EUR",
        spend_date=None,
        note=None,
    )

    assert properties["Type"]["select"]["name"] == "Other"
    assert "Note" not in properties
