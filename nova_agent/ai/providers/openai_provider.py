import logging

from openai import AsyncOpenAI

from nova_agent.ai.prompts import SYSTEM_PROMPT
from nova_agent.ai.providers.base import AIProvider
from nova_agent.config.constants import HELLO_FALLBACK_RESPONSE
from nova_agent.config.settings import Settings
from nova_agent.core.exceptions import AIProviderError
from nova_agent.models.message import IncomingMessage

logger = logging.getLogger(__name__)


class OpenAIProvider(AIProvider):
    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._client = AsyncOpenAI(api_key=settings.openai_api_key)

    @property
    def name(self) -> str:
        return "openai"

    async def generate(self, message: IncomingMessage, context: dict[str, str]) -> str:
        if message.text.strip().lower() in {"hello", "hi"}:
            # Keep behavior deterministic for MVP greeting scenario.
            logger.info("openai_provider_short_circuit_greeting")
            return HELLO_FALLBACK_RESPONSE

        try:
            logger.info("openai_provider_request_started model=%s", self._settings.openai_model)
            completion = await self._client.chat.completions.create(
                model=self._settings.openai_model,
                temperature=0.2,
                messages=[
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": message.text},
                ],
            )
            content = completion.choices[0].message.content
            if not content:
                raise AIProviderError("OpenAI returned empty content")
            logger.info("openai_provider_request_finished response_chars=%s", len(content))
            return content.strip()
        except Exception as exc:  # pragma: no cover - provider/network errors
            logger.exception("OpenAI request failed")
            raise AIProviderError(str(exc)) from exc
