import json
import logging
import re
from datetime import date, datetime, timedelta
from typing import Protocol
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, ValidationError, field_validator

from nova_agent.ai.prompts import build_capture_extraction_prompt
from nova_agent.ai.providers.base import StructuredAIProvider
from nova_agent.config.constants import (
    CALENDAR_WORKING_HOURS_START,
    CAPTURE_CONFIRMATION_MAX_LENGTH,
    CAPTURE_REQUEST_UNCLEAR_MESSAGE,
    CAPTURE_SUMMARY_MAX_LENGTH,
)
from nova_agent.core.exceptions import CaptureParsingError
from nova_agent.models.capture import CaptureCategory, CaptureDraft, NotionCategory
from nova_agent.models.context import RequestContext
from nova_agent.models.message import IncomingMessage

logger = logging.getLogger(__name__)

_JSON_FENCE = "```"
_CATEGORY_ALIASES = {
    "task": CaptureCategory.TASK,
    "reminder": CaptureCategory.TASK,
    "reminders": CaptureCategory.TASK,
    "todo": CaptureCategory.TASK,
    "event": CaptureCategory.EVENT,
    "calendar": CaptureCategory.EVENT,
    "meeting": CaptureCategory.EVENT,
    "note": CaptureCategory.NOTE,
    "notes": CaptureCategory.NOTE,
    "ambiguous": CaptureCategory.AMBIGUOUS,
}
_NOTION_CATEGORY_ALIASES = {
    "default": NotionCategory.DEFAULT,
    "idea": NotionCategory.IDEA,
    "ideas": NotionCategory.IDEA,
    "bookmark": NotionCategory.BOOKMARK,
    "bookmarks": NotionCategory.BOOKMARK,
    "fitness": NotionCategory.FITNESS,
    "travel": NotionCategory.TRAVEL,
    "knowledge": NotionCategory.KNOWLEDGE,
    "knowledge_base": NotionCategory.KNOWLEDGE,
    "spends": NotionCategory.SPENDS,
    "spend": NotionCategory.SPENDS,
    "expense": NotionCategory.SPENDS,
    "expenses": NotionCategory.SPENDS,
}
_MESSAGE_DESTINATION_MARKERS: tuple[tuple[NotionCategory, tuple[str, ...]], ...] = (
    (NotionCategory.IDEA, ("ideas table", "ideas database", "ideas hub", "idea table", "to ideas", "in ideas", "into ideas")),
    (NotionCategory.BOOKMARK, ("bookmarks table", "bookmark table", "to bookmarks", "in bookmarks")),
    (NotionCategory.FITNESS, ("fitness table", "fitness database", "to fitness", "in fitness")),
    (NotionCategory.TRAVEL, ("travel table", "travel database", "to travel", "in travel")),
    (NotionCategory.KNOWLEDGE, ("knowledge table", "knowledge base", "to knowledge", "in knowledge")),
    (NotionCategory.SPENDS, ("spends table", "spends database", "spend table", "expenses table", "to spends", "in spends")),
    (NotionCategory.DEFAULT, ("quick notes", "quick notes table", "default notes")),
)


class CaptureRequestParser(Protocol):
    """Turns one user message into a typed capture draft."""

    async def parse(
        self,
        message: IncomingMessage,
        context: RequestContext,
    ) -> CaptureDraft:
        """Interpret ``message``, resolving relative dates against ``context``.

        Raises:
            CaptureParsingError: the request could not be interpreted at all.
        """
        ...


class _RawExtraction(BaseModel):
    """The model's answer before it is trusted: every field is optional."""

    model_config = ConfigDict(extra="ignore")

    is_capture_request: bool | None = None
    summary: str | None = None
    extracted_date: str | None = None
    suggested_category: str | None = None
    notion_category: str | None = None
    confirmation_text: str | None = None
    clarification: str | None = None
    amount: float | None = None
    currency: str | None = None
    place: str | None = None
    location: str | None = None
    expense_type: str | None = None
    note: str | None = None
    date: str | None = None

    @field_validator("suggested_category", "notion_category")
    @classmethod
    def _normalize_category(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return value.strip().casefold() or None


class AICaptureRequestParser:
    """Extracts capture drafts with a JSON-capable AI provider.

    Only the prompt-safe view of the context is sent (``to_prompt_variables``).
    """

    def __init__(self, provider: StructuredAIProvider) -> None:
        self._provider = provider

    async def parse(
        self,
        message: IncomingMessage,
        context: RequestContext,
    ) -> CaptureDraft:
        logger.info("capture_parser_started provider=%s", self._provider.name)
        raw_reply = await self._provider.complete_json(
            system_prompt=build_capture_extraction_prompt(context.to_prompt_variables()),
            user_prompt=message.text,
        )

        extraction = self._load(raw_reply)
        draft = self._to_draft(extraction, context, message.text)
        logger.info(
            "capture_parser_finished has_date=%s category=%s notion_category=%s",
            draft.extracted_date is not None,
            draft.suggested_category.value,
            draft.notion_category.value,
        )
        return draft

    def _load(self, raw_reply: str) -> _RawExtraction:
        try:
            payload = json.loads(_strip_code_fence(raw_reply))
        except ValueError as exc:
            raise CaptureParsingError("Capture extraction did not return valid JSON") from exc

        if not isinstance(payload, dict):
            raise CaptureParsingError("Capture extraction did not return a JSON object")

        try:
            return _RawExtraction.model_validate(payload)
        except ValidationError as exc:
            raise CaptureParsingError("Capture extraction has unusable field types") from exc

    def _to_draft(
        self,
        extraction: _RawExtraction,
        context: RequestContext,
        message_text: str,
    ) -> CaptureDraft:
        if extraction.is_capture_request is False:
            raise CaptureParsingError(CAPTURE_REQUEST_UNCLEAR_MESSAGE)

        summary = (extraction.summary or "").strip()
        if not summary:
            question = (extraction.clarification or "").strip() or CAPTURE_REQUEST_UNCLEAR_MESSAGE
            raise CaptureParsingError(question)

        category = _resolve_category(extraction.suggested_category)
        notion_category = _resolve_notion_category(
            extraction.notion_category,
            summary=summary,
            suggested_category=category,
            message_text=message_text,
        )
        confirmation = (extraction.confirmation_text or "").strip()
        if not confirmation:
            confirmation = _fallback_confirmation(
                summary=summary,
                category=category,
                notion_category=notion_category,
            )

        tzinfo = _resolve_timezone(context.timezone)
        extracted_date = _resolve_extracted_date(
            raw_date=extraction.date,
            raw_extracted_date=extraction.extracted_date,
            message_text=message_text,
            summary=summary,
            anchor=context.current_datetime,
            tzinfo=tzinfo,
            notion_category=notion_category,
        )

        amount = extraction.amount
        currency = _normalize_currency(extraction.currency)
        place = (extraction.place or extraction.location or "").strip() or None
        expense_type = _normalize_expense_type(extraction.expense_type)
        note = (extraction.note or "").strip() or None
        if notion_category is NotionCategory.SPENDS:
            if currency is None and amount is not None:
                currency = "EUR"

        try:
            return CaptureDraft(
                summary=_truncate(summary, CAPTURE_SUMMARY_MAX_LENGTH),
                extracted_date=extracted_date,
                suggested_category=category,
                notion_category=notion_category,
                confirmation_text=_truncate(confirmation, CAPTURE_CONFIRMATION_MAX_LENGTH),
                amount=amount,
                currency=currency,
                place=place,
                expense_type=expense_type,
                note=note,
            )
        except ValidationError as exc:
            raise CaptureParsingError("Extracted capture draft is invalid") from exc


def _resolve_category(raw: str | None) -> CaptureCategory:
    if raw is None:
        return CaptureCategory.AMBIGUOUS
    return _CATEGORY_ALIASES.get(raw, CaptureCategory.AMBIGUOUS)


def _resolve_notion_category(
    raw: str | None,
    *,
    summary: str,
    suggested_category: CaptureCategory,
    message_text: str,
) -> NotionCategory:
    from_message = _detect_notion_destination_from_message(message_text)
    if from_message is not None:
        return from_message

    if raw is not None:
        resolved = _NOTION_CATEGORY_ALIASES.get(raw)
        if resolved is not None:
            return resolved

    if suggested_category is not CaptureCategory.NOTE:
        return NotionCategory.DEFAULT

    lowered_summary = summary.casefold()
    lowered_message = message_text.casefold()
    if _looks_like_spend(lowered_summary) or _looks_like_spend(lowered_message):
        return NotionCategory.SPENDS
    if _looks_like_url(lowered_summary):
        return NotionCategory.BOOKMARK
    if _looks_like_workout(lowered_summary):
        return NotionCategory.FITNESS
    if _looks_like_app_idea(lowered_summary):
        return NotionCategory.IDEA
    return NotionCategory.DEFAULT


def _detect_notion_destination_from_message(text: str) -> NotionCategory | None:
    lowered = text.casefold()
    for category, markers in _MESSAGE_DESTINATION_MARKERS:
        if any(marker in lowered for marker in markers):
            return category
    return None


def _looks_like_url(text: str) -> bool:
    return text.startswith(("http://", "https://", "www."))


def _looks_like_workout(text: str) -> bool:
    markers = (
        "workout",
        "gym",
        "run ",
        " running",
        "bench press",
        "squat",
        "deadlift",
        "cardio",
        "трениров",
        "зал",
    )
    return any(marker in text for marker in markers)


def _looks_like_app_idea(text: str) -> bool:
    markers = (
        "app idea",
        "startup idea",
        "product idea",
        "feature idea",
        "идея прилож",
        "идея для прилож",
    )
    return any(marker in text for marker in markers)


def _looks_like_spend(text: str) -> bool:
    markers = (
        "spent",
        "bought",
        " paid",
        "paid ",
        "left there",
        "потратил",
        "отдал",
        "одолжил",
        "купил",
        "potratil",
        "otdal",
        "odolzil",
        "kupil",
    )
    return any(marker in text for marker in markers)


def _normalize_currency(value: str | None) -> str | None:
    if value is None:
        return None
    normalized = value.strip().upper()
    return normalized or None


def _normalize_expense_type(value: str | None) -> str | None:
    if value is None:
        return None
    normalized = value.strip()
    if not normalized:
        return None
    return normalized.capitalize()


_WEEKDAY_ALIASES: dict[str, int] = {
    "monday": 0,
    "mon": 0,
    "tuesday": 1,
    "tue": 1,
    "tues": 1,
    "wednesday": 2,
    "wed": 2,
    "thursday": 3,
    "thu": 3,
    "thur": 3,
    "thurs": 3,
    "friday": 4,
    "fri": 4,
    "saturday": 5,
    "sat": 5,
    "sunday": 6,
    "sun": 6,
    "понедельник": 0,
    "пн": 0,
    "вторник": 1,
    "вт": 1,
    "среда": 2,
    "ср": 2,
    "четверг": 3,
    "чт": 3,
    "пятница": 4,
    "пт": 4,
    "суббота": 5,
    "сб": 5,
    "воскресенье": 6,
    "вс": 6,
    "понеділок": 0,
    "вівторок": 1,
    "середа": 2,
    "четвер": 3,
    "пʼятниця": 4,
    "субота": 5,
    "неділя": 6,
}

_DAY_OFFSET_MARKERS: tuple[tuple[int, tuple[str, ...]], ...] = (
    (-1, ("yesterday", "вчера", "vchera")),
    (0, ("today", "сегодня", "segodnia", "сьогодні", "sogodni")),
    (1, ("tomorrow", "завтра", "zavtra")),
)

_WEEKDAY_MODIFIER_MARKERS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("last", ("last ", "past ", "previous ", "прошлый ", "прошлую ", "прошлое ", "в прошлый ", "в прошлую ", "минувш", "минул")),
    ("next", ("next ", "following ", "следующ", "наступн")),
    ("this", ("this ", "этот ", "эту ", "это ", "цей ", "ця ")),
)


def _resolve_extracted_date(
    *,
    raw_date: str | None,
    raw_extracted_date: str | None,
    message_text: str,
    summary: str,
    anchor: datetime,
    tzinfo: ZoneInfo,
    notion_category: NotionCategory,
) -> datetime | None:
    """Resolve a capture date from model output and/or natural language in the message."""
    for raw in (raw_date, raw_extracted_date):
        if raw is None:
            continue
        text = raw.strip()
        if not text or _looks_like_placeholder_date(text):
            continue
        parsed = _try_parse_datetime(text, tzinfo)
        if parsed is not None:
            if notion_category is NotionCategory.SPENDS:
                return parsed
            return _normalize_implicit_date_only(
                parsed,
                message_text=message_text,
                summary=summary,
                tzinfo=tzinfo,
            )

    combined = " ".join(
        part for part in (message_text, summary, raw_date or "", raw_extracted_date or "") if part
    )
    resolved = _resolve_relative_date_from_text(
        combined,
        anchor=anchor,
        tzinfo=tzinfo,
        notion_category=notion_category,
    )
    if resolved is not None:
        return resolved

    if notion_category is NotionCategory.SPENDS:
        local_today = anchor.astimezone(tzinfo).date()
        return _local_noon(local_today, tzinfo)

    return None


def _looks_like_placeholder_date(value: str) -> bool:
    text = value.strip()
    if text.startswith("<") and text.endswith(">"):
        return True
    lowered = text.casefold()
    return "local iso" in lowered or "local date" in lowered


def _resolve_relative_date_from_text(
    text: str,
    *,
    anchor: datetime,
    tzinfo: ZoneInfo,
    notion_category: NotionCategory,
) -> datetime | None:
    lowered = text.casefold()
    anchor_date = anchor.astimezone(tzinfo).date()
    local_time = _local_noon if notion_category is NotionCategory.SPENDS else _local_workday_start

    for day_offset, markers in _DAY_OFFSET_MARKERS:
        if any(marker in lowered for marker in markers):
            return local_time(anchor_date + timedelta(days=day_offset), tzinfo)

    weekday_match = _find_weekday_in_text(lowered)
    if weekday_match is None:
        return None

    weekday, modifier = weekday_match
    if modifier is None:
        modifier = _default_weekday_modifier(lowered)
    target = _date_for_weekday(anchor_date, weekday, modifier=modifier)
    return local_time(target, tzinfo)


def _default_weekday_modifier(lowered: str) -> str:
    if _looks_like_spend(lowered):
        return "last"
    past_markers = (
        "yesterday",
        "вчера",
        "vchera",
        "last ",
        "past ",
        "previous ",
        "прошл",
        "потратил",
        "spent",
        "paid",
        "отдал",
    )
    if any(marker in lowered for marker in past_markers):
        return "last"
    return "next"


def _find_weekday_in_text(lowered: str) -> tuple[int, str | None] | None:
    modifier: str | None = None
    for name, markers in _WEEKDAY_MODIFIER_MARKERS:
        if any(marker in lowered for marker in markers):
            modifier = name
            break

    for alias, weekday in sorted(_WEEKDAY_ALIASES.items(), key=lambda item: len(item[0]), reverse=True):
        if re.search(rf"(?<![\w-]){re.escape(alias)}(?![\w-])", lowered):
            return weekday, modifier
    return None


def _date_for_weekday(anchor: date, weekday: int, *, modifier: str) -> date:
    current_weekday = anchor.weekday()
    if modifier == "next":
        days_ahead = (weekday - current_weekday) % 7
        if days_ahead == 0:
            days_ahead = 7
        return anchor + timedelta(days=days_ahead)
    if modifier == "this":
        days_back = (current_weekday - weekday) % 7
        return anchor - timedelta(days=days_back)

    days_back = (current_weekday - weekday) % 7
    if days_back == 0:
        days_back = 7
    return anchor - timedelta(days=days_back)


def _local_noon(day: date, tzinfo: ZoneInfo) -> datetime:
    return datetime(day.year, day.month, day.day, 12, 0, tzinfo=tzinfo)


def _local_workday_start(day: date, tzinfo: ZoneInfo) -> datetime:
    return datetime(
        day.year,
        day.month,
        day.day,
        CALENDAR_WORKING_HOURS_START,
        0,
        tzinfo=tzinfo,
    )


_TIME_IN_TEXT_RE = re.compile(
    r"\b("
    r"\d{1,2}[:.]\d{2}|"
    r"\d{1,2}\s*(am|pm|a\.m\.|p\.m\.)|"
    r"\d{1,2}\s*(час|hour)|"
    r"at\s+\d{1,2}|"
    r"в\s+\d{1,2}|"
    r"о\s+\d{1,2}|"
    r"noon|midnight|полден|полноч|утр|вечер|morning|afternoon|evening"
    r")\b",
    re.IGNORECASE,
)


def _message_specifies_clock_time(*parts: str) -> bool:
    combined = " ".join(part for part in parts if part)
    return _TIME_IN_TEXT_RE.search(combined) is not None


def _normalize_implicit_date_only(
    parsed: datetime,
    *,
    message_text: str,
    summary: str,
    tzinfo: ZoneInfo,
) -> datetime:
    """Snap model-supplied noon/midnight defaults to the working-day open."""
    if _message_specifies_clock_time(message_text, summary):
        return parsed

    local = parsed.astimezone(tzinfo)
    if local.minute == 0 and local.second == 0 and local.microsecond == 0 and local.hour == 12:
        return local.replace(
            hour=CALENDAR_WORKING_HOURS_START,
            minute=0,
            second=0,
            microsecond=0,
        )
    return parsed


def _try_parse_datetime(value: str, tzinfo: ZoneInfo) -> datetime | None:
    text = value.strip()
    if not text:
        return None
    if text.endswith(("Z", "z")):
        text = f"{text[:-1]}+00:00"

    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None

    return parsed if parsed.utcoffset() is not None else parsed.replace(tzinfo=tzinfo)


def _fallback_confirmation(
    *,
    summary: str,
    category: CaptureCategory,
    notion_category: NotionCategory,
) -> str:
    _ = (category, notion_category)
    return summary


def _parse_datetime(value: str, tzinfo: ZoneInfo) -> datetime:
    parsed = _try_parse_datetime(value, tzinfo)
    if parsed is None:
        raise CaptureParsingError(f"Unparsable datetime from model: '{value[:32]}'")
    return parsed


def _resolve_timezone(timezone_name: str) -> ZoneInfo:
    try:
        return ZoneInfo(timezone_name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise CaptureParsingError(f"Unknown session timezone '{timezone_name}'") from exc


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
