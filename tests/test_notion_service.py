import asyncio
import time
from datetime import date, datetime, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest
from notion_client.errors import APIErrorCode, APIResponseError
from tenacity import wait_none

from nova_agent.core.exceptions import ConfigurationError, NotionSchemaMismatchError
from nova_agent.models.notion import (
    FitnessLog,
    FitnessPage,
    NotionDateValue,
    SpendsPage,
    SpendType,
    TravelLog,
    TravelPage,
)
from nova_agent.services.notes.notion import (
    QUICK_NOTES_SOURCE_VALUE,
    NotionService,
    _build_quick_notes_properties,
    _build_spends_properties,
    _call_notion,
    _is_retryable_notion_error,
    _normalize_notion_id,
    notion_category_label,
)


@pytest.fixture
def _no_retry_backoff() -> None:
    """Keep retry semantics but skip the exponential sleeps."""
    original = _call_notion.retry.wait
    _call_notion.retry.wait = wait_none()
    yield
    _call_notion.retry.wait = original


def _unthrottled(**kwargs) -> NotionService:
    """A service that does not pace itself, so tests stay fast."""
    kwargs.setdefault("api_key", "secret_test")
    return NotionService(min_request_interval_seconds=0, **kwargs)


def _api_error(status: int, code: str, message: str = "boom") -> APIResponseError:
    return APIResponseError(
        response=MagicMock(status_code=status),
        message=message,
        code=code,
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


@pytest.mark.asyncio
async def test_create_page_routes_by_the_model_not_by_a_category_string() -> None:
    """The page type picks the database, so a tool cannot post to the wrong one."""
    client = MagicMock()
    client.pages.create = AsyncMock(return_value={"id": "page-1"})

    service = _unthrottled(databases={"default": "db-default", "fitness": "db-fitness"})
    service._client = client  # noqa: SLF001

    saved = await service.create_page(
        FitnessPage(
            occurred_at=datetime(2026, 8, 24, 12, 30, 5, tzinfo=timezone.utc),
            log=FitnessLog(workout="Legs"),
        )
    )

    assert saved is True
    payload = client.pages.create.await_args.kwargs
    assert payload["parent"] == {"database_id": "db-fitness"}
    assert payload["properties"]["Date"]["title"][0]["text"]["content"] == "2026-08-24 12:30:05 UTC"


@pytest.mark.asyncio
async def test_create_page_falls_back_to_quick_notes_when_a_database_is_unconfigured() -> None:
    client = MagicMock()
    client.pages.create = AsyncMock(return_value={"id": "page-1"})

    service = _unthrottled(databases={"default": "db-default", "travel": "<db-id>"})
    service._client = client  # noqa: SLF001

    saved = await service.create_page(
        TravelPage(
            occurred_at=datetime(2026, 8, 24, tzinfo=timezone.utc),
            log=TravelLog(trip="Vienna"),
        )
    )

    assert saved is True
    assert client.pages.create.await_args.kwargs["parent"] == {"database_id": "db-default"}


@pytest.mark.asyncio
async def test_create_page_reports_a_schema_mismatch_instead_of_a_silent_false() -> None:
    client = MagicMock()
    client.pages.create = AsyncMock(
        side_effect=_api_error(400, "validation_error", "Log is not a property that exists.")
    )

    service = _unthrottled(databases={"default": "db-default", "fitness": "db-fitness"})
    service._client = client  # noqa: SLF001

    with pytest.raises(NotionSchemaMismatchError):
        await service.create_page(
            FitnessPage(
                occurred_at=datetime(2026, 8, 24, tzinfo=timezone.utc),
                log=FitnessLog(workout="Legs"),
            )
        )


@pytest.mark.asyncio
async def test_create_spend_keeps_the_note_when_the_column_exists() -> None:
    client = MagicMock()
    client.databases.retrieve = AsyncMock(
        return_value={"properties": {"Place": {"type": "title"}, "Note": {"type": "rich_text"}}}
    )
    client.pages.create = AsyncMock(return_value={"id": "page-1"})

    service = _unthrottled(databases={"default": "db-default", "spends": "db-spends"})
    service._client = client  # noqa: SLF001

    saved = await service.create_spend(
        SpendsPage(
            place="Bauhaus",
            spend_type=SpendType.TOOLS,
            amount=50.0,
            spend_date=NotionDateValue(start=date(2026, 8, 14)),
            note="a new drill",
        )
    )

    assert saved is True
    properties = client.pages.create.await_args.kwargs["properties"]
    assert properties["Note"]["rich_text"][0]["text"]["content"] == "a new drill"


@pytest.mark.asyncio
async def test_create_spend_drops_the_note_rather_than_failing_an_older_database() -> None:
    client = MagicMock()
    client.databases.retrieve = AsyncMock(
        return_value={"properties": {"Place": {"type": "title"}, "Amount": {"type": "number"}}}
    )
    client.pages.create = AsyncMock(return_value={"id": "page-1"})

    service = _unthrottled(databases={"default": "db-default", "spends": "db-spends"})
    service._client = client  # noqa: SLF001

    saved = await service.create_spend(
        SpendsPage(
            place="Studenac",
            spend_type=SpendType.GROCERY,
            amount=23.0,
            spend_date=NotionDateValue(start=date(2026, 8, 14)),
            note="bread",
        )
    )

    assert saved is True
    properties = client.pages.create.await_args.kwargs["properties"]
    assert "Note" not in properties
    assert properties["Amount"]["number"] == 23.0


@pytest.mark.asyncio
async def test_create_spend_without_a_note_never_inspects_the_schema() -> None:
    client = MagicMock()
    client.databases.retrieve = AsyncMock(return_value={"properties": {}})
    client.pages.create = AsyncMock(return_value={"id": "page-1"})

    service = _unthrottled(databases={"default": "db-default", "spends": "db-spends"})
    service._client = client  # noqa: SLF001

    await service.create_spend(
        SpendsPage(
            place="Studenac",
            spend_type=SpendType.GROCERY,
            amount=23.0,
            spend_date=NotionDateValue(start=date(2026, 8, 14)),
        )
    )

    client.databases.retrieve.assert_not_called()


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


def test_retry_predicate_targets_rate_limits_and_server_faults() -> None:
    assert _is_retryable_notion_error(_api_error(429, APIErrorCode.RateLimited)) is True
    assert _is_retryable_notion_error(_api_error(502, "bad_gateway")) is True
    assert _is_retryable_notion_error(_api_error(400, "validation_error")) is False
    assert _is_retryable_notion_error(_api_error(404, "object_not_found")) is False
    # A local timeout is the caller's latency budget, not a transient fault.
    assert _is_retryable_notion_error(asyncio.TimeoutError()) is False


@pytest.mark.asyncio
async def test_create_note_retries_a_rate_limited_write(_no_retry_backoff: None) -> None:
    client = MagicMock()
    client.pages.create = AsyncMock(
        side_effect=[
            _api_error(429, APIErrorCode.RateLimited, "rate limited"),
            {"id": "page-1"},
        ]
    )

    service = _unthrottled(databases={"default": "db-quick-notes"})
    service._client = client  # noqa: SLF001

    saved = await service.create_note(title="Buy milk", category="default")

    assert saved is True
    assert client.pages.create.await_count == 2


@pytest.mark.asyncio
async def test_create_note_gives_up_after_the_attempt_budget(_no_retry_backoff: None) -> None:
    client = MagicMock()
    client.pages.create = AsyncMock(
        side_effect=_api_error(503, "service_unavailable", "unavailable")
    )

    service = _unthrottled(databases={"default": "db-quick-notes"})
    service._client = client  # noqa: SLF001

    saved = await service.create_note(title="Buy milk", category="default")

    assert saved is False
    assert client.pages.create.await_count == 3


@pytest.mark.asyncio
async def test_validation_errors_are_not_retried(_no_retry_backoff: None) -> None:
    client = MagicMock()
    client.pages.create = AsyncMock(
        side_effect=_api_error(400, "validation_error", "Type is not a property that exists.")
    )

    service = _unthrottled(databases={"default": "db-default", "spends": "db-spends"})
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

    assert client.pages.create.await_count == 1


@pytest.mark.asyncio
async def test_throttle_paces_consecutive_requests() -> None:
    service = NotionService(
        api_key="secret_test",
        databases={"default": "db-default"},
        min_request_interval_seconds=0.05,
    )

    started = time.monotonic()
    await service._throttle()  # noqa: SLF001
    await service._throttle()  # noqa: SLF001
    await service._throttle()  # noqa: SLF001
    elapsed = time.monotonic() - started

    assert elapsed >= 0.1


@pytest.mark.asyncio
async def test_throttle_is_disabled_when_interval_is_zero() -> None:
    service = _unthrottled(databases={"default": "db-default"})

    started = time.monotonic()
    for _ in range(50):
        await service._throttle()  # noqa: SLF001

    assert time.monotonic() - started < 0.05


def test_logs_database_is_never_a_note_destination() -> None:
    service = _unthrottled(
        databases={"default": "db-default", "logs": "db-logs"},
        logs_database_id="",
    )

    assert service.logs_database_id == "db-logs"
    assert service._resolve_database_id("logs") == "db-default"  # noqa: SLF001
    assert service._unique_database_ids() == ["db-default"]  # noqa: SLF001


def test_explicit_logs_database_id_wins_and_is_normalized() -> None:
    service = _unthrottled(
        databases={"default": "db-default"},
        logs_database_id="3bc6ce400f9d80c8aad1e873d23924a2",
    )

    assert service.logs_database_id == "3bc6ce40-0f9d-80c8-aad1-e873d23924a2"


@pytest.mark.asyncio
async def test_write_error_log_posts_date_title_and_log_body() -> None:
    client = MagicMock()
    client.pages.create = AsyncMock(return_value={"id": "page-1"})

    service = _unthrottled(databases={"default": "db-default"}, logs_database_id="db-logs")
    service._client = client  # noqa: SLF001

    written = await service.write_error_log(
        "18:04:11 | ERROR | nova_agent.telegram.handlers | boom",
        occurred_at=datetime(2026, 8, 24, 12, 30, 5, tzinfo=timezone.utc),
    )

    assert written is True
    payload = client.pages.create.await_args.kwargs
    assert payload["parent"] == {"database_id": "db-logs"}
    assert payload["properties"]["Date"]["title"][0]["text"]["content"] == (
        "2026-08-24 12:30:05 UTC"
    )
    assert payload["properties"]["Log"]["rich_text"][0]["text"]["content"].endswith("boom")


@pytest.mark.asyncio
async def test_write_error_log_is_a_no_op_without_a_logs_database() -> None:
    client = MagicMock()
    client.pages.create = AsyncMock(return_value={"id": "page-1"})

    service = _unthrottled(databases={"default": "db-default"})
    service._client = client  # noqa: SLF001

    assert await service.write_error_log("boom") is False
    client.pages.create.assert_not_awaited()


@pytest.mark.asyncio
async def test_write_error_log_swallows_failures(_no_retry_backoff: None) -> None:
    client = MagicMock()
    client.pages.create = AsyncMock(side_effect=_api_error(429, APIErrorCode.RateLimited))

    service = _unthrottled(databases={"default": "db-default"}, logs_database_id="db-logs")
    service._client = client  # noqa: SLF001

    # Must never raise: the caller is the logging handler.
    assert await service.write_error_log("boom") is False
    assert client.pages.create.await_count == 3


@pytest.mark.asyncio
async def test_write_error_log_substitutes_a_placeholder_for_blank_messages() -> None:
    client = MagicMock()
    client.pages.create = AsyncMock(return_value={"id": "page-1"})

    service = _unthrottled(databases={"default": "db-default"}, logs_database_id="db-logs")
    service._client = client  # noqa: SLF001

    assert await service.write_error_log("   ") is True
    properties = client.pages.create.await_args.kwargs["properties"]
    assert properties["Log"]["rich_text"][0]["text"]["content"] == "(empty error log)"


def test_normalize_notion_id_from_compact_form() -> None:
    assert _normalize_notion_id("3bc6ce400f9d80c8aad1e873d23924a2") == (
        "3bc6ce40-0f9d-80c8-aad1-e873d23924a2"
    )


def test_normalize_notion_id_keeps_dashed_form() -> None:
    dashed = "3bc6ce40-0f9d-80c8-aad1-e873d23924a2"
    assert _normalize_notion_id(dashed) == dashed
