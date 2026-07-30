import asyncio
import logging
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol, cast, runtime_checkable
from zoneinfo import ZoneInfo

from google.auth.exceptions import GoogleAuthError
from google.oauth2 import service_account
from googleapiclient.discovery import build  # type: ignore[import-untyped]
from googleapiclient.errors import HttpError  # type: ignore[import-untyped]

from nova_agent.config.constants import DEFAULT_TIMEOUT_SECONDS, EVENT_SUMMARY_MAX_LENGTH
from nova_agent.core.exceptions import CalendarUnavailableError, ConfigurationError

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
        logger.info(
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
        logger.info("google_calendar_availability_check_finished is_free=%s", is_free)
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
            "google_calendar_event_create_started start=%s end=%s",
            start_time.isoformat(timespec="seconds"),
            end_time.isoformat(timespec="seconds"),
        )
        client = await self._get_client()
        event = await self._execute(
            lambda: client.events().insert(calendarId=self._calendar_id, body=body).execute()
        )
        logger.info(
            "google_calendar_event_create_finished event_id=%s html_link=%s",
            event.get("id"),
            event.get("htmlLink"),
        )
        return event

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

        logger.info("google_calendar_client_built calendar_id=%s", self._calendar_id)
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


def _validate_window(start_time: datetime, end_time: datetime) -> None:
    if start_time.utcoffset() is None or end_time.utcoffset() is None:
        raise ValueError("start_time and end_time must be timezone-aware")
    if end_time <= start_time:
        raise ValueError("end_time must be after start_time")


def _build_event_time(value: datetime) -> dict[str, str]:
    """Render an event endpoint as RFC3339, naming the zone when we know it.

    The offset alone is unambiguous, but sending the IANA name too lets Google
    keep the event correct across DST changes and recurrence.
    """
    event_time = {"dateTime": value.isoformat()}
    if isinstance(value.tzinfo, ZoneInfo):
        event_time["timeZone"] = value.tzinfo.key
    return event_time
