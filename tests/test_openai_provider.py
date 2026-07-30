from datetime import datetime
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from nova_agent.ai.providers.base import StructuredAIProvider
from nova_agent.ai.providers.openai_provider import OpenAIProvider
from nova_agent.config.constants import HELLO_FALLBACK_RESPONSE
from nova_agent.config.settings import Settings
from nova_agent.core.exceptions import AIProviderError
from nova_agent.models.context import RequestContext
from nova_agent.models.message import IncomingMessage


class _SuccessCreate:
    def __init__(self) -> None:
        self.last_kwargs: dict[str, Any] = {}

    async def create(self, **kwargs: Any) -> SimpleNamespace:
        self.last_kwargs = kwargs
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content="  Hi from OpenAI  "))]
        )


class _FailCreate:
    async def create(self, **kwargs: Any) -> SimpleNamespace:
        _ = kwargs
        raise RuntimeError("network down")


def _build_provider() -> OpenAIProvider:
    settings = Settings(OPENAI_API_KEY="test-key", OPENAI_MODEL="gpt-4o-mini")
    return OpenAIProvider(settings=settings)


def _build_context() -> RequestContext:
    return RequestContext(
        user_id=123456,
        chat_id=654321,
        current_datetime=datetime(2026, 7, 30, 15, 30, tzinfo=ZoneInfo("Europe/Kyiv")),
        timezone="Europe/Kyiv",
        metadata={"request_id": "req-abc123"},
    )


@pytest.mark.asyncio
async def test_generate_returns_openai_content() -> None:
    provider = _build_provider()
    provider._client = SimpleNamespace(chat=SimpleNamespace(completions=_SuccessCreate()))

    message = IncomingMessage(user_id=1, chat_id=1, text="Tell me a joke")
    result = await provider.generate(message=message, context=_build_context())

    assert result == "Hi from OpenAI"


@pytest.mark.asyncio
async def test_generate_sends_temporal_context_to_the_model() -> None:
    provider = _build_provider()
    completions = _SuccessCreate()
    provider._client = SimpleNamespace(chat=SimpleNamespace(completions=completions))

    message = IncomingMessage(user_id=1, chat_id=1, text="Book it tomorrow at 15:00")
    await provider.generate(message=message, context=_build_context())

    prompts = [msg["content"] for msg in completions.last_kwargs["messages"]]
    assert any("2026-07-30T15:30:00+03:00" in prompt for prompt in prompts)
    assert any("Europe/Kyiv" in prompt for prompt in prompts)
    assert prompts[-1] == "Book it tomorrow at 15:00"


@pytest.mark.asyncio
async def test_generate_never_leaks_internal_context_to_the_model() -> None:
    provider = _build_provider()
    completions = _SuccessCreate()
    provider._client = SimpleNamespace(chat=SimpleNamespace(completions=completions))

    message = IncomingMessage(user_id=1, chat_id=1, text="What is on my calendar?")
    await provider.generate(message=message, context=_build_context())

    payload = " ".join(msg["content"] for msg in completions.last_kwargs["messages"])
    assert "123456" not in payload
    assert "654321" not in payload
    assert "req-abc123" not in payload


@pytest.mark.asyncio
async def test_generate_uses_fallback_when_openai_fails() -> None:
    provider = _build_provider()
    provider._client = SimpleNamespace(chat=SimpleNamespace(completions=_FailCreate()))

    message = IncomingMessage(user_id=1, chat_id=1, text="What is the weather?")
    result = await provider.generate(message=message, context=_build_context())

    assert result == HELLO_FALLBACK_RESPONSE


class _JsonCreate:
    def __init__(self, content: str | None = '{"action": "unsupported"}') -> None:
        self.last_kwargs: dict[str, Any] = {}
        self._content = content

    async def create(self, **kwargs: Any) -> SimpleNamespace:
        self.last_kwargs = kwargs
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=self._content))])


@pytest.mark.asyncio
async def test_complete_json_returns_the_document_verbatim() -> None:
    provider = _build_provider()
    provider._client = SimpleNamespace(chat=SimpleNamespace(completions=_JsonCreate('  {"a": 1}  ')))

    result = await provider.complete_json(system_prompt="extract", user_prompt="book it")

    assert result == '{"a": 1}'


@pytest.mark.asyncio
async def test_complete_json_asks_the_model_for_json_deterministically() -> None:
    provider = _build_provider()
    completions = _JsonCreate()
    provider._client = SimpleNamespace(chat=SimpleNamespace(completions=completions))

    await provider.complete_json(system_prompt="extract events", user_prompt="book it")

    assert completions.last_kwargs["response_format"] == {"type": "json_object"}
    assert completions.last_kwargs["temperature"] == 0.0
    assert [msg["content"] for msg in completions.last_kwargs["messages"]] == [
        "extract events",
        "book it",
    ]


@pytest.mark.asyncio
async def test_complete_json_raises_instead_of_returning_prose_on_failure() -> None:
    provider = _build_provider()
    provider._client = SimpleNamespace(chat=SimpleNamespace(completions=_FailCreate()))

    with pytest.raises(AIProviderError):
        await provider.complete_json(system_prompt="extract", user_prompt="book it")


@pytest.mark.asyncio
async def test_complete_json_raises_on_an_empty_completion() -> None:
    provider = _build_provider()
    provider._client = SimpleNamespace(chat=SimpleNamespace(completions=_JsonCreate("   ")))

    with pytest.raises(AIProviderError):
        await provider.complete_json(system_prompt="extract", user_prompt="book it")


def test_the_provider_satisfies_the_structured_capability() -> None:
    assert isinstance(_build_provider(), StructuredAIProvider)
