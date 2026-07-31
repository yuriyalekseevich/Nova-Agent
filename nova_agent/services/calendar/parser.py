import json
import logging
from datetime import datetime, timedelta
from typing import Protocol
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, ValidationError

from nova_agent.ai.prompts import build_calendar_extraction_prompt
from nova_agent.ai.providers.base import StructuredAIProvider
from nova_agent.config.constants import (
    CALENDAR_REQUEST_UNCLEAR_MESSAGE,
    DEFAULT_EVENT_DURATION_MINUTES,
    EVENT_DESCRIPTION_MAX_LENGTH,
    EVENT_SUMMARY_MAX_LENGTH,
)
from nova_agent.core.exceptions import EventParsingError
from nova_agent.models.calendar import (
    CalendarAction,
    EventDraft,
    ParsedCalendarRequest,
    TimeWindow,
)
from nova_agent.models.context import RequestContext
from nova_agent.models.message import IncomingMessage

logger = logging.getLogger(__name__)

_JSON_FENCE = "```"


class CalendarRequestParser(Protocol):
    """Turns one user message into a typed calendar request."""

    async def parse(
        self,
        message: IncomingMessage,
        context: RequestContext,
    ) -> ParsedCalendarRequest:
        """Interpret ``message``, resolving relative dates against ``context``.

        Raises:
            NovaAgentError: the request could not be interpreted at all. A request
                the model understood but cannot act on comes back as
                ``CalendarAction.UNSUPPORTED`` instead.
        """
        ...


class _RawExtraction(BaseModel):
    """The model's answer before it is trusted: every field is optional."""

    model_config = ConfigDict(extra="ignore")

    action: str = CalendarAction.UNSUPPORTED.value
    summary: str | None = None
    start: str | None = None
    end: str | None = None
    description: str | None = None
    delete_all: bool | None = None
    clarification: str | None = None


class AICalendarRequestParser:
    """Extracts calendar requests with a JSON-capable AI provider.

    Only the prompt-safe view of the context is sent (``to_prompt_variables``), so
    the provider learns what time it is for the user but never who they are.
    The prompt requires 24-hour ISO datetimes with an explicit UTC offset; a
    naive string is still anchored to the session timezone here as a fallback.
    """

    def __init__(
        self,
        provider: StructuredAIProvider,
        default_duration_minutes: int = DEFAULT_EVENT_DURATION_MINUTES,
    ) -> None:
        if default_duration_minutes <= 0:
            raise ValueError("default_duration_minutes must be positive")

        self._provider = provider
        self._default_duration = timedelta(minutes=default_duration_minutes)

    async def parse(
        self,
        message: IncomingMessage,
        context: RequestContext,
    ) -> ParsedCalendarRequest:
        logger.info("calendar_parser_started provider=%s", self._provider.name)
        raw_reply = await self._provider.complete_json(
            system_prompt=build_calendar_extraction_prompt(context.to_prompt_variables()),
            user_prompt=message.text,
        )

        extraction = self._load(raw_reply)
        request = self._to_request(extraction, context)
        logger.info("calendar_parser_finished action=%s", request.action.value)
        return request

    def _load(self, raw_reply: str) -> _RawExtraction:
        try:
            payload = json.loads(_strip_code_fence(raw_reply))
        except ValueError as exc:
            raise EventParsingError("Calendar extraction did not return valid JSON") from exc

        if not isinstance(payload, dict):
            raise EventParsingError("Calendar extraction did not return a JSON object")

        try:
            return _RawExtraction.model_validate(payload)
        except ValidationError as exc:
            raise EventParsingError("Calendar extraction has unusable field types") from exc

    def _to_request(
        self,
        extraction: _RawExtraction,
        context: RequestContext,
    ) -> ParsedCalendarRequest:
        action = _parse_action(extraction.action)
        tzinfo = _resolve_timezone(context.timezone)

        if action is CalendarAction.CREATE_EVENT:
            return self._build_create_request(extraction, tzinfo)
        if action is CalendarAction.CHECK_AVAILABILITY:
            return self._build_availability_request(extraction, tzinfo)
        if action is CalendarAction.LIST_EVENTS:
            return self._build_list_request(extraction, tzinfo)
        if action is CalendarAction.FIND_SLOTS:
            return self._build_find_slots_request(extraction, tzinfo, context)
        if action is CalendarAction.DELETE_EVENT:
            return self._build_delete_request(extraction, tzinfo, context)
        return _unsupported(extraction.clarification)

    def _build_create_request(
        self,
        extraction: _RawExtraction,
        tzinfo: ZoneInfo,
    ) -> ParsedCalendarRequest:
        summary = (extraction.summary or "").strip()
        if not summary or not extraction.start:
            logger.info("calendar_parser_incomplete_event_request")
            return _unsupported(extraction.clarification)

        window = self._build_window(extraction, tzinfo)
        description = (extraction.description or "").strip()
        draft = EventDraft(
            summary=_truncate(summary, EVENT_SUMMARY_MAX_LENGTH),
            window=window,
            description=_truncate(description, EVENT_DESCRIPTION_MAX_LENGTH) if description else None,
        )
        return ParsedCalendarRequest(action=CalendarAction.CREATE_EVENT, draft=draft)

    def _build_availability_request(
        self,
        extraction: _RawExtraction,
        tzinfo: ZoneInfo,
    ) -> ParsedCalendarRequest:
        if not extraction.start:
            logger.info("calendar_parser_incomplete_availability_request")
            return _unsupported(extraction.clarification)

        return ParsedCalendarRequest(
            action=CalendarAction.CHECK_AVAILABILITY,
            window=self._build_window(extraction, tzinfo),
        )

    def _build_list_request(
        self,
        extraction: _RawExtraction,
        tzinfo: ZoneInfo,
    ) -> ParsedCalendarRequest:
        if not extraction.start:
            logger.info("calendar_parser_incomplete_list_request")
            return _unsupported(extraction.clarification)

        start = _parse_datetime(extraction.start, tzinfo)
        end = _parse_datetime(extraction.end, tzinfo) if extraction.end else None
        if end is None or end <= start:
            # Agenda queries are day-scoped; fill a missing/invalid end with local 23:59.
            end = start.replace(hour=23, minute=59, second=0, microsecond=0)
            if end <= start:
                end = start + self._default_duration

        try:
            window = TimeWindow(start=start, end=end)
        except ValidationError as exc:
            raise EventParsingError("Extracted time window is invalid") from exc

        return ParsedCalendarRequest(action=CalendarAction.LIST_EVENTS, window=window)

    def _build_find_slots_request(
        self,
        extraction: _RawExtraction,
        tzinfo: ZoneInfo,
        context: RequestContext,
    ) -> ParsedCalendarRequest:
        # Open-ended slot search starts "now" when the model omits a start.
        if extraction.start:
            start = _parse_datetime(extraction.start, tzinfo)
        else:
            start = context.current_datetime.astimezone(tzinfo)

        end = _parse_datetime(extraction.end, tzinfo) if extraction.end else None
        if end is None or end <= start:
            end = start + self._default_duration

        try:
            window = TimeWindow(start=start, end=end)
        except ValidationError as exc:
            raise EventParsingError("Extracted time window is invalid") from exc

        return ParsedCalendarRequest(action=CalendarAction.FIND_SLOTS, window=window)

    def _build_delete_request(
        self,
        extraction: _RawExtraction,
        tzinfo: ZoneInfo,
        context: RequestContext,
    ) -> ParsedCalendarRequest:
        summary = (extraction.summary or "").strip()
        delete_all = bool(extraction.delete_all) or _looks_like_bulk_delete(summary)
        if delete_all and _is_pronoun_or_bulk_label(summary):
            summary = ""

        if not summary and not delete_all:
            # Pronoun follow-ups ("remove it") are handled via agenda memory.
            if _is_pronoun_or_bulk_label((extraction.summary or "").strip()):
                return ParsedCalendarRequest(
                    action=CalendarAction.DELETE_EVENT,
                    query="it",
                    window=_optional_anchored_window(extraction, tzinfo, context, self._default_duration),
                    delete_all=False,
                )
            logger.info("calendar_parser_incomplete_delete_request")
            return _unsupported(extraction.clarification)

        window = _optional_anchored_window(extraction, tzinfo, context, self._default_duration)
        return ParsedCalendarRequest(
            action=CalendarAction.DELETE_EVENT,
            query=_truncate(summary, EVENT_SUMMARY_MAX_LENGTH) if summary else None,
            window=window,
            delete_all=delete_all,
        )

    def _build_window(self, extraction: _RawExtraction, tzinfo: ZoneInfo) -> TimeWindow:
        start = _parse_datetime(extraction.start, tzinfo)
        end = _parse_datetime(extraction.end, tzinfo) if extraction.end else None

        if end is None or end <= start:
            if end is not None:
                logger.warning("calendar_parser_end_before_start_using_default_duration")
            end = start + self._default_duration

        try:
            return TimeWindow(start=start, end=end)
        except ValidationError as exc:
            raise EventParsingError("Extracted time window is invalid") from exc


def _parse_action(value: str) -> CalendarAction:
    try:
        return CalendarAction(value.strip().lower())
    except ValueError:
        logger.warning("calendar_parser_unknown_action action=%s", value[:32])
        return CalendarAction.UNSUPPORTED


def _parse_datetime(value: str | None, tzinfo: ZoneInfo) -> datetime:
    if not value:
        raise EventParsingError("Calendar extraction is missing a start time")

    text = value.strip()
    if text.endswith(("Z", "z")):
        text = f"{text[:-1]}+00:00"

    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise EventParsingError(f"Unparsable datetime from model: '{value[:32]}'") from exc

    # A model that ignored the instruction and sent an offset is taken at its word;
    # anything else is wall-clock time in the user's zone.
    return parsed if parsed.utcoffset() is not None else parsed.replace(tzinfo=tzinfo)


def _resolve_timezone(timezone_name: str) -> ZoneInfo:
    try:
        return ZoneInfo(timezone_name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise EventParsingError(f"Unknown session timezone '{timezone_name}'") from exc


def _unsupported(clarification: str | None) -> ParsedCalendarRequest:
    question = (clarification or "").strip() or CALENDAR_REQUEST_UNCLEAR_MESSAGE
    return ParsedCalendarRequest(
        action=CalendarAction.UNSUPPORTED,
        clarification=_truncate(question, EVENT_DESCRIPTION_MAX_LENGTH),
    )


def _optional_anchored_window(
    extraction: _RawExtraction,
    tzinfo: ZoneInfo,
    context: RequestContext,
    default_duration: timedelta,
) -> TimeWindow | None:
    if not extraction.start:
        return None

    start = _reanchor_datetime(_parse_datetime(extraction.start, tzinfo), context)
    end = (
        _reanchor_datetime(_parse_datetime(extraction.end, tzinfo), context)
        if extraction.end
        else None
    )
    if end is None or end <= start:
        end = start.replace(hour=23, minute=59, second=0, microsecond=0)
        if end <= start:
            end = start + default_duration

    try:
        return TimeWindow(start=start, end=end)
    except ValidationError as exc:
        raise EventParsingError("Extracted delete search window is invalid") from exc


def _reanchor_datetime(value: datetime, context: RequestContext) -> datetime:
    """Correct hallucinated years (e.g. 2021) using the session clock."""
    now = context.current_datetime
    if value.tzinfo is not None and now.tzinfo is not None:
        now = now.astimezone(value.tzinfo)

    if abs(value.year - now.year) <= 1:
        return value

    try:
        candidate = value.replace(year=now.year)
    except ValueError:
        candidate = value.replace(year=now.year, day=28)

    if candidate < now - timedelta(days=1):
        try:
            candidate = candidate.replace(year=now.year + 1)
        except ValueError:
            candidate = candidate.replace(year=now.year + 1, day=28)
    logger.info(
        "calendar_parser_reanchored_datetime from=%s to=%s",
        value.isoformat(timespec="seconds"),
        candidate.isoformat(timespec="seconds"),
    )
    return candidate


_PRONOUN_OR_BULK = frozenset(
    {
        "it",
        "this",
        "that",
        "them",
        "these",
        "all",
        "everything",
        "this event",
        "that event",
        "the event",
        "this meeting",
        "that meeting",
        "the meeting",
        "all events",
        "all meetings",
        "them all",
        "these events",
        "these meetings",
    }
)


def _is_pronoun_or_bulk_label(value: str) -> bool:
    return value.casefold() in _PRONOUN_OR_BULK


def _looks_like_bulk_delete(value: str) -> bool:
    text = value.casefold()
    return text in {"all", "everything", "them all", "all events", "all meetings"} or text.endswith(
        " all"
    )


def _strip_code_fence(reply: str) -> str:
    """Unwrap ```json fences, which some models add despite JSON mode."""
    text = reply.strip()
    if not text.startswith(_JSON_FENCE):
        return text

    without_open = text[len(_JSON_FENCE) :].removeprefix("json").removeprefix("JSON")
    return without_open.removesuffix(_JSON_FENCE).strip()


def _truncate(value: str, limit: int) -> str:
    """Trim over-long model output instead of failing the whole request."""
    return value if len(value) <= limit else value[:limit].rstrip()
