from types import SimpleNamespace

import pytest

from nova_agent.ai.providers.openai_provider import OpenAIProvider
from nova_agent.config.constants import HELLO_FALLBACK_RESPONSE
from nova_agent.config.settings import Settings
from nova_agent.models.message import IncomingMessage


class _NeverCallCreate:
    async def create(self, **kwargs):
        _ = kwargs
        raise AssertionError("OpenAI should not be called for greeting")


class _SuccessCreate:
    async def create(self, **kwargs):
        _ = kwargs
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content="  Hi from OpenAI  "))]
        )


class _FailCreate:
    async def create(self, **kwargs):
        _ = kwargs
        raise RuntimeError("network down")


def _build_provider() -> OpenAIProvider:
    settings = Settings(OPENAI_API_KEY="test-key", OPENAI_MODEL="gpt-4o-mini")
    return OpenAIProvider(settings=settings)


@pytest.mark.asyncio
async def test_generate_returns_fallback_for_greeting() -> None:
    provider = _build_provider()
    provider._client = SimpleNamespace(chat=SimpleNamespace(completions=_NeverCallCreate()))

    message = IncomingMessage(user_id=1, chat_id=1, text="hello")
    result = await provider.generate(message=message, context={})

    assert result == HELLO_FALLBACK_RESPONSE


@pytest.mark.asyncio
async def test_generate_returns_openai_content_for_non_greeting() -> None:
    provider = _build_provider()
    provider._client = SimpleNamespace(chat=SimpleNamespace(completions=_SuccessCreate()))

    message = IncomingMessage(user_id=1, chat_id=1, text="Tell me a joke")
    result = await provider.generate(message=message, context={})

    assert result == "Hi from OpenAI"


@pytest.mark.asyncio
async def test_generate_uses_fallback_when_openai_fails() -> None:
    provider = _build_provider()
    provider._client = SimpleNamespace(chat=SimpleNamespace(completions=_FailCreate()))

    message = IncomingMessage(user_id=1, chat_id=1, text="What is the weather?")
    result = await provider.generate(message=message, context={})

    assert result == HELLO_FALLBACK_RESPONSE
