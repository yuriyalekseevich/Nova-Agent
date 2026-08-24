import logging
from collections.abc import Sequence
from typing import Any

from openai import AsyncOpenAI
from openai.types.chat import ChatCompletionMessageParam

from nova_agent.ai.prompts import SYSTEM_PROMPT, build_context_prompt
from nova_agent.ai.providers.base import AIProvider, ToolCall, ToolChoice
from nova_agent.config.constants import HELLO_FALLBACK_RESPONSE
from nova_agent.config.settings import Settings
from nova_agent.core.exceptions import AIProviderError
from nova_agent.models.context import RequestContext
from nova_agent.models.message import IncomingMessage

logger = logging.getLogger(__name__)


class OpenAIProvider(AIProvider):
    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        
        # ДИАГНОСТИКА: Проверим, что именно загружается в настройки
        raw_key = settings.openai_api_key
        if raw_key:
            masked_key = f"{raw_key[:6]}...{raw_key[-4:]} (length: {len(raw_key)})"
        else:
            masked_key = "EMPTY_OR_NONE"
        logger.debug("openai_provider_init_debug api_key_status=%s", masked_key)

        self._client = AsyncOpenAI(
            api_key=settings.openai_api_key,
            base_url=settings.openai_base_url,
        )

    @property
    def name(self) -> str:
        return "openai"

    async def generate(self, message: IncomingMessage, context: RequestContext) -> str:
        try:
            logger.debug("openai_provider_request_started model=%s", self._settings.openai_model)
            completion = await self._client.chat.completions.create(
                model=self._settings.openai_model,
                temperature=0.2,
                messages=self._build_messages(message=message, context=context),
            )
            content = completion.choices[0].message.content
            if not content:
                logger.warning("openai_provider_empty_content_fallback")
                return HELLO_FALLBACK_RESPONSE
            logger.debug("openai_provider_request_finished response_chars=%s", len(content))
            return content.strip()
        except Exception as exc:  # pragma: no cover - provider/network errors
            logger.exception("openai_provider_request_failed_fallback error=%s", str(exc))
            return HELLO_FALLBACK_RESPONSE

    async def complete_json(self, system_prompt: str, user_prompt: str) -> str:
        """Ask the model for a JSON document.

        Errors are raised rather than swallowed: extraction callers need to know
        the difference between "the model said no" and "the call never happened".
        """
        try:
            logger.debug("openai_provider_json_request_started model=%s", self._settings.openai_model)
            completion = await self._client.chat.completions.create(
                model=self._settings.openai_model,
                temperature=0.0,
                response_format={"type": "json_object"},
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
            )
        except Exception as exc:
            logger.error(
                "❌ [OpenAI] JSON completion failed. model=%s user_prompt=%r error=%s",
                self._settings.openai_model,
                user_prompt,
                exc,
            )
            raise AIProviderError("OpenAI JSON completion failed") from exc

        content = completion.choices[0].message.content
        if not content or not content.strip():
            logger.warning("openai_provider_json_empty_content")
            raise AIProviderError("OpenAI returned an empty JSON completion")

        logger.debug("openai_provider_json_request_finished response_chars=%s", len(content))
        return content.strip()

    async def choose_tool(
        self,
        system_prompt: str,
        user_prompt: str,
        tools: Sequence[dict[str, Any]],
    ) -> ToolChoice:
        """Route one message: either a tool call, or prose when nothing fits."""
        try:
            logger.debug(
                "openai_provider_tool_request_started model=%s tools=%s",
                self._settings.openai_model,
                len(tools),
            )
            completion = await self._client.chat.completions.create(
                model=self._settings.openai_model,
                temperature=0.0,
                tools=list(tools),
                tool_choice="auto",
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
            )
        except Exception as exc:
            logger.error(
                "❌ [OpenAI] Tool routing failed. model=%s user_prompt=%r error=%s",
                self._settings.openai_model,
                user_prompt,
                exc,
            )
            raise AIProviderError("OpenAI tool routing failed") from exc

        reply = completion.choices[0].message
        # Nova acts on one intent per message; extra calls would need a second
        # confirmation loop that the pending-token stores are not built for.
        calls = getattr(reply, "tool_calls", None) or []
        if calls:
            function = calls[0].function
            logger.debug("openai_provider_tool_request_finished tool=%s", function.name)
            return ToolChoice(
                tool_call=ToolCall(name=function.name, arguments=function.arguments or "{}")
            )

        text = (reply.content or "").strip()
        logger.debug("openai_provider_tool_request_finished tool=none text_chars=%s", len(text))
        return ToolChoice(text=text)

    def _build_messages(
        self,
        message: IncomingMessage,
        context: RequestContext,
    ) -> list[ChatCompletionMessageParam]:
        return [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "system", "content": build_context_prompt(context.to_prompt_variables())},
            {"role": "user", "content": message.text},
        ]