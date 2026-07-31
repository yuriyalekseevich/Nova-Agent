import time
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from googleapiclient.errors import HttpError  # type: ignore[import-untyped]

from nova_agent.core.exceptions import CalendarUnavailableError, ConfigurationError
from nova_agent.services.calendar.service import GoogleCalendarService

KYIV = ZoneInfo("Europe/Kyiv")
START = datetime(2026, 7, 31, 15, 0, tzinfo=KYIV)
END = datetime(2026, 7, 31, 16, 0, tzinfo=KYIV)
CALENDAR_ID = "primary"


class _FakeRequest:
    """A prepared Google API call that replays a canned result."""

    def __init__(self, result: dict[str, Any], error: Exception | None = None, delay: float = 0.0):
        self._result = result
        self._error = error
        self._delay = delay

    def execute(self) -> dict[str, Any]:
        if self._delay:
            time.sleep(self._delay)
        if self._error is not None:
            raise self._error
        return self._result


class _FakeFreeBusy:
    def __init__(self, response: dict[str, Any], error: Exception | None = None, delay: float = 0.0):
        self._response = response
        self._error = error
        self._delay = delay
        self.last_body: dict[str, Any] | None = None

    def query(self, *, body: dict[str, Any]) -> _FakeRequest:
        self.last_body = body
        return _FakeRequest(self._response, self._error, self._delay)


class _FakeEvents:
    def __init__(
        self,
        response: dict[str, Any] | None = None,
        error: Exception | None = None,
        list_response: dict[str, Any] | None = None,
    ):
        self._response = response if response is not None else {"id": "evt-1"}
        self._error = error
        self._list_response = list_response if list_response is not None else {"items": []}
        self.last_calendar_id: str | None = None
        self.last_body: dict[str, Any] | None = None
        self.last_list_kwargs: dict[str, Any] | None = None
        self.last_delete_event_id: str | None = None
        self.call_count = 0
        self.list_call_count = 0
        self.delete_call_count = 0

    def insert(self, *, calendarId: str, body: dict[str, Any]) -> _FakeRequest:  # noqa: N803
        self.call_count += 1
        self.last_calendar_id = calendarId
        self.last_body = body
        return _FakeRequest(self._response, self._error)

    def list(  # noqa: A003
        self,
        *,
        calendarId: str,  # noqa: N803
        timeMin: str,  # noqa: N803
        timeMax: str,  # noqa: N803
        singleEvents: bool = True,  # noqa: N803
        orderBy: str = "startTime",  # noqa: N803
        q: str | None = None,
        maxResults: int = 50,  # noqa: N803
    ) -> _FakeRequest:
        self.list_call_count += 1
        self.last_calendar_id = calendarId
        self.last_list_kwargs = {
            "calendarId": calendarId,
            "timeMin": timeMin,
            "timeMax": timeMax,
            "singleEvents": singleEvents,
            "orderBy": orderBy,
            "q": q,
            "maxResults": maxResults,
        }
        return _FakeRequest(self._list_response, self._error)

    def delete(self, *, calendarId: str, eventId: str) -> _FakeRequest:  # noqa: N803
        self.delete_call_count += 1
        self.last_calendar_id = calendarId
        self.last_delete_event_id = eventId
        return _FakeRequest({}, self._error)


class _FakeCalendarApiClient:
    def __init__(self, freebusy: _FakeFreeBusy, events: _FakeEvents) -> None:
        self._freebusy = freebusy
        self._events = events

    def freebusy(self) -> _FakeFreeBusy:
        return self._freebusy

    def events(self) -> _FakeEvents:
        return self._events


def _build_service(
    freebusy: _FakeFreeBusy | None = None,
    events: _FakeEvents | None = None,
    calendar_id: str = CALENDAR_ID,
    timeout_seconds: float = 20.0,
) -> tuple[GoogleCalendarService, _FakeFreeBusy, _FakeEvents]:
    free_busy = freebusy or _FakeFreeBusy({"calendars": {CALENDAR_ID: {"busy": []}}})
    event_resource = events or _FakeEvents({"id": "evt-1", "htmlLink": "https://cal/evt-1"})
    client = _FakeCalendarApiClient(free_busy, event_resource)
    service = GoogleCalendarService(
        credentials_path="credentials/does-not-need-to-exist.json",
        calendar_id=calendar_id,
        timeout_seconds=timeout_seconds,
        client_factory=lambda: client,
    )
    return service, free_busy, event_resource


def _http_error(status: int) -> HttpError:
    class _Response:
        def __init__(self) -> None:
            self.status = status
            self.reason = "denied"

    return HttpError(resp=_Response(), content=b"{}")  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_availability_is_true_when_no_busy_blocks_are_returned() -> None:
    service, _, _ = _build_service()

    assert await service.check_availability(START, END) is True


@pytest.mark.asyncio
async def test_availability_is_false_when_a_busy_block_overlaps() -> None:
    freebusy = _FakeFreeBusy(
        {"calendars": {CALENDAR_ID: {"busy": [{"start": START.isoformat(), "end": END.isoformat()}]}}}
    )
    service, _, _ = _build_service(freebusy=freebusy)

    assert await service.check_availability(START, END) is False


@pytest.mark.asyncio
async def test_availability_query_sends_the_window_and_calendar_id() -> None:
    service, freebusy, _ = _build_service()

    await service.check_availability(START, END)

    assert freebusy.last_body == {
        "timeMin": "2026-07-31T15:00:00+03:00",
        "timeMax": "2026-07-31T16:00:00+03:00",
        "items": [{"id": CALENDAR_ID}],
    }


@pytest.mark.asyncio
async def test_availability_reads_the_calendar_google_resolved_our_alias_to() -> None:
    """Google may answer a 'primary' query with the calendar's real address."""
    freebusy = _FakeFreeBusy({"calendars": {"owner@example.com": {"busy": [{"start": "x"}]}}})
    service, _, _ = _build_service(freebusy=freebusy)

    assert await service.check_availability(START, END) is False


@pytest.mark.asyncio
async def test_availability_fails_loudly_when_the_answer_is_ambiguous() -> None:
    freebusy = _FakeFreeBusy({"calendars": {"a@example.com": {"busy": []}, "b@example.com": {}}})
    service, _, _ = _build_service(freebusy=freebusy)

    with pytest.raises(CalendarUnavailableError):
        await service.check_availability(START, END)


@pytest.mark.asyncio
async def test_availability_surfaces_per_calendar_errors() -> None:
    freebusy = _FakeFreeBusy(
        {"calendars": {CALENDAR_ID: {"errors": [{"reason": "notFound"}], "busy": []}}}
    )
    service, _, _ = _build_service(freebusy=freebusy)

    with pytest.raises(CalendarUnavailableError):
        await service.check_availability(START, END)


@pytest.mark.asyncio
async def test_availability_rejects_an_empty_response() -> None:
    service, _, _ = _build_service(freebusy=_FakeFreeBusy({}))

    with pytest.raises(CalendarUnavailableError):
        await service.check_availability(START, END)


@pytest.mark.asyncio
async def test_naive_datetimes_are_refused_before_any_api_call() -> None:
    service, freebusy, _ = _build_service()

    with pytest.raises(ValueError):
        await service.check_availability(START.replace(tzinfo=None), END)

    assert freebusy.last_body is None


@pytest.mark.asyncio
async def test_backwards_window_is_refused() -> None:
    service, _, _ = _build_service()

    with pytest.raises(ValueError):
        await service.check_availability(END, START)


@pytest.mark.asyncio
async def test_create_event_sends_rfc3339_times_with_the_named_zone() -> None:
    service, _, events = _build_service()

    await service.create_event(summary="Meeting with John", start_time=START, end_time=END)

    assert events.last_calendar_id == CALENDAR_ID
    assert events.last_body == {
        "summary": "Meeting with John",
        "start": {"dateTime": "2026-07-31T15:00:00+03:00", "timeZone": "Europe/Kyiv"},
        "end": {"dateTime": "2026-07-31T16:00:00+03:00", "timeZone": "Europe/Kyiv"},
    }


@pytest.mark.asyncio
async def test_create_event_returns_the_created_resource() -> None:
    service, _, _ = _build_service()

    event = await service.create_event(summary="Standup", start_time=START, end_time=END)

    assert event["id"] == "evt-1"


@pytest.mark.asyncio
async def test_create_event_includes_a_description_only_when_it_has_content() -> None:
    service, _, events = _build_service()

    await service.create_event(
        summary="Standup",
        start_time=START,
        end_time=END,
        description="  Discuss the roadmap  ",
    )
    assert events.last_body is not None
    assert events.last_body["description"] == "Discuss the roadmap"

    await service.create_event(summary="Standup", start_time=START, end_time=END, description="   ")
    assert "description" not in events.last_body


@pytest.mark.asyncio
async def test_create_event_omits_the_zone_name_for_a_plain_offset() -> None:
    service, _, events = _build_service()

    await service.create_event(
        summary="Standup",
        start_time=START.astimezone(timezone.utc),
        end_time=END.astimezone(timezone.utc),
    )

    assert events.last_body is not None
    assert events.last_body["start"] == {"dateTime": "2026-07-31T12:00:00+00:00"}


@pytest.mark.asyncio
async def test_create_event_rejects_a_blank_summary_without_calling_google() -> None:
    service, _, events = _build_service()

    with pytest.raises(ValueError):
        await service.create_event(summary="   ", start_time=START, end_time=END)

    assert events.call_count == 0


@pytest.mark.asyncio
async def test_create_event_rejects_an_oversized_summary() -> None:
    service, _, _ = _build_service()

    with pytest.raises(ValueError):
        await service.create_event(summary="x" * 101, start_time=START, end_time=END)


@pytest.mark.asyncio
async def test_api_errors_become_domain_errors() -> None:
    service, _, _ = _build_service(events=_FakeEvents({}, error=_http_error(403)))

    with pytest.raises(CalendarUnavailableError):
        await service.create_event(summary="Standup", start_time=START, end_time=END)


@pytest.mark.asyncio
async def test_unexpected_transport_errors_become_domain_errors() -> None:
    service, _, _ = _build_service(events=_FakeEvents({}, error=OSError("connection reset")))

    with pytest.raises(CalendarUnavailableError):
        await service.create_event(summary="Standup", start_time=START, end_time=END)


@pytest.mark.asyncio
async def test_a_slow_call_times_out_instead_of_blocking_the_bot() -> None:
    freebusy = _FakeFreeBusy({"calendars": {CALENDAR_ID: {"busy": []}}}, delay=0.3)
    service, _, _ = _build_service(freebusy=freebusy, timeout_seconds=0.05)

    with pytest.raises(CalendarUnavailableError):
        await service.check_availability(START, END)


@pytest.mark.asyncio
async def test_list_events_queries_google_ordered_by_start_time() -> None:
    events = _FakeEvents(
        list_response={
            "items": [
                {
                    "summary": "Standup",
                    "start": {"dateTime": "2026-07-31T10:00:00+03:00"},
                    "end": {"dateTime": "2026-07-31T11:00:00+03:00"},
                }
            ]
        }
    )
    service, _, event_resource = _build_service(events=events)
    day_start = datetime(2026, 7, 31, 0, 0, tzinfo=KYIV)
    day_end = datetime(2026, 7, 31, 23, 59, tzinfo=KYIV)

    listed = await service.list_events(day_start, day_end)

    assert len(listed) == 1
    assert listed[0]["summary"] == "Standup"
    assert event_resource.last_list_kwargs == {
        "calendarId": CALENDAR_ID,
        "timeMin": "2026-07-31T00:00:00+03:00",
        "timeMax": "2026-07-31T23:59:00+03:00",
        "singleEvents": True,
        "orderBy": "startTime",
        "q": None,
        "maxResults": 50,
    }


@pytest.mark.asyncio
async def test_list_events_returns_an_empty_list_when_google_has_no_items() -> None:
    service, _, _ = _build_service(events=_FakeEvents(list_response={}))

    listed = await service.list_events(START, END)

    assert listed == []


@pytest.mark.asyncio
async def test_list_events_rejects_naive_datetimes_before_any_api_call() -> None:
    service, _, events = _build_service()

    with pytest.raises(ValueError):
        await service.list_events(START.replace(tzinfo=None), END)

    assert events.list_call_count == 0


@pytest.mark.asyncio
async def test_find_next_available_slot_skips_the_busy_window() -> None:
    freebusy = _FakeFreeBusy(
        {
            "calendars": {
                CALENDAR_ID: {
                    "busy": [
                        {"start": START.isoformat(), "end": END.isoformat()},
                    ]
                }
            }
        }
    )
    service, _, _ = _build_service(freebusy=freebusy)

    next_slot = await service.find_next_available_slot(START, duration_minutes=60)

    assert next_slot == datetime(2026, 7, 31, 16, 0, tzinfo=KYIV)


@pytest.mark.asyncio
async def test_find_next_available_slot_steps_in_thirty_minutes_for_short_meetings() -> None:
    busy_until = datetime(2026, 7, 31, 15, 30, tzinfo=KYIV)
    freebusy = _FakeFreeBusy(
        {
            "calendars": {
                CALENDAR_ID: {
                    "busy": [
                        {"start": START.isoformat(), "end": busy_until.isoformat()},
                    ]
                }
            }
        }
    )
    service, _, _ = _build_service(freebusy=freebusy)

    next_slot = await service.find_next_available_slot(START, duration_minutes=30)

    assert next_slot == busy_until


@pytest.mark.asyncio
async def test_find_next_available_slot_raises_when_the_horizon_is_full() -> None:
    horizon_end = datetime(2026, 8, 2, 16, 0, tzinfo=KYIV)
    freebusy = _FakeFreeBusy(
        {
            "calendars": {
                CALENDAR_ID: {
                    "busy": [
                        {"start": START.isoformat(), "end": horizon_end.isoformat()},
                    ]
                }
            }
        }
    )
    service, _, _ = _build_service(freebusy=freebusy)

    with pytest.raises(CalendarUnavailableError):
        await service.find_next_available_slot(START, duration_minutes=60)


@pytest.mark.asyncio
async def test_find_next_available_slot_rejects_a_non_positive_duration() -> None:
    service, freebusy, _ = _build_service()

    with pytest.raises(ValueError):
        await service.find_next_available_slot(START, duration_minutes=0)

    assert freebusy.last_body is None


@pytest.mark.asyncio
async def test_find_available_slots_returns_multiple_working_hour_windows() -> None:
    freebusy = _FakeFreeBusy(
        {
            "calendars": {
                CALENDAR_ID: {
                    "busy": [
                        {"start": START.isoformat(), "end": END.isoformat()},
                    ]
                }
            }
        }
    )
    service, _, _ = _build_service(freebusy=freebusy)

    slots = await service.find_available_slots(after=START, duration_minutes=60, limit=3)

    assert len(slots) == 3
    assert slots[0].start == datetime(2026, 7, 31, 16, 0, tzinfo=KYIV)
    assert slots[1].start == datetime(2026, 7, 31, 17, 0, tzinfo=KYIV)
    assert all(slot.start.hour >= 9 for slot in slots)
    assert all(slot.end.hour <= 18 for slot in slots)


@pytest.mark.asyncio
async def test_find_available_slots_aligns_off_grid_now_to_hourly_working_starts() -> None:
    """A 21:08 ask must suggest 09:00, 10:00… not 09:15, 10:15."""
    service, _, _ = _build_service()

    slots = await service.find_available_slots(
        after=datetime(2026, 7, 30, 21, 8, tzinfo=KYIV),
        duration_minutes=60,
        limit=3,
        working_hours_only=True,
    )

    assert [slot.start for slot in slots] == [
        datetime(2026, 7, 31, 9, 0, tzinfo=KYIV),
        datetime(2026, 7, 31, 10, 0, tzinfo=KYIV),
        datetime(2026, 7, 31, 11, 0, tzinfo=KYIV),
    ]


@pytest.mark.asyncio
async def test_find_available_slots_working_hours_only_skips_evening_gaps() -> None:
    evening_busy_end = datetime(2026, 7, 31, 20, 0, tzinfo=KYIV)
    freebusy = _FakeFreeBusy(
        {
            "calendars": {
                CALENDAR_ID: {
                    "busy": [
                        {
                            "start": datetime(2026, 7, 31, 9, 0, tzinfo=KYIV).isoformat(),
                            "end": evening_busy_end.isoformat(),
                        },
                    ]
                }
            }
        }
    )
    service, _, _ = _build_service(freebusy=freebusy)

    slots = await service.find_available_slots(
        after=datetime(2026, 7, 31, 19, 0, tzinfo=KYIV),
        duration_minutes=60,
        limit=2,
        working_hours_only=True,
    )

    assert len(slots) == 2
    assert all(9 <= slot.start.hour < 18 for slot in slots)
    assert all(slot.end.hour <= 18 for slot in slots)
    assert slots[0].start == datetime(2026, 8, 1, 9, 0, tzinfo=KYIV)


@pytest.mark.asyncio
async def test_find_available_slots_prefers_working_hours_over_evening() -> None:
    """A late evening gap should lose to the next morning's working-hour slot."""
    evening_busy_end = datetime(2026, 7, 31, 20, 0, tzinfo=KYIV)
    freebusy = _FakeFreeBusy(
        {
            "calendars": {
                CALENDAR_ID: {
                    "busy": [
                        {
                            "start": datetime(2026, 7, 31, 9, 0, tzinfo=KYIV).isoformat(),
                            "end": evening_busy_end.isoformat(),
                        },
                    ]
                }
            }
        }
    )
    service, _, _ = _build_service(freebusy=freebusy)

    slots = await service.find_available_slots(
        after=datetime(2026, 7, 31, 9, 0, tzinfo=KYIV),
        duration_minutes=60,
        limit=1,
    )

    assert len(slots) == 1
    assert slots[0].start == datetime(2026, 8, 1, 9, 0, tzinfo=KYIV)


@pytest.mark.asyncio
async def test_the_api_client_is_built_once_and_reused() -> None:
    client = _FakeCalendarApiClient(
        _FakeFreeBusy({"calendars": {CALENDAR_ID: {"busy": []}}}),
        _FakeEvents({"id": "evt-1"}),
    )
    builds = 0

    def factory() -> _FakeCalendarApiClient:
        nonlocal builds
        builds += 1
        return client

    service = GoogleCalendarService(
        credentials_path="ignored.json",
        calendar_id=CALENDAR_ID,
        client_factory=factory,
    )

    await service.check_availability(START, END)
    await service.check_availability(START, END)

    assert builds == 1


@pytest.mark.asyncio
async def test_missing_credentials_file_reports_a_configuration_error() -> None:
    service = GoogleCalendarService(
        credentials_path="credentials/definitely-missing.json",
        calendar_id=CALENDAR_ID,
    )

    with pytest.raises(ConfigurationError):
        await service.check_availability(START, END)


def test_empty_calendar_id_fails_fast() -> None:
    with pytest.raises(ConfigurationError):
        GoogleCalendarService(credentials_path="ignored.json", calendar_id="   ")


@pytest.mark.asyncio
async def test_find_events_passes_query_and_filters_by_summary() -> None:
    events = _FakeEvents(
        list_response={
            "items": [
                {
                    "id": "1",
                    "summary": "Danylo's Birthday",
                    "start": {"dateTime": START.isoformat()},
                    "end": {"dateTime": END.isoformat()},
                },
                {
                    "id": "2",
                    "summary": "Team sync",
                    "description": "Danylo's Birthday planning",
                    "start": {"dateTime": START.isoformat()},
                    "end": {"dateTime": END.isoformat()},
                },
            ]
        }
    )
    service, _, _ = _build_service(events=events)

    found = await service.find_events(START, END, query="Danylo's Birthday")

    assert events.last_list_kwargs is not None
    assert events.last_list_kwargs["q"] == "Danylo's Birthday"
    assert [item["id"] for item in found] == ["1"]


@pytest.mark.asyncio
async def test_delete_event_calls_google_delete() -> None:
    events = _FakeEvents()
    service, _, _ = _build_service(events=events)

    await service.delete_event("evt-danylo")

    assert events.delete_call_count == 1
    assert events.last_delete_event_id == "evt-danylo"
