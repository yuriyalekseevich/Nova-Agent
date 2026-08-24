import json
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from nova_agent.config.constants import CALENDAR_REQUEST_UNCLEAR_MESSAGE
from nova_agent.core.exceptions import AIProviderError, EventParsingError
from nova_agent.models.calendar import CalendarAction
from nova_agent.models.context import RequestContext
from nova_agent.models.message import IncomingMessage
from nova_agent.services.calendar.parser import AICalendarRequestParser

KYIV = ZoneInfo("Europe/Kyiv")


class _StubStructuredProvider:
    """Structured provider that replays a canned reply and records its prompts."""

    def __init__(self, reply: str, error: Exception | None = None) -> None:
        self._reply = reply
        self._error = error
        self.system_prompts: list[str] = []
        self.user_prompts: list[str] = []

    @property
    def name(self) -> str:
        return "stub"

    async def complete_json(self, system_prompt: str, user_prompt: str) -> str:
        self.system_prompts.append(system_prompt)
        self.user_prompts.append(user_prompt)
        if self._error is not None:
            raise self._error
        return self._reply


def _reply(**fields: object) -> str:
    return json.dumps(fields)


def _build_context() -> RequestContext:
    return RequestContext(
        user_id=123456,
        chat_id=654321,
        current_datetime=datetime(2026, 7, 30, 15, 30, tzinfo=KYIV),
        timezone="Europe/Kyiv",
        metadata={"request_id": "req-abc123"},
    )


def _build_message(text: str = "Schedule a meeting with John tomorrow at 3 PM") -> IncomingMessage:
    return IncomingMessage(user_id=123456, chat_id=654321, text=text)


async def _parse(
    reply: str,
    error: Exception | None = None,
    *,
    message_text: str = "Schedule a meeting with John tomorrow at 3 PM",
    context: RequestContext | None = None,
    current_datetime: datetime | None = None,
):
    provider = _StubStructuredProvider(reply, error)
    parser = AICalendarRequestParser(provider=provider)
    resolved_context = context or _build_context()
    if current_datetime is not None:
        resolved_context = RequestContext(
            user_id=resolved_context.user_id,
            chat_id=resolved_context.chat_id,
            current_datetime=current_datetime,
            timezone=resolved_context.timezone,
            metadata=resolved_context.metadata,
        )
    return (
        await parser.parse(
            message=_build_message(message_text),
            context=resolved_context,
        ),
        provider,
    )


@pytest.mark.asyncio
async def test_wall_clock_times_are_anchored_to_the_session_timezone() -> None:
    request, _ = await _parse(
        _reply(
            action="create_event",
            summary="Meeting with John",
            start="2026-07-31T15:00:00",
            end="2026-07-31T16:00:00",
        )
    )

    assert request.action is CalendarAction.CREATE_EVENT
    assert request.draft is not None
    assert request.draft.summary == "Meeting with John"
    assert request.draft.window.start == datetime(2026, 7, 31, 15, 0, tzinfo=KYIV)
    assert request.draft.window.start.utcoffset() == timedelta(hours=3)


@pytest.mark.asyncio
async def test_a_missing_end_falls_back_to_the_default_duration() -> None:
    request, _ = await _parse(
        _reply(action="create_event", summary="Standup", start="2026-07-31T15:00:00")
    )

    assert request.draft is not None
    assert request.draft.window.duration == timedelta(minutes=60)


@pytest.mark.asyncio
async def test_the_default_duration_is_configurable() -> None:
    provider = _StubStructuredProvider(
        _reply(action="create_event", summary="Standup", start="2026-07-31T15:00:00")
    )
    parser = AICalendarRequestParser(provider=provider, default_duration_minutes=30)

    request = await parser.parse(message=_build_message(), context=_build_context())

    assert request.draft is not None
    assert request.draft.window.duration == timedelta(minutes=30)


@pytest.mark.asyncio
async def test_an_end_before_the_start_is_repaired_rather_than_booked() -> None:
    request, _ = await _parse(
        _reply(
            action="create_event",
            summary="Standup",
            start="2026-07-31T15:00:00",
            end="2026-07-31T14:00:00",
        )
    )

    assert request.draft is not None
    assert request.draft.window.end == datetime(2026, 7, 31, 16, 0, tzinfo=KYIV)


@pytest.mark.asyncio
async def test_an_explicit_offset_from_the_model_is_respected() -> None:
    request, _ = await _parse(
        _reply(action="create_event", summary="Sync", start="2026-07-31T12:00:00Z")
    )

    assert request.draft is not None
    assert request.draft.window.start == datetime(2026, 7, 31, 12, 0, tzinfo=timezone.utc)


@pytest.mark.asyncio
async def test_a_description_is_carried_through() -> None:
    request, _ = await _parse(
        _reply(
            action="create_event",
            summary="Sync",
            start="2026-07-31T15:00:00",
            description="  Quarterly planning  ",
        )
    )

    assert request.draft is not None
    assert request.draft.description == "Quarterly planning"


@pytest.mark.asyncio
async def test_an_oversized_summary_is_trimmed_instead_of_failing() -> None:
    request, _ = await _parse(
        _reply(action="create_event", summary="x" * 250, start="2026-07-31T15:00:00")
    )

    assert request.draft is not None
    assert len(request.draft.summary) == 100


@pytest.mark.asyncio
async def test_an_availability_question_becomes_a_window() -> None:
    request, _ = await _parse(
        _reply(action="check_availability", start="2026-07-31T09:00:00", end="2026-07-31T18:00:00")
    )

    assert request.action is CalendarAction.CHECK_AVAILABILITY
    assert request.window is not None
    assert request.window.duration == timedelta(hours=9)
    assert request.draft is None


@pytest.mark.asyncio
async def test_an_agenda_question_becomes_a_list_events_window() -> None:
    request, _ = await _parse(
        _reply(
            action="list_events",
            start="2026-07-31T00:00:00+03:00",
            end="2026-07-31T23:59:00+03:00",
        )
    )

    assert request.action is CalendarAction.LIST_EVENTS
    assert request.window is not None
    assert request.window.start == datetime(2026, 7, 31, 0, 0, tzinfo=KYIV)
    assert request.window.end == datetime(2026, 7, 31, 23, 59, 59, tzinfo=KYIV)
    assert request.draft is None


@pytest.mark.asyncio
async def test_a_list_events_request_without_an_end_fills_local_end_of_day() -> None:
    request, _ = await _parse(_reply(action="list_events", start="2026-07-31T00:00:00"))

    assert request.action is CalendarAction.LIST_EVENTS
    assert request.window is not None
    assert request.window.end == datetime(2026, 7, 31, 23, 59, 59, tzinfo=KYIV)


@pytest.mark.asyncio
async def test_a_list_events_request_with_midday_start_covers_the_full_local_day() -> None:
    request, _ = await _parse(
        _reply(action="list_events", start="2026-07-31T15:00:00+03:00"),
        message_text="Do I have meetings tomorrow?",
    )

    assert request.action is CalendarAction.LIST_EVENTS
    assert request.window is not None
    assert request.window.start == datetime(2026, 7, 31, 0, 0, tzinfo=KYIV)
    assert request.window.end == datetime(2026, 7, 31, 23, 59, 59, tzinfo=KYIV)


@pytest.mark.asyncio
async def test_a_list_events_request_uses_weekday_from_message_when_present() -> None:
    request, _ = await _parse(
        _reply(
            action="list_events",
            start="2026-08-11T00:00:00+03:00",
            end="2026-08-11T23:59:00+03:00",
        ),
        message_text="есть ли что-то в понедельник",
        current_datetime=datetime(2026, 8, 14, 15, 0, tzinfo=KYIV),
    )

    assert request.action is CalendarAction.LIST_EVENTS
    assert request.window is not None
    assert request.window.start == datetime(2026, 8, 17, 0, 0, tzinfo=KYIV)
    assert request.window.end == datetime(2026, 8, 17, 23, 59, 59, tzinfo=KYIV)


@pytest.mark.asyncio
async def test_fast_list_events_english_saturday_skips_llm() -> None:
    provider = _StubStructuredProvider(_reply(action="create_event", summary="x", start="2026-08-15T10:00:00+03:00"))
    parser = AICalendarRequestParser(provider)
    context = RequestContext(
        user_id=1,
        chat_id=1,
        current_datetime=datetime(2026, 8, 14, 21, 49, tzinfo=KYIV),
        timezone="Europe/Kyiv",
        metadata={},
    )
    request = await parser.parse(
        message=IncomingMessage(user_id=1, chat_id=1, text="do i have meeting on saturday?"),
        context=context,
    )

    assert request.action is CalendarAction.LIST_EVENTS
    assert provider.user_prompts == []
    assert request.window is not None
    assert request.window.start.date() == date(2026, 8, 15)


@pytest.mark.asyncio
async def test_fast_list_events_russian_saturday_matches_english_equivalent() -> None:
    provider = _StubStructuredProvider(_reply(action="unsupported"))
    parser = AICalendarRequestParser(provider)
    context = RequestContext(
        user_id=1,
        chat_id=1,
        current_datetime=datetime(2026, 8, 14, 21, 49, tzinfo=KYIV),
        timezone="Europe/Kyiv",
        metadata={},
    )
    russian = "Посмотри у меня в календаре, может у меня в субботу есть какие-то митинги?"
    request = await parser.parse(
        message=IncomingMessage(user_id=1, chat_id=1, text=russian),
        context=context,
    )

    assert request.action is CalendarAction.LIST_EVENTS
    assert provider.user_prompts == []
    assert request.window is not None
    assert request.window.start.date() == date(2026, 8, 15)


@pytest.mark.asyncio
async def test_a_list_events_request_without_a_start_asks_instead_of_guessing() -> None:
    request, _ = await _parse(_reply(action="list_events"))

    assert request.action is CalendarAction.UNSUPPORTED


@pytest.mark.asyncio
async def test_find_slots_defaults_start_to_the_session_clock() -> None:
    request, _ = await _parse(_reply(action="find_slots"))

    assert request.action is CalendarAction.FIND_SLOTS
    assert request.window is not None
    assert request.window.start == datetime(2026, 7, 30, 15, 30, tzinfo=KYIV)
    assert request.window.duration == timedelta(minutes=60)


@pytest.mark.asyncio
async def test_find_slots_uses_an_explicit_start_when_provided() -> None:
    request, _ = await _parse(
        _reply(action="find_slots", start="2026-07-31T09:00:00+03:00")
    )

    assert request.action is CalendarAction.FIND_SLOTS
    assert request.window is not None
    assert request.window.start == datetime(2026, 7, 31, 9, 0, tzinfo=KYIV)


@pytest.mark.asyncio
async def test_the_models_clarifying_question_is_passed_to_the_user() -> None:
    request, _ = await _parse(
        _reply(action="unsupported", clarification="Which day did you mean?")
    )

    assert request.action is CalendarAction.UNSUPPORTED
    assert request.clarification == "Which day did you mean?"


@pytest.mark.asyncio
async def test_a_booking_without_a_time_asks_instead_of_guessing() -> None:
    request, _ = await _parse(_reply(action="create_event", summary="Meeting with John"))

    assert request.action is CalendarAction.UNSUPPORTED
    assert request.clarification == CALENDAR_REQUEST_UNCLEAR_MESSAGE


@pytest.mark.asyncio
async def test_a_booking_without_a_title_asks_instead_of_guessing() -> None:
    request, _ = await _parse(_reply(action="create_event", start="2026-07-31T15:00:00"))

    assert request.action is CalendarAction.UNSUPPORTED


@pytest.mark.asyncio
async def test_an_availability_question_without_a_time_asks_for_one() -> None:
    request, _ = await _parse(_reply(action="check_availability"))

    assert request.action is CalendarAction.UNSUPPORTED


@pytest.mark.asyncio
async def test_an_unknown_action_degrades_to_a_question() -> None:
    request, _ = await _parse(_reply(action="delete_everything", summary="x"))

    assert request.action is CalendarAction.UNSUPPORTED


@pytest.mark.asyncio
async def test_delete_event_extracts_title_and_optional_day_window() -> None:
    request, _ = await _parse(
        _reply(
            action="delete_event",
            summary="Danylo's Birthday",
            start="2026-10-16T00:00:00+03:00",
            end="2026-10-16T23:59:00+03:00",
        )
    )

    assert request.action is CalendarAction.DELETE_EVENT
    assert request.query == "Danylo's Birthday"
    assert request.window is not None
    assert request.window.start.day == 16
    assert request.window.start.month == 10


@pytest.mark.asyncio
async def test_delete_event_without_date_omits_window() -> None:
    request, _ = await _parse(
        _reply(action="delete_event", summary="Danylo's Birthday")
    )

    assert request.action is CalendarAction.DELETE_EVENT
    assert request.query == "Danylo's Birthday"
    assert request.window is None


@pytest.mark.asyncio
async def test_delete_event_reanchors_hallucinated_year() -> None:
    request, _ = await _parse(
        _reply(
            action="delete_event",
            summary="Meeting with SARA",
            start="2021-08-01T12:00:00+02:00",
            end="2021-08-01T13:00:00+02:00",
        )
    )

    assert request.action is CalendarAction.DELETE_EVENT
    assert request.window is not None
    assert request.window.start.year == 2026
    assert request.window.start.month == 8
    assert request.window.start.day == 1


@pytest.mark.asyncio
async def test_delete_all_flag_allows_missing_summary() -> None:
    request, _ = await _parse(
        '{"action": "delete_event", "summary": null, "delete_all": true, '
        '"start": "2026-08-01T00:00:00+03:00", "end": "2026-08-01T23:59:00+03:00"}'
    )

    assert request.action is CalendarAction.DELETE_EVENT
    assert request.delete_all is True
    assert request.query is None


@pytest.mark.asyncio
async def test_an_action_is_matched_case_insensitively() -> None:
    request, _ = await _parse(
        _reply(action="  CREATE_EVENT ", summary="Sync", start="2026-07-31T15:00:00")
    )

    assert request.action is CalendarAction.CREATE_EVENT


@pytest.mark.asyncio
async def test_a_fenced_json_reply_is_still_understood() -> None:
    reply = '```json\n{"action": "create_event", "summary": "Sync", "start": "2026-07-31T15:00:00"}\n```'
    request, _ = await _parse(reply)

    assert request.action is CalendarAction.CREATE_EVENT


@pytest.mark.asyncio
async def test_unknown_extra_fields_are_ignored() -> None:
    request, _ = await _parse(
        _reply(
            action="create_event",
            summary="Sync",
            start="2026-07-31T15:00:00",
            attendees=["john@example.com"],
        )
    )

    assert request.action is CalendarAction.CREATE_EVENT


@pytest.mark.asyncio
async def test_a_non_json_reply_is_reported_as_a_parsing_error() -> None:
    with pytest.raises(EventParsingError):
        await _parse("I am afraid I cannot do that")


@pytest.mark.asyncio
async def test_a_json_array_is_reported_as_a_parsing_error() -> None:
    with pytest.raises(EventParsingError):
        await _parse('[{"action": "create_event"}]')


@pytest.mark.asyncio
async def test_wrongly_typed_fields_are_reported_as_a_parsing_error() -> None:
    with pytest.raises(EventParsingError):
        await _parse(_reply(action="create_event", summary={"nested": "object"}))


@pytest.mark.asyncio
async def test_an_unparsable_datetime_is_reported_as_a_parsing_error() -> None:
    with pytest.raises(EventParsingError):
        await _parse(_reply(action="create_event", summary="Sync", start="next tuesday-ish"))


@pytest.mark.asyncio
async def test_provider_failures_are_not_swallowed() -> None:
    with pytest.raises(AIProviderError):
        await _parse("", error=AIProviderError("provider down"))


@pytest.mark.asyncio
async def test_the_prompt_grounds_the_model_in_the_users_clock() -> None:
    _, provider = await _parse(
        _reply(action="create_event", summary="Sync", start="2026-07-31T15:00:00")
    )

    system_prompt = provider.system_prompts[0]
    assert "2026-07-30T15:30:00+03:00" in system_prompt
    assert "Europe/Kyiv" in system_prompt
    assert "24-hour military format" in system_prompt
    assert "Do not default to midnight UTC" in system_prompt
    assert "list_events" in system_prompt
    assert "find_slots" in system_prompt
    assert "working hours" in system_prompt
    assert provider.user_prompts == ["Schedule a meeting with John tomorrow at 3 PM"]


@pytest.mark.asyncio
async def test_the_prompt_never_carries_internal_identifiers() -> None:
    _, provider = await _parse(
        _reply(action="create_event", summary="Sync", start="2026-07-31T15:00:00")
    )

    payload = " ".join(provider.system_prompts + provider.user_prompts)
    assert "123456" not in payload
    assert "654321" not in payload
    assert "req-abc123" not in payload


def test_a_nonsensical_default_duration_fails_fast() -> None:
    with pytest.raises(ValueError):
        AICalendarRequestParser(provider=_StubStructuredProvider("{}"), default_duration_minutes=0)
