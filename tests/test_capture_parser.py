from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from nova_agent.config.constants import CAPTURE_REQUEST_UNCLEAR_MESSAGE
from nova_agent.core.exceptions import CaptureParsingError
from nova_agent.models.capture import CaptureCategory, NotionCategory
from nova_agent.models.context import RequestContext
from nova_agent.models.message import IncomingMessage
from nova_agent.services.capture.parser import AICaptureRequestParser

KYIV = ZoneInfo("Europe/Kyiv")
NOW = datetime(2026, 7, 31, 15, 0, tzinfo=KYIV)


class _StubStructuredProvider:
    def __init__(self, payload: str) -> None:
        self._payload = payload
        self.calls: list[tuple[str, str]] = []

    @property
    def name(self) -> str:
        return "stub-structured"

    async def complete_json(self, system_prompt: str, user_prompt: str) -> str:
        self.calls.append((system_prompt, user_prompt))
        return self._payload


def _context() -> RequestContext:
    return RequestContext(
        user_id=1,
        chat_id=1,
        current_datetime=NOW,
        timezone="Europe/Kyiv",
    )


@pytest.mark.asyncio
async def test_parser_extracts_summary_date_category_and_confirmation() -> None:
    provider = _StubStructuredProvider(
        "{"
        '"is_capture_request": true, '
        '"summary": "Ann\'s Birthday", '
        '"extracted_date": "2027-01-31T00:00:00+02:00", '
        '"suggested_category": "note", '
        '"confirmation_text": "I understood you correctly! '
        "You want me to create a note: 'Ann's Birthday'. Should I save it?\""
        "}"
    )
    parser = AICaptureRequestParser(provider=provider)

    draft = await parser.parse(
        message=IncomingMessage(user_id=1, chat_id=1, text="remember Ann's birthday Jan 31"),
        context=_context(),
    )

    assert draft.summary == "Ann's Birthday"
    assert draft.extracted_date == datetime(2027, 1, 31, tzinfo=KYIV)
    assert draft.suggested_category is CaptureCategory.NOTE
    assert "create a note" in draft.confirmation_text
    assert "suggested_category" in provider.calls[0][0]
    assert "notion_category" in provider.calls[0][0]
    assert "confirmation_text" in provider.calls[0][0]


@pytest.mark.asyncio
async def test_parser_maps_reminder_alias_to_task() -> None:
    provider = _StubStructuredProvider(
        "{"
        '"is_capture_request": true, '
        '"summary": "Wish brother good luck", '
        '"extracted_date": "2026-08-01T09:00:00+03:00", '
        '"suggested_category": "reminder", '
        '"confirmation_text": "Should I set the reminder?"'
        "}"
    )
    parser = AICaptureRequestParser(provider=provider)

    draft = await parser.parse(
        message=IncomingMessage(user_id=1, chat_id=1, text="remind me tomorrow"),
        context=_context(),
    )

    assert draft.suggested_category is CaptureCategory.TASK


@pytest.mark.asyncio
async def test_parser_allows_summary_without_date() -> None:
    provider = _StubStructuredProvider(
        "{"
        '"is_capture_request": true, '
        '"summary": "Garage door code is 4920", '
        '"extracted_date": null, '
        '"suggested_category": "note", '
        '"confirmation_text": "Save the note?"'
        "}"
    )
    parser = AICaptureRequestParser(provider=provider)

    draft = await parser.parse(
        message=IncomingMessage(
            user_id=1,
            chat_id=1,
            text="Note down that the garage door code is 4920",
        ),
        context=_context(),
    )

    assert draft.summary == "Garage door code is 4920"
    assert draft.extracted_date is None
    assert draft.suggested_category is CaptureCategory.NOTE


@pytest.mark.asyncio
async def test_parser_anchors_naive_datetimes_to_session_timezone() -> None:
    provider = _StubStructuredProvider(
        "{"
        '"is_capture_request": true, '
        '"summary": "Dentist", '
        '"extracted_date": "2026-08-01T09:30:00", '
        '"suggested_category": "event", '
        '"confirmation_text": "Create the event?"'
        "}"
    )
    parser = AICaptureRequestParser(provider=provider)

    draft = await parser.parse(
        message=IncomingMessage(user_id=1, chat_id=1, text="remember dentist Aug 1 9:30"),
        context=_context(),
    )

    assert draft.extracted_date == datetime(2026, 8, 1, 9, 30, tzinfo=KYIV)
    assert draft.suggested_category is CaptureCategory.EVENT


@pytest.mark.asyncio
async def test_parser_builds_fallback_confirmation_when_missing() -> None:
    provider = _StubStructuredProvider(
        "{"
        '"is_capture_request": true, '
        '"summary": "Buy oat milk", '
        '"extracted_date": null, '
        '"suggested_category": "ambiguous"'
        "}"
    )
    parser = AICaptureRequestParser(provider=provider)

    draft = await parser.parse(
        message=IncomingMessage(user_id=1, chat_id=1, text="save this: buy oat milk"),
        context=_context(),
    )

    assert draft.confirmation_text == "Buy oat milk"


@pytest.mark.asyncio
async def test_parser_rejects_non_capture_request() -> None:
    provider = _StubStructuredProvider(
        '{"is_capture_request": false, "summary": null, '
        '"extracted_date": null, "suggested_category": "ambiguous", '
        '"confirmation_text": null}'
    )
    parser = AICaptureRequestParser(provider=provider)

    with pytest.raises(CaptureParsingError, match=CAPTURE_REQUEST_UNCLEAR_MESSAGE):
        await parser.parse(
            message=IncomingMessage(user_id=1, chat_id=1, text="what time is it"),
            context=_context(),
        )


@pytest.mark.asyncio
async def test_parser_rejects_empty_summary() -> None:
    provider = _StubStructuredProvider(
        '{"is_capture_request": true, "summary": null, '
        '"clarification": "What should I remember?"}'
    )
    parser = AICaptureRequestParser(provider=provider)

    with pytest.raises(CaptureParsingError, match="What should I remember"):
        await parser.parse(
            message=IncomingMessage(user_id=1, chat_id=1, text="remember"),
            context=_context(),
        )


@pytest.mark.asyncio
async def test_parser_extracts_notion_category_from_model() -> None:
    provider = _StubStructuredProvider(
        "{"
        '"is_capture_request": true, '
        '"summary": "https://example.com/great-read", '
        '"extracted_date": null, '
        '"suggested_category": "note", '
        '"notion_category": "bookmark", '
        '"confirmation_text": "Save the bookmark?"'
        "}"
    )
    parser = AICaptureRequestParser(provider=provider)

    draft = await parser.parse(
        message=IncomingMessage(user_id=1, chat_id=1, text="save this link"),
        context=_context(),
    )

    assert draft.notion_category is NotionCategory.BOOKMARK


@pytest.mark.asyncio
async def test_parser_infers_bookmark_category_from_url_summary() -> None:
    provider = _StubStructuredProvider(
        "{"
        '"is_capture_request": true, '
        '"summary": "https://example.com/article", '
        '"extracted_date": null, '
        '"suggested_category": "note", '
        '"confirmation_text": "Save the note?"'
        "}"
    )
    parser = AICaptureRequestParser(provider=provider)

    draft = await parser.parse(
        message=IncomingMessage(user_id=1, chat_id=1, text="save this article"),
        context=_context(),
    )

    assert draft.notion_category is NotionCategory.BOOKMARK


@pytest.mark.asyncio
async def test_parser_detects_ideas_table_from_user_message() -> None:
    provider = _StubStructuredProvider(
        "{"
        '"is_capture_request": true, '
        '"summary": "Buy ball on Friday", '
        '"extracted_date": null, '
        '"suggested_category": "note", '
        '"notion_category": "default", '
        '"confirmation_text": "Save the note?"'
        "}"
    )
    parser = AICaptureRequestParser(provider=provider)

    draft = await parser.parse(
        message=IncomingMessage(
            user_id=1,
            chat_id=1,
            text="i need to add new note to ideas table dont forget to buy ball on friday",
        ),
        context=_context(),
    )

    assert draft.notion_category is NotionCategory.IDEA


@pytest.mark.asyncio
async def test_parser_rejects_invalid_json() -> None:
    provider = _StubStructuredProvider("not-json")
    parser = AICaptureRequestParser(provider=provider)

    with pytest.raises(CaptureParsingError, match="valid JSON"):
        await parser.parse(
            message=IncomingMessage(user_id=1, chat_id=1, text="remember this"),
            context=_context(),
        )


@pytest.mark.asyncio
async def test_parser_extracts_spend_fields_and_category() -> None:
    provider = _StubStructuredProvider(
        "{"
        '"is_capture_request": true, '
        '"summary": "Spent 23 EUR at Studenac market", '
        '"extracted_date": null, '
        '"suggested_category": "note", '
        '"notion_category": "spends", '
        '"amount": 23.0, '
        '"currency": "EUR", '
        '"place": "Studenac", '
        '"expense_type": "Grocery", '
        '"date": "2026-07-31T12:00:00+03:00", '
        '"confirmation_text": "Save this expense?"'
        "}"
    )
    parser = AICaptureRequestParser(provider=provider)

    draft = await parser.parse(
        message=IncomingMessage(
            user_id=1,
            chat_id=1,
            text="was in market studenac and left there 23 euro",
        ),
        context=_context(),
    )

    assert draft.notion_category is NotionCategory.SPENDS
    assert draft.amount == 23.0
    assert draft.currency == "EUR"
    assert draft.place == "Studenac"
    assert draft.expense_type == "Grocery"
    assert draft.extracted_date == datetime(2026, 7, 31, 12, 0, tzinfo=KYIV)


@pytest.mark.asyncio
async def test_parser_defaults_spend_currency_to_eur() -> None:
    provider = _StubStructuredProvider(
        "{"
        '"is_capture_request": true, '
        '"summary": "Spent 15 at market", '
        '"suggested_category": "note", '
        '"notion_category": "spends", '
        '"amount": 15.0, '
        '"place": "market", '
        '"confirmation_text": "Save this expense?"'
        "}"
    )
    parser = AICaptureRequestParser(provider=provider)

    draft = await parser.parse(
        message=IncomingMessage(user_id=1, chat_id=1, text="left there 15"),
        context=_context(),
    )

    assert draft.currency == "EUR"
    assert draft.extracted_date == datetime(2026, 7, 31, 12, 0, tzinfo=KYIV)


@pytest.mark.asyncio
async def test_parser_recovers_yesterday_when_model_returns_placeholder_date() -> None:
    provider = _StubStructuredProvider(
        "{"
        '"is_capture_request": true, '
        '"summary": "Spent 40 EUR at petrol station", '
        '"suggested_category": "note", '
        '"notion_category": "spends", '
        '"amount": 40.0, '
        '"currency": "EUR", '
        '"place": "petrol station", '
        '"date": "<yesterday local date at noon ISO>", '
        '"confirmation_text": "Save this expense?"'
        "}"
    )
    parser = AICaptureRequestParser(provider=provider)

    draft = await parser.parse(
        message=IncomingMessage(
            user_id=1,
            chat_id=1,
            text="yesterday I spent 40 euro at the petrol station",
        ),
        context=_context(),
    )

    assert draft.extracted_date == datetime(2026, 7, 30, 12, 0, tzinfo=KYIV)


@pytest.mark.asyncio
async def test_parser_resolves_last_monday_for_spends() -> None:
    provider = _StubStructuredProvider(
        "{"
        '"is_capture_request": true, '
        '"summary": "Paid 15 EUR for lunch at Studenac", '
        '"suggested_category": "note", '
        '"notion_category": "spends", '
        '"amount": 15.0, '
        '"currency": "EUR", '
        '"place": "Studenac", '
        '"expense_type": "Grocery", '
        '"confirmation_text": "Save this expense?"'
        "}"
    )
    parser = AICaptureRequestParser(provider=provider)

    draft = await parser.parse(
        message=IncomingMessage(
            user_id=1,
            chat_id=1,
            text="last monday I paid 15 euro for lunch at studenac",
        ),
        context=_context(),
    )

    assert draft.extracted_date == datetime(2026, 7, 27, 12, 0, tzinfo=KYIV)


@pytest.mark.asyncio
async def test_parser_snaps_model_noon_default_to_workday_start_without_clock_time() -> None:
    provider = _StubStructuredProvider(
        "{"
        '"is_capture_request": true, '
        '"summary": "Meeting with Atlet company on Monday", '
        '"extracted_date": "2026-08-03T12:00:00+03:00", '
        '"suggested_category": "ambiguous"'
        "}"
    )
    parser = AICaptureRequestParser(provider=provider)

    draft = await parser.parse(
        message=IncomingMessage(
            user_id=1,
            chat_id=1,
            text="Meeting with Atlet company on Monday",
        ),
        context=_context(),
    )

    assert draft.extracted_date == datetime(2026, 8, 3, 9, 0, tzinfo=KYIV)


@pytest.mark.asyncio
async def test_parser_resolves_next_monday_for_future_meeting() -> None:
    provider = _StubStructuredProvider(
        "{"
        '"is_capture_request": true, '
        '"summary": "Meeting with Atlet company on Monday", '
        '"suggested_category": "ambiguous", '
        '"confirmation_text": "Save this meeting?"'
        "}"
    )
    parser = AICaptureRequestParser(provider=provider)

    draft = await parser.parse(
        message=IncomingMessage(
            user_id=1,
            chat_id=1,
            text="I am planning to have a meeting with Atlet company on Monday",
        ),
        context=_context(),
    )

    assert draft.extracted_date == datetime(2026, 8, 3, 9, 0, tzinfo=KYIV)


@pytest.mark.asyncio
async def test_parser_infers_spends_from_expense_keywords() -> None:
    provider = _StubStructuredProvider(
        "{"
        '"is_capture_request": true, '
        '"summary": "Spent 30 on fuel", '
        '"suggested_category": "note", '
        '"confirmation_text": "Save this expense?"'
        "}"
    )
    parser = AICaptureRequestParser(provider=provider)

    draft = await parser.parse(
        message=IncomingMessage(user_id=1, chat_id=1, text="I spent 30 euro on fuel"),
        context=_context(),
    )

    assert draft.notion_category is NotionCategory.SPENDS
