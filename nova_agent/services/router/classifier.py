import json
import logging
import re
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, ValidationError

from nova_agent.ai.prompts import build_intent_classification_prompt
from nova_agent.ai.providers.base import StructuredAIProvider
from nova_agent.models.context import RequestContext

logger = logging.getLogger(__name__)

_JSON_FENCE = "```"

_EXPENSE_FALLBACK = re.compile(
    r"\b(spent|expense|cost|paid|bought)\b"
    r"|потратил|отдал|одолжил|купил"
    r"|\b(potratil|otdal|odolzil|kupil)\b",
    re.IGNORECASE,
)
_CALENDAR_FALLBACK = re.compile(
    r"\b(calendar|schedule|book|meeting|appointment|event|slot|agenda)\b"
    r"|\b(забронируй|встреч|календар|расписан|митинг|слот)\b"
    r"|\b(понедельник|вторник|сред|четверг|пятниц|суббот|воскресен)\w*\b",
    re.IGNORECASE,
)
_IDEA_FALLBACK = re.compile(
    r"\b(idea|startup|product idea|feature idea)\b"
    r"|идея|у меня появилась идея|придумал",
    re.IGNORECASE,
)


class IntentType(StrEnum):
    """Content intents classified by the router LLM."""

    SPENDS = "spends"
    CALENDAR = "calendar"
    IDEA = "idea"
    QUICK_NOTE = "quick_note"


class _ClassificationResult(BaseModel):
    model_config = ConfigDict(extra="ignore")

    intent: str


class IntentClassifier:
    """Fast LLM classifier — maps normalized text to a content intent only."""

    def __init__(self, provider: StructuredAIProvider) -> None:
        self._provider = provider

    async def classify(self, text: str, context: RequestContext) -> IntentType:
        normalized = text.strip()
        if not normalized:
            return IntentType.QUICK_NOTE

        try:
            raw = await self._provider.complete_json(
                system_prompt=build_intent_classification_prompt(context.to_prompt_variables()),
                user_prompt=normalized,
            )
            intent = self._parse_llm_intent(raw)
            logger.debug("intent_classifier_llm intent=%s", intent.value)
            return intent
        except Exception as exc:
            fallback = self._regex_fallback(normalized)
            logger.warning(
                "intent_classifier_llm_failed fallback=%s error=%s user_text=%r",
                fallback.value,
                exc,
                normalized,
            )
            return fallback

    def _parse_llm_intent(self, raw_reply: str) -> IntentType:
        payload = json.loads(_strip_code_fence(raw_reply))
        if not isinstance(payload, dict):
            raise ValueError("classification did not return a JSON object")
        result = _ClassificationResult.model_validate(payload)
        normalized = result.intent.strip().casefold().replace("-", "_")
        alias_map = {
            "spends": IntentType.SPENDS,
            "spend": IntentType.SPENDS,
            "expense": IntentType.SPENDS,
            "expenses": IntentType.SPENDS,
            "calendar": IntentType.CALENDAR,
            "cal": IntentType.CALENDAR,
            "idea": IntentType.IDEA,
            "ideas": IntentType.IDEA,
            "quick_note": IntentType.QUICK_NOTE,
            "note": IntentType.QUICK_NOTE,
            "notes": IntentType.QUICK_NOTE,
        }
        resolved = alias_map.get(normalized)
        if resolved is None:
            raise ValueError(f"unknown intent label: {result.intent!r}")
        return resolved

    @staticmethod
    def _regex_fallback(text: str) -> IntentType:
        if _EXPENSE_FALLBACK.search(text):
            return IntentType.SPENDS
        if _CALENDAR_FALLBACK.search(text):
            return IntentType.CALENDAR
        if _IDEA_FALLBACK.search(text):
            return IntentType.IDEA
        return IntentType.QUICK_NOTE


def _strip_code_fence(reply: str) -> str:
    text = reply.strip()
    if not text.startswith(_JSON_FENCE):
        return text
    without_open = text[len(_JSON_FENCE) :].removeprefix("json").removeprefix("JSON")
    return without_open.removesuffix(_JSON_FENCE).strip()
