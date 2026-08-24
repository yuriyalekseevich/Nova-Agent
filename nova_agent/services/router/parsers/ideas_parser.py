import json
import logging
from typing import Protocol

from pydantic import BaseModel, ConfigDict, ValidationError

from nova_agent.ai.prompts import build_ideas_extraction_prompt
from nova_agent.ai.providers.base import StructuredAIProvider
from nova_agent.config.constants import CAPTURE_REQUEST_UNCLEAR_MESSAGE, CAPTURE_SUMMARY_MAX_LENGTH
from nova_agent.core.exceptions import DomainParsingError
from nova_agent.models.context import RequestContext
from nova_agent.models.domain import IdeaDraft
from nova_agent.models.message import IncomingMessage

logger = logging.getLogger(__name__)

_JSON_FENCE = "```"


class IdeasParser(Protocol):
    async def parse(self, message: IncomingMessage, context: RequestContext) -> IdeaDraft:
        ...


class _RawIdeaExtraction(BaseModel):
    model_config = ConfigDict(extra="ignore")

    title: str | None = None
    tags: list[str] | None = None
    body: str | None = None


class AIIdeasParser:
    """Idea-only LLM extraction — no spend, calendar, or generic note fields."""

    def __init__(self, provider: StructuredAIProvider) -> None:
        self._provider = provider

    async def parse(self, message: IncomingMessage, context: RequestContext) -> IdeaDraft:
        logger.debug("ideas_parser_started provider=%s", self._provider.name)
        raw_reply = await self._provider.complete_json(
            system_prompt=build_ideas_extraction_prompt(context.to_prompt_variables()),
            user_prompt=message.text,
        )
        extraction = self._load(raw_reply)
        draft = self._to_draft(extraction)
        logger.debug("ideas_parser_finished title_chars=%s", len(draft.title))
        return draft

    def _load(self, raw_reply: str) -> _RawIdeaExtraction:
        try:
            payload = json.loads(_strip_code_fence(raw_reply))
        except ValueError as exc:
            raise DomainParsingError("Ideas extraction did not return valid JSON") from exc
        if not isinstance(payload, dict):
            raise DomainParsingError("Ideas extraction did not return a JSON object")
        try:
            return _RawIdeaExtraction.model_validate(payload)
        except ValidationError as exc:
            raise DomainParsingError("Ideas extraction has unusable field types") from exc

    def _to_draft(self, extraction: _RawIdeaExtraction) -> IdeaDraft:
        title = (extraction.title or "").strip()
        if not title:
            raise DomainParsingError(CAPTURE_REQUEST_UNCLEAR_MESSAGE)
        tags = tuple(tag.strip() for tag in (extraction.tags or []) if tag and tag.strip())
        body = (extraction.body or "").strip() or None
        try:
            return IdeaDraft(
                title=_truncate(title, CAPTURE_SUMMARY_MAX_LENGTH),
                tags=tags,
                body=body,
            )
        except ValidationError as exc:
            raise DomainParsingError("Extracted idea draft is invalid") from exc


def _strip_code_fence(reply: str) -> str:
    text = reply.strip()
    if not text.startswith(_JSON_FENCE):
        return text
    without_open = text[len(_JSON_FENCE) :].removeprefix("json").removeprefix("JSON")
    return without_open.removesuffix(_JSON_FENCE).strip()


def _truncate(value: str, limit: int) -> str:
    return value if len(value) <= limit else value[:limit].rstrip()
