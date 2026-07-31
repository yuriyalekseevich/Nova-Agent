from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from nova_agent.core.exceptions import CaptureParsingError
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
async def test_parser_extracts_summary_and_date() -> None:
    provider = _StubStructuredProvider(
        '{"summary": "Ann\'s Birthday", "extracted_date": "2027-01-31T00:00:00+02:00"}'
    )
    parser = AICaptureRequestParser(provider=provider)

    draft = await parser.parse(
        message=IncomingMessage(user_id=1, chat_id=1, text="remember Ann's birthday Jan 31"),
        context=_context(),
    )

    assert draft.summary == "Ann's Birthday"
    assert draft.extracted_date == datetime(2027, 1, 31, tzinfo=KYIV)
    assert "extracted_date" in provider.calls[0][0]


@pytest.mark.asyncio
async def test_parser_allows_summary_without_date() -> None:
    provider = _StubStructuredProvider('{"summary": "Buy oat milk", "extracted_date": null}')
    parser = AICaptureRequestParser(provider=provider)

    draft = await parser.parse(
        message=IncomingMessage(user_id=1, chat_id=1, text="note that I prefer oat milk"),
        context=_context(),
    )

    assert draft.summary == "Buy oat milk"
    assert draft.extracted_date is None


@pytest.mark.asyncio
async def test_parser_anchors_naive_datetimes_to_session_timezone() -> None:
    provider = _StubStructuredProvider(
        '{"summary": "Dentist", "extracted_date": "2026-08-01T09:30:00"}'
    )
    parser = AICaptureRequestParser(provider=provider)

    draft = await parser.parse(
        message=IncomingMessage(user_id=1, chat_id=1, text="remember dentist Aug 1 9:30"),
        context=_context(),
    )

    assert draft.extracted_date == datetime(2026, 8, 1, 9, 30, tzinfo=KYIV)


@pytest.mark.asyncio
async def test_parser_rejects_empty_summary() -> None:
    provider = _StubStructuredProvider(
        '{"summary": null, "clarification": "What should I remember?"}'
    )
    parser = AICaptureRequestParser(provider=provider)

    with pytest.raises(CaptureParsingError, match="What should I remember"):
        await parser.parse(
            message=IncomingMessage(user_id=1, chat_id=1, text="remember"),
            context=_context(),
        )


@pytest.mark.asyncio
async def test_parser_rejects_invalid_json() -> None:
    provider = _StubStructuredProvider("not-json")
    parser = AICaptureRequestParser(provider=provider)

    with pytest.raises(CaptureParsingError, match="valid JSON"):
        await parser.parse(
            message=IncomingMessage(user_id=1, chat_id=1, text="remember this"),
            context=_context(),
        )
