import asyncio
import logging
from collections.abc import Callable, Sequence
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Protocol, cast, runtime_checkable
from zoneinfo import ZoneInfo

from google.auth.exceptions import GoogleAuthError
from google.oauth2 import service_account
from googleapiclient.discovery import build  # type: ignore[import-untyped]
from googleapiclient.errors import HttpError  # type: ignore[import-untyped]

from nova_agent.config.constants import (
    CALENDAR_AVAILABLE_SLOTS_DEFAULT_LIMIT,
    CALENDAR_AVAILABLE_SLOTS_SEARCH_DAYS,
    CALENDAR_NEXT_SLOT_SEARCH_DAYS,
    CALENDAR_SLOT_STEP_LONG_MINUTES,
    CALENDAR_SLOT_STEP_SHORT_MINUTES,
    CALENDAR_WORKING_HOURS_END,
    CALENDAR_WORKING_HOURS_START,
    DEFAULT_TIMEOUT_SECONDS,
    EVENT_SUMMARY_MAX_LENGTH,
)
from nova_agent.core.exceptions import CalendarUnavailableError, ConfigurationError
from nova_agent.models.calendar import TimeWindow

logger = logging.getLogger(__name__)

CALENDAR_SCOPES = ("https://www.googleapis.com/auth/calendar",)


@runtime_checkable
class CalendarService(Protocol):
    """The calendar capability handlers depend on, independent of any vendor."""

    async def check_availability(self, start_time: datetime, end_time: datetime) -> bool:
        """Report whether the window is free of existing commitments."""
        ...

    async def create_event(
        self,
        summary: str,
        start_time: datetime,
        end_time: datetime,
        description: str | None = None,
    ) -> dict[str, Any]:
        """Create the event and return the created resource."""
        ...

    async def list_events(
        self,
        start_time: datetime,
        end_time: datetime,
    ) -> list[dict[str, Any]]:
        """Return events in ``[start_time, end_time)`` ordered by start time."""
        ...

    async def find_events(
        self,
        start_time: datetime,
        end_time: datetime,
        query: str | None = None,
    ) -> list[dict[str, Any]]:
        """Return events in the window, optionally filtered by a free-text ``query``."""
        ...

    async def delete_event(self, event_id: str) -> None:
        """Delete an existing event by Google Calendar event id."""
        ...

    async def update_event(
        self,
        event_id: str,
        summary: str,
        start_time: datetime,
        end_time: datetime,
        description: str | None = None,
    ) -> dict[str, Any]:
        """Update an existing event and return the Google Calendar resource."""
        ...

    async def is_window_free_excluding(
        self,
        event_id: str,
        start_time: datetime,
        end_time: datetime,
    ) -> bool:
        """Return True when no other event overlaps ``[start_time, end_time)``."""
        ...

    async def find_next_available_slot(
        self,
        start_time: datetime,
        duration_minutes: int,
    ) -> datetime:
        """Return the start of the nearest free window after ``start_time``."""
        ...

    async def find_available_slots(
        self,
        after: datetime,
        duration_minutes: int,
        limit: int = CALENDAR_AVAILABLE_SLOTS_DEFAULT_LIMIT,
        *,
        working_hours_only: bool = False,
    ) -> list[TimeWindow]:
        """Return up to ``limit`` free windows of ``duration_minutes`` after ``after``."""
        ...


class CalendarApiRequest(Protocol):
    """A prepared, not-yet-sent Google API call."""

    def execute(self) -> dict[str, Any]:
        ...


class FreeBusyResource(Protocol):
    def query(self, *, body: dict[str, Any]) -> CalendarApiRequest:
        ...


class EventsResource(Protocol):
    def insert(self, *, calendarId: str, body: dict[str, Any]) -> CalendarApiRequest:  # noqa: N803
        ...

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
    ) -> CalendarApiRequest:
        ...

    def delete(self, *, calendarId: str, eventId: str) -> CalendarApiRequest:  # noqa: N803
        ...


class CalendarApiClient(Protocol):
    """The slice of the Google Calendar v3 resource this service actually uses.

    ``googleapiclient`` builds its resource methods at runtime, so a hand-written
    protocol is what gives us type checking here and cheap fakes in tests.
    """

    def freebusy(self) -> FreeBusyResource:
        ...

    def events(self) -> EventsResource:
        ...


class GoogleCalendarService(CalendarService):
    """Reads and writes a single Google Calendar through a service account.

    The Google client is synchronous and does blocking network I/O, so every call
    is pushed to a worker thread and bounded by ``timeout_seconds`` to keep the
    bot's event loop responsive.

    Note for operators: a service account has no calendar of its own. Share the
    target calendar with the service account's e-mail (or configure domain-wide
    delegation) and set ``GOOGLE_CALENDAR_ID`` accordingly.
    """

    def __init__(
        self,
        credentials_path: str | Path,
        calendar_id: str,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        client_factory: Callable[[], CalendarApiClient] | None = None,
    ) -> None:
        if not calendar_id.strip():
            raise ConfigurationError("GOOGLE_CALENDAR_ID must not be empty")

        self._credentials_path = Path(credentials_path)
        self._calendar_id = calendar_id.strip()
        self._timeout_seconds = timeout_seconds
        self._client_factory = client_factory or self._build_client
        self._client: CalendarApiClient | None = None
        self._client_lock = asyncio.Lock()

    @property
    def calendar_id(self) -> str:
        return self._calendar_id

    @property
    def credentials_path(self) -> Path:
        return self._credentials_path

    async def check_availability(self, start_time: datetime, end_time: datetime) -> bool:
        """Return ``True`` when the calendar has no busy block inside the window."""
        _validate_window(start_time, end_time)
        when_label = (
            f"{start_time.strftime('%a %d %b %Y %H:%M')}–"
            f"{end_time.strftime('%H:%M')} ({start_time.tzinfo})"
        )
        logger.info("🔍 [Google API] Checking availability for %s...", when_label)
        logger.debug(
            "google_calendar_availability_check_started start=%s end=%s",
            start_time.isoformat(timespec="seconds"),
            end_time.isoformat(timespec="seconds"),
        )

        body = {
            "timeMin": start_time.isoformat(),
            "timeMax": end_time.isoformat(),
            "items": [{"id": self._calendar_id}],
        }
        client = await self._get_client()
        response = await self._execute(lambda: client.freebusy().query(body=body).execute())

        busy_periods = self._extract_busy_periods(response)
        is_free = not busy_periods
        logger.debug("google_calendar_availability_check_finished is_free=%s", is_free)
        return is_free

    async def create_event(
        self,
        summary: str,
        start_time: datetime,
        end_time: datetime,
        description: str | None = None,
    ) -> dict[str, Any]:
        """Create the event and return the Google Calendar event resource."""
        normalized_summary = summary.strip()
        if not normalized_summary:
            raise ValueError("summary must not be empty")
        if len(normalized_summary) > EVENT_SUMMARY_MAX_LENGTH:
            raise ValueError(f"summary must be at most {EVENT_SUMMARY_MAX_LENGTH} characters")
        _validate_window(start_time, end_time)

        body: dict[str, Any] = {
            "summary": normalized_summary,
            "start": _build_event_time(start_time),
            "end": _build_event_time(end_time),
        }
        if description and description.strip():
            body["description"] = description.strip()

        logger.info(
            "📝 [Google API] Creating calendar event: %s (%s → %s).",
            normalized_summary,
            start_time.strftime("%a %d %b %Y %H:%M"),
            end_time.strftime("%H:%M"),
        )
        logger.debug(
            "google_calendar_event_create_started start=%s end=%s payload=%s",
            start_time.isoformat(timespec="seconds"),
            end_time.isoformat(timespec="seconds"),
            body,
        )
        client = await self._get_client()
        event = await self._execute(
            lambda: client.events().insert(calendarId=self._calendar_id, body=body).execute()
        )
        logger.info(
            "✅ [Success] Calendar event created. Event ID: %s.",
            event.get("id"),
        )
        logger.debug(
            "google_calendar_event_create_finished event_id=%s html_link=%s",
            event.get("id"),
            event.get("htmlLink"),
        )
        return event

    async def list_events(
        self,
        start_time: datetime,
        end_time: datetime,
    ) -> list[dict[str, Any]]:
        """Fetch events ordered by start time within ``[start_time, end_time)``."""
        return await self.find_events(start_time=start_time, end_time=end_time)

    async def find_events(
        self,
        start_time: datetime,
        end_time: datetime,
        query: str | None = None,
    ) -> list[dict[str, Any]]:
        """Fetch events in the window, optionally narrowed by Google's free-text ``q``."""
        _validate_window(start_time, end_time)
        normalized_query = query.strip() if query is not None else ""
        logger.debug(
            "google_calendar_events_find_started start=%s end=%s has_query=%s",
            start_time.isoformat(timespec="seconds"),
            end_time.isoformat(timespec="seconds"),
            bool(normalized_query),
        )

        client = await self._get_client()
        list_kwargs: dict[str, Any] = {
            "calendarId": self._calendar_id,
            "timeMin": start_time.isoformat(),
            "timeMax": end_time.isoformat(),
            "singleEvents": True,
            "orderBy": "startTime",
            "maxResults": 50,
        }
        if normalized_query:
            list_kwargs["q"] = normalized_query

        response = await self._execute(lambda: client.events().list(**list_kwargs).execute())

        items = response.get("items")
        events = [item for item in items if isinstance(item, dict)] if isinstance(items, list) else []
        if normalized_query:
            events = _filter_events_by_summary(events, normalized_query)
        logger.debug("google_calendar_events_find_finished count=%s", len(events))
        return events

    async def delete_event(self, event_id: str) -> None:
        """Delete the event identified by ``event_id`` from the configured calendar."""
        normalized_id = event_id.strip()
        if not normalized_id:
            raise ValueError("event_id must not be empty")

        logger.info("📝 [Google API] Deleting calendar event ID: %s.", normalized_id)
        logger.debug("google_calendar_event_delete_started event_id=%s", normalized_id)
        client = await self._get_client()

        def _call() -> dict[str, Any]:
            result = client.events().delete(
                calendarId=self._calendar_id,
                eventId=normalized_id,
            ).execute()
            # Google often returns an empty body for successful deletes.
            return result if isinstance(result, dict) else {}

        await self._execute(_call)
        logger.info("✅ [Success] Calendar event deleted. Event ID: %s.", normalized_id)
        logger.debug("google_calendar_event_delete_finished event_id=%s", normalized_id)

    async def update_event(
        self,
        event_id: str,
        summary: str,
        start_time: datetime,
        end_time: datetime,
        description: str | None = None,
    ) -> dict[str, Any]:
        """Update an existing event and return the Google Calendar event resource."""
        normalized_id = event_id.strip()
        normalized_summary = summary.strip()
        if not normalized_id:
            raise ValueError("event_id must not be empty")
        if not normalized_summary:
            raise ValueError("summary must not be empty")
        if len(normalized_summary) > EVENT_SUMMARY_MAX_LENGTH:
            raise ValueError(f"summary must be at most {EVENT_SUMMARY_MAX_LENGTH} characters")
        _validate_window(start_time, end_time)

        body: dict[str, Any] = {
            "summary": normalized_summary,
            "start": _build_event_time(start_time),
            "end": _build_event_time(end_time),
        }
        if description and description.strip():
            body["description"] = description.strip()

        logger.info(
            "📝 [Google API] Updating calendar event ID: %s → %s (%s → %s).",
            normalized_id,
            normalized_summary,
            start_time.strftime("%a %d %b %Y %H:%M"),
            end_time.strftime("%H:%M"),
        )
        logger.debug(
            "google_calendar_event_update_started event_id=%s start=%s end=%s payload=%s",
            normalized_id,
            start_time.isoformat(timespec="seconds"),
            end_time.isoformat(timespec="seconds"),
            body,
        )
        client = await self._get_client()

        def _call() -> dict[str, Any]:
            return client.events().update(
                calendarId=self._calendar_id,
                eventId=normalized_id,
                body=body,
            ).execute()

        event = await self._execute(_call)
        logger.info(
            "✅ [Success] Calendar event updated. Event ID: %s.",
            normalized_id,
        )
        logger.debug("google_calendar_event_update_finished event_id=%s", normalized_id)
        return event

    async def is_window_free_excluding(
        self,
        event_id: str,
        start_time: datetime,
        end_time: datetime,
    ) -> bool:
        """Return True when no other calendar event overlaps the proposed window."""
        _validate_window(start_time, end_time)
        events = await self.find_events(start_time=start_time, end_time=end_time)
        for item in events:
            if str(item.get("id") or "").strip() == event_id.strip():
                continue
            busy_start, busy_end = _event_bounds(item)
            if busy_start is None or busy_end is None:
                continue
            if start_time < busy_end and end_time > busy_start:
                return False
        return True

    async def find_next_available_slot(
        self,
        start_time: datetime,
        duration_minutes: int,
    ) -> datetime:
        """Return the start of the nearest free window after ``start_time``."""
        slots = await self.find_available_slots(
            after=start_time,
            duration_minutes=duration_minutes,
            limit=1,
            search_days=CALENDAR_NEXT_SLOT_SEARCH_DAYS,
            skip_immediate=True,
        )
        if not slots:
            raise CalendarUnavailableError(
                f"No free {duration_minutes}-minute slot within {CALENDAR_NEXT_SLOT_SEARCH_DAYS} day(s)"
            )
        return slots[0].start

    async def find_available_slots(
        self,
        after: datetime,
        duration_minutes: int,
        limit: int = CALENDAR_AVAILABLE_SLOTS_DEFAULT_LIMIT,
        *,
        search_days: int = CALENDAR_AVAILABLE_SLOTS_SEARCH_DAYS,
        skip_immediate: bool = True,
        working_hours_only: bool = False,
    ) -> list[TimeWindow]:
        """Find free windows of ``duration_minutes`` in the days after ``after``.

        Prefers slots that fall inside local working hours (09:00-18:00). When
        ``working_hours_only`` is false, fills any remaining quota with later
        free windows outside those hours. One free/busy query covers the horizon.
        """
        if duration_minutes <= 0:
            raise ValueError("duration_minutes must be positive")
        if limit <= 0:
            raise ValueError("limit must be positive")
        if search_days <= 0:
            raise ValueError("search_days must be positive")
        if after.utcoffset() is None:
            raise ValueError("after must be timezone-aware")

        step_minutes = (
            CALENDAR_SLOT_STEP_LONG_MINUTES
            if duration_minutes >= CALENDAR_SLOT_STEP_LONG_MINUTES
            else CALENDAR_SLOT_STEP_SHORT_MINUTES
        )
        duration = timedelta(minutes=duration_minutes)
        step = timedelta(minutes=step_minutes)
        search_end = after + timedelta(days=search_days)
        query_end = search_end + duration

        logger.debug(
            "google_calendar_available_slots_search_started after=%s duration_minutes=%s "
            "limit=%s step_minutes=%s working_hours_only=%s",
            after.isoformat(timespec="seconds"),
            duration_minutes,
            limit,
            step_minutes,
            working_hours_only,
        )

        body = {
            "timeMin": after.isoformat(),
            "timeMax": query_end.isoformat(),
            "items": [{"id": self._calendar_id}],
        }
        client = await self._get_client()
        response = await self._execute(lambda: client.freebusy().query(body=body).execute())
        busy_periods = _parse_busy_intervals(self._extract_busy_periods(response))

        # Snap onto :00/:30 walls so "now" at 21:08 yields 09:00, 10:00… not 09:15.
        candidate = _align_to_step_grid(after, step_minutes, skip_immediate=skip_immediate)
        working: list[TimeWindow] = []
        other: list[TimeWindow] = []
        while candidate + duration <= query_end:
            if candidate > search_end:
                break
            if working_hours_only:
                candidate = _advance_to_working_day_start(candidate, duration)
                if candidate > search_end or candidate + duration > query_end:
                    break
            candidate_end = candidate + duration
            if not _overlaps_any_busy(candidate, candidate_end, busy_periods):
                window = TimeWindow(start=candidate, end=candidate_end)
                if _is_within_working_hours(candidate, candidate_end):
                    working.append(window)
                elif not working_hours_only:
                    other.append(window)
                # Keep scanning past evening gaps until working-hour quota is filled.
                if len(working) >= limit:
                    break
            candidate += step

        slots = working[:limit] if working_hours_only else (working + other)[:limit]
        logger.debug("google_calendar_available_slots_search_finished count=%s", len(slots))
        return slots

    async def _get_client(self) -> CalendarApiClient:
        """Build the API client once, on first use.

        Deferring it keeps startup free of credential I/O; the lock stops two
        concurrent updates from each paying for a build.
        """
        if self._client is not None:
            return self._client

        async with self._client_lock:
            if self._client is None:
                self._client = await asyncio.to_thread(self._client_factory)
            return self._client

    def _build_client(self) -> CalendarApiClient:
        if not self._credentials_path.is_file():
            raise ConfigurationError(
                f"Google credentials file not found: {self._credentials_path}. "
                "Set GOOGLE_CREDENTIALS_PATH to a service account JSON key."
            )

        try:
            credentials = service_account.Credentials.from_service_account_file(
                str(self._credentials_path),
                scopes=list(CALENDAR_SCOPES),
            )
        except (GoogleAuthError, ValueError, KeyError) as exc:
            raise ConfigurationError(
                f"Invalid Google service account file: {self._credentials_path}"
            ) from exc

        logger.debug("google_calendar_client_built calendar_id=%s", self._calendar_id)
        # cache_discovery=False avoids googleapiclient's on-disk discovery cache,
        # which is unwritable in read-only containers.
        return cast(
            CalendarApiClient,
            build("calendar", "v3", credentials=credentials, cache_discovery=False),
        )

    async def _execute(self, call: Callable[[], dict[str, Any]]) -> dict[str, Any]:
        """Run one blocking Google call off the event loop, with every failure typed."""
        try:
            return await asyncio.wait_for(
                asyncio.to_thread(call),
                timeout=self._timeout_seconds,
            )
        except asyncio.TimeoutError as exc:
            # The worker thread may still finish; we stop waiting so the chat stays live.
            raise CalendarUnavailableError(
                f"Google Calendar did not answer within {self._timeout_seconds}s"
            ) from exc
        except HttpError as exc:
            status = getattr(exc, "status_code", None) or getattr(exc.resp, "status", None)
            raise CalendarUnavailableError(f"Google Calendar API error (status={status})") from exc
        except GoogleAuthError as exc:
            raise CalendarUnavailableError("Google Calendar authentication failed") from exc
        except Exception as exc:
            # httplib2 raises its own transport errors, so anything else that comes
            # out of the client is still an integration failure, not a bug in a caller.
            logger.exception("google_calendar_call_failed error=%s", str(exc))
            raise CalendarUnavailableError("Google Calendar call failed") from exc

    def _extract_busy_periods(self, response: dict[str, Any]) -> list[dict[str, Any]]:
        """Pull our calendar's busy blocks out of a free/busy response.

        Google echoes the requested id, except that aliases such as ``primary``
        may come back resolved to the calendar's address, hence the fallback to a
        lone entry.
        """
        calendars = response.get("calendars")
        if not isinstance(calendars, dict) or not calendars:
            raise CalendarUnavailableError("Free/busy response contained no calendars")

        entry = calendars.get(self._calendar_id)
        if entry is None and len(calendars) == 1:
            entry = next(iter(calendars.values()))
        if not isinstance(entry, dict):
            raise CalendarUnavailableError(
                f"Free/busy response has no data for calendar '{self._calendar_id}'"
            )

        errors = entry.get("errors")
        if errors:
            raise CalendarUnavailableError(f"Free/busy query failed: {errors}")

        busy = entry.get("busy")
        return list(busy) if isinstance(busy, list) else []


def _event_bounds(event: dict[str, Any]) -> tuple[datetime | None, datetime | None]:
    start_payload = event.get("start")
    end_payload = event.get("end")
    if not isinstance(start_payload, dict) or not isinstance(end_payload, dict):
        return None, None

    start = _parse_event_boundary(start_payload)
    end = _parse_event_boundary(end_payload)
    if end <= start:
        end = start + timedelta(minutes=1)
    return start, end


def _parse_event_boundary(payload: dict[str, Any]) -> datetime:
    date_time = payload.get("dateTime")
    if isinstance(date_time, str) and date_time.strip():
        text = date_time.strip()
        if text.endswith(("Z", "z")):
            text = f"{text[:-1]}+00:00"
        return datetime.fromisoformat(text)

    date_only = payload.get("date")
    if isinstance(date_only, str) and date_only.strip():
        return datetime.fromisoformat(f"{date_only.strip()}T00:00:00+00:00")

    raise ValueError("event boundary missing dateTime/date")


def _validate_window(start_time: datetime, end_time: datetime) -> None:
    if start_time.utcoffset() is None or end_time.utcoffset() is None:
        raise ValueError("start_time and end_time must be timezone-aware")
    if end_time <= start_time:
        raise ValueError("end_time must be after start_time")


def _filter_events_by_summary(events: Sequence[dict[str, Any]], query: str) -> list[dict[str, Any]]:
    """Prefer title matches; Google's ``q`` also hits description/location."""
    needle = query.casefold()
    matched = [
        event
        for event in events
        if needle in str(event.get("summary") or "").casefold()
    ]
    return matched if matched else list(events)


def _parse_busy_intervals(
    busy_periods: Sequence[dict[str, Any]],
) -> list[tuple[datetime, datetime]]:
    """Turn Google's free/busy blocks into comparable aware datetime pairs."""
    intervals: list[tuple[datetime, datetime]] = []
    for period in busy_periods:
        raw_start = period.get("start")
        raw_end = period.get("end")
        if not isinstance(raw_start, str) or not isinstance(raw_end, str):
            continue
        start = datetime.fromisoformat(raw_start)
        end = datetime.fromisoformat(raw_end)
        if start.utcoffset() is None or end.utcoffset() is None:
            continue
        if end > start:
            intervals.append((start, end))
    return intervals


def _overlaps_any_busy(
    start: datetime,
    end: datetime,
    busy_periods: Sequence[tuple[datetime, datetime]],
) -> bool:
    for busy_start, busy_end in busy_periods:
        if start < busy_end and end > busy_start:
            return True
    return False


def _is_within_working_hours(start: datetime, end: datetime) -> bool:
    """Prefer same-day slots that sit inside the local 09:00-18:00 window."""
    if start.date() != end.date():
        return False
    day_start = start.replace(
        hour=CALENDAR_WORKING_HOURS_START, minute=0, second=0, microsecond=0
    )
    day_end = start.replace(
        hour=CALENDAR_WORKING_HOURS_END, minute=0, second=0, microsecond=0
    )
    return start >= day_start and end <= day_end


def _align_to_step_grid(
    after: datetime,
    step_minutes: int,
    *,
    skip_immediate: bool,
) -> datetime:
    """Snap ``after`` forward onto a clean clock grid (e.g. :00 or :30).

    Searching from an arbitrary "now" like 21:08 otherwise yields 09:15, 10:15…
    instead of consecutive working-hour starts.
    """
    floored = after.replace(second=0, microsecond=0)
    minutes_of_day = floored.hour * 60 + floored.minute
    remainder = minutes_of_day % step_minutes
    if remainder == 0:
        return floored + timedelta(minutes=step_minutes) if skip_immediate else floored
    return floored + timedelta(minutes=step_minutes - remainder)


def _advance_to_working_day_start(candidate: datetime, duration: timedelta) -> datetime:
    """Jump overnight/early-morning candidates to the next 09:00 working open."""
    day_open = candidate.replace(
        hour=CALENDAR_WORKING_HOURS_START, minute=0, second=0, microsecond=0
    )
    day_close = candidate.replace(
        hour=CALENDAR_WORKING_HOURS_END, minute=0, second=0, microsecond=0
    )
    if candidate < day_open:
        return day_open
    if candidate + duration > day_close:
        next_morning = (candidate + timedelta(days=1)).replace(
            hour=CALENDAR_WORKING_HOURS_START,
            minute=0,
            second=0,
            microsecond=0,
        )
        return next_morning
    return candidate


def _build_event_time(value: datetime) -> dict[str, str]:
    """Render an event endpoint as RFC3339, naming the zone when we know it.

    The offset alone is unambiguous, but sending the IANA name too lets Google
    keep the event correct across DST changes and recurrence.
    """
    event_time = {"dateTime": value.isoformat()}
    if isinstance(value.tzinfo, ZoneInfo):
        event_time["timeZone"] = value.tzinfo.key
    return event_time
