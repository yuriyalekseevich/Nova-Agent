import json
import logging
from typing import Protocol

from pydantic import BaseModel, ConfigDict, ValidationError

from nova_agent.ai.prompts import build_quick_note_extraction_prompt
from nova_agent.ai.providers.base import StructuredAIProvider
from nova_agent.config.constants import CAPTURE_REQUEST_UNCLEAR_MESSAGE, CAPTURE_SUMMARY_MAX_LENGTH
from nova_agent.core.exceptions import DomainParsingError
from nova_agent.models.context import RequestContext
from nova_agent.models.domain import QuickNoteDraft
from nova_agent.models.message import IncomingMessage

logger = logging.getLogger(__name__)

_JSON_FENCE = "```"


class QuickNotesParser(Protocol):
    async def parse(self, message: IncomingMessage, context: RequestContext) -> QuickNoteDraft:
        ...


class _RawNoteExtraction(BaseModel):
    model_config = ConfigDict(extra="ignore")

    title: str | None = None
    body: str | None = None


class AIQuickNotesParser:
    """Quick-note-only LLM extraction — no spend, calendar, or idea fields."""

    def __init__(self, provider: StructuredAIProvider) -> None:
        self._provider = provider

    async def parse(self, message: IncomingMessage, context: RequestContext) -> QuickNoteDraft:
        logger.debug("quick_notes_parser_started provider=%s", self._provider.name)
        raw_reply = await self._provider.complete_json(
            system_prompt=build_quick_note_extraction_prompt(context.to_prompt_variables()),
            user_prompt=message.text,
        )
        extraction = self._load(raw_reply)
        draft = self._to_draft(extraction)
        logger.debug("quick_notes_parser_finished title_chars=%s", len(draft.title))
        return draft

    def _load(self, raw_reply: str) -> _RawNoteExtraction:
        try:
            payload = json.loads(_strip_code_fence(raw_reply))
        except ValueError as exc:
            raise DomainParsingError("Quick note extraction did not return valid JSON") from exc
        if not isinstance(payload, dict):
            raise DomainParsingError("Quick note extraction did not return a JSON object")
        try:
            return _RawNoteExtraction.model_validate(payload)
        except ValidationError as exc:
            raise DomainParsingError("Quick note extraction has unusable field types") from exc

    def _to_draft(self, extraction: _RawNoteExtraction) -> QuickNoteDraft:
        title = (extraction.title or "").strip()
        if not title:
            raise DomainParsingError(CAPTURE_REQUEST_UNCLEAR_MESSAGE)
        body = (extraction.body or "").strip() or None
        try:
            return QuickNoteDraft(
                title=_truncate(title, CAPTURE_SUMMARY_MAX_LENGTH),
                body=body,
            )
        except ValidationError as exc:
            raise DomainParsingError("Extracted quick note draft is invalid") from exc


def _strip_code_fence(reply: str) -> str:
    text = reply.strip()
    if not text.startswith(_JSON_FENCE):
        return text
    without_open = text[len(_JSON_FENCE) :].removeprefix("json").removeprefix("JSON")
    return without_open.removesuffix(_JSON_FENCE).strip()


def _truncate(value: str, limit: int) -> str:
    return value if len(value) <= limit else value[:limit].rstrip()
