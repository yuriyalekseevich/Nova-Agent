import json
import logging
from datetime import datetime
from typing import Protocol
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, ValidationError, field_validator

from nova_agent.ai.prompts import build_capture_extraction_prompt
from nova_agent.ai.providers.base import StructuredAIProvider
from nova_agent.config.constants import (
    CAPTURE_CONFIRMATION_MAX_LENGTH,
    CAPTURE_REQUEST_UNCLEAR_MESSAGE,
    CAPTURE_SUMMARY_MAX_LENGTH,
)
from nova_agent.core.exceptions import CaptureParsingError
from nova_agent.models.capture import CaptureCategory, CaptureDraft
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
    confirmation_text: str | None = None
    clarification: str | None = None

    @field_validator("suggested_category")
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
        draft = self._to_draft(extraction, context)
        logger.info(
            "capture_parser_finished has_date=%s category=%s",
            draft.extracted_date is not None,
            draft.suggested_category.value,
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
    ) -> CaptureDraft:
        if extraction.is_capture_request is False:
            raise CaptureParsingError(CAPTURE_REQUEST_UNCLEAR_MESSAGE)

        summary = (extraction.summary or "").strip()
        if not summary:
            question = (extraction.clarification or "").strip() or CAPTURE_REQUEST_UNCLEAR_MESSAGE
            raise CaptureParsingError(question)

        category = _resolve_category(extraction.suggested_category)
        confirmation = (extraction.confirmation_text or "").strip()
        if not confirmation:
            confirmation = _fallback_confirmation(summary=summary, category=category)

        tzinfo = _resolve_timezone(context.timezone)
        extracted_date: datetime | None = None
        if extraction.extracted_date:
            extracted_date = _parse_datetime(extraction.extracted_date, tzinfo)

        try:
            return CaptureDraft(
                summary=_truncate(summary, CAPTURE_SUMMARY_MAX_LENGTH),
                extracted_date=extracted_date,
                suggested_category=category,
                confirmation_text=_truncate(confirmation, CAPTURE_CONFIRMATION_MAX_LENGTH),
            )
        except ValidationError as exc:
            raise CaptureParsingError("Extracted capture draft is invalid") from exc


def _resolve_category(raw: str | None) -> CaptureCategory:
    if raw is None:
        return CaptureCategory.AMBIGUOUS
    return _CATEGORY_ALIASES.get(raw, CaptureCategory.AMBIGUOUS)


def _fallback_confirmation(*, summary: str, category: CaptureCategory) -> str:
    if category is CaptureCategory.TASK:
        return (
            f"I understood you correctly! You want me to create a reminder: '{summary}'. "
            "Should I set it up?"
        )
    if category is CaptureCategory.NOTE:
        return (
            f"I understood you correctly! You want me to create a note: '{summary}'. "
            "Should I save it?"
        )
    if category is CaptureCategory.EVENT:
        return (
            f"I understood you correctly! You want me to create an event: '{summary}'. "
            "Should I set it up?"
        )
    return (
        f"I understood you want to save this: '{summary}'. "
        "How would you like me to store it (Note, Reminder, or Event)?"
    )


def _parse_datetime(value: str, tzinfo: ZoneInfo) -> datetime:
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = f"{text[:-1]}+00:00"

    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise CaptureParsingError(f"Unparsable datetime from model: '{value[:32]}'") from exc

    return parsed if parsed.utcoffset() is not None else parsed.replace(tzinfo=tzinfo)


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
