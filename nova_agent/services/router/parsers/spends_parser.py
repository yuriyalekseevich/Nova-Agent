import json
import logging
import re
from datetime import date, datetime, timedelta
from typing import Protocol
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, ValidationError, field_validator

from nova_agent.ai.prompts import build_spends_extraction_prompt
from nova_agent.ai.providers.base import StructuredAIProvider
from nova_agent.config.constants import (
    CAPTURE_REQUEST_UNCLEAR_MESSAGE,
    CAPTURE_SUMMARY_MAX_LENGTH,
)
from nova_agent.core.exceptions import DomainParsingError
from nova_agent.models.context import RequestContext
from nova_agent.models.domain import SpendDraft
from nova_agent.models.message import IncomingMessage

logger = logging.getLogger(__name__)

_JSON_FENCE = "```"

_WEEKDAY_ALIASES: dict[str, int] = {
    "monday": 0, "mon": 0, "tuesday": 1, "tue": 1, "wednesday": 2, "wed": 2,
    "thursday": 3, "thu": 3, "friday": 4, "fri": 4, "saturday": 5, "sat": 5,
    "sunday": 6, "sun": 6,
    "понедельник": 0, "пн": 0, "вторник": 1, "вт": 1, "среда": 2, "ср": 2,
    "четверг": 3, "чт": 3, "пятница": 4, "пт": 4, "суббота": 5, "сб": 5,
    "воскресенье": 6, "вс": 6,
}


class SpendsParser(Protocol):
    async def parse(self, message: IncomingMessage, context: RequestContext) -> SpendDraft:
        ...


class _RawSpendExtraction(BaseModel):
    model_config = ConfigDict(extra="ignore")

    summary: str | None = None
    amount: float | None = None
    currency: str | None = None
    place: str | None = None
    expense_type: str | None = None
    date: str | None = None
    note: str | None = None

    @field_validator("currency")
    @classmethod
    def _normalize_currency(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip().upper()
        return normalized or None


class AISpendsParser:
    """Spend-only LLM extraction — no calendar, task, or note fields."""

    def __init__(self, provider: StructuredAIProvider) -> None:
        self._provider = provider

    async def parse(self, message: IncomingMessage, context: RequestContext) -> SpendDraft:
        logger.debug("spends_parser_started provider=%s", self._provider.name)
        raw_reply = await self._provider.complete_json(
            system_prompt=build_spends_extraction_prompt(context.to_prompt_variables()),
            user_prompt=message.text,
        )
        extraction = self._load(raw_reply)
        draft = self._to_draft(extraction, context, message.text)
        logger.debug(
            "spends_parser_finished amount=%s place=%s",
            draft.amount,
            draft.place,
        )
        return draft

    def _load(self, raw_reply: str) -> _RawSpendExtraction:
        try:
            payload = json.loads(_strip_code_fence(raw_reply))
        except ValueError as exc:
            raise DomainParsingError("Spends extraction did not return valid JSON") from exc
        if not isinstance(payload, dict):
            raise DomainParsingError("Spends extraction did not return a JSON object")
        try:
            return _RawSpendExtraction.model_validate(payload)
        except ValidationError as exc:
            raise DomainParsingError("Spends extraction has unusable field types") from exc

    def _to_draft(
        self,
        extraction: _RawSpendExtraction,
        context: RequestContext,
        message_text: str,
    ) -> SpendDraft:
        summary = (extraction.summary or "").strip()
        if not summary:
            raise DomainParsingError(CAPTURE_REQUEST_UNCLEAR_MESSAGE)

        tzinfo = _resolve_timezone(context.timezone)
        spend_date = _resolve_spend_date(
            raw_date=extraction.date,
            message_text=message_text,
            anchor=context.current_datetime,
            tzinfo=tzinfo,
        )
        currency = extraction.currency
        amount = extraction.amount
        if currency is None and amount is not None:
            currency = "EUR"

        place = (extraction.place or "").strip() or None
        expense_type = _normalize_expense_type(extraction.expense_type)
        note = (extraction.note or "").strip() or None

        try:
            return SpendDraft(
                summary=_truncate(summary, CAPTURE_SUMMARY_MAX_LENGTH),
                amount=amount,
                currency=currency,
                place=place,
                expense_type=expense_type,
                spend_date=spend_date,
                note=note,
            )
        except ValidationError as exc:
            raise DomainParsingError("Extracted spend draft is invalid") from exc


def _resolve_spend_date(
    *,
    raw_date: str | None,
    message_text: str,
    anchor: datetime,
    tzinfo: ZoneInfo,
) -> datetime:
    if raw_date:
        parsed = _try_parse_datetime(raw_date.strip(), tzinfo)
        if parsed is not None:
            return parsed

    lowered = message_text.casefold()
    anchor_date = anchor.astimezone(tzinfo).date()
    for offset, markers in (
        (-1, ("yesterday", "вчера", "vchera")),
        (0, ("today", "сегодня", "segodnia", "сьогодні")),
        (1, ("tomorrow", "завтра", "zavtra")),
    ):
        if any(marker in lowered for marker in markers):
            return _local_noon(anchor_date + timedelta(days=offset), tzinfo)

    for alias, weekday in sorted(_WEEKDAY_ALIASES.items(), key=lambda item: len(item[0]), reverse=True):
        if re.search(rf"(?<![\w-]){re.escape(alias)}(?![\w-])", lowered):
            modifier = "last" if any(m in lowered for m in ("last ", "past ", "прошл", "потратил", "spent", "paid")) else "last"
            target = _date_for_weekday(anchor_date, weekday, modifier=modifier)
            return _local_noon(target, tzinfo)

    return _local_noon(anchor_date, tzinfo)


def _date_for_weekday(anchor: date, weekday: int, *, modifier: str) -> date:
    current_weekday = anchor.weekday()
    days_back = (current_weekday - weekday) % 7
    if days_back == 0:
        days_back = 7
    return anchor - timedelta(days=days_back)


def _local_noon(day: date, tzinfo: ZoneInfo) -> datetime:
    return datetime(day.year, day.month, day.day, 12, 0, tzinfo=tzinfo)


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


def _resolve_timezone(timezone_name: str) -> ZoneInfo:
    try:
        return ZoneInfo(timezone_name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise DomainParsingError(f"Unknown session timezone '{timezone_name}'") from exc


def _normalize_expense_type(value: str | None) -> str | None:
    if value is None:
        return None
    normalized = value.strip()
    return normalized.capitalize() if normalized else None


def _strip_code_fence(reply: str) -> str:
    text = reply.strip()
    if not text.startswith(_JSON_FENCE):
        return text
    without_open = text[len(_JSON_FENCE) :].removeprefix("json").removeprefix("JSON")
    return without_open.removesuffix(_JSON_FENCE).strip()


def _truncate(value: str, limit: int) -> str:
    return value if len(value) <= limit else value[:limit].rstrip()
