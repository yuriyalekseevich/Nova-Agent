from types import SimpleNamespace

import pytest

from nova_agent.ai.providers.openai_provider import OpenAIProvider
from nova_agent.config.constants import HELLO_FALLBACK_RESPONSE
from nova_agent.config.settings import Settings
from nova_agent.models.message import IncomingMessage


class _SuccessCreate:
    def __init__(self) -> None:
        self.last_kwargs: dict = {}

    async def create(self, **kwargs):
        self.last_kwargs = kwargs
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
async def test_generate_returns_openai_content() -> None:
    provider = _build_provider()
    provider._client = SimpleNamespace(chat=SimpleNamespace(completions=_SuccessCreate()))

    message = IncomingMessage(user_id=1, chat_id=1, text="Tell me a joke")
    result = await provider.generate(message=message, context={})

    assert result == "Hi from OpenAI"


@pytest.mark.asyncio
async def test_generate_sends_context_to_the_model() -> None:
    provider = _build_provider()
    completions = _SuccessCreate()
    provider._client = SimpleNamespace(chat=SimpleNamespace(completions=completions))

    message = IncomingMessage(user_id=1, chat_id=1, text="Book it tomorrow at 15:00")
    await provider.generate(
        message=message,
        context={"current_datetime": "2026-07-30T14:11:00+02:00", "timezone": "Europe/Kyiv"},
    )

    prompts = [msg["content"] for msg in completions.last_kwargs["messages"]]
    assert any("2026-07-30T14:11:00+02:00" in prompt for prompt in prompts)
    assert any("Europe/Kyiv" in prompt for prompt in prompts)
    assert prompts[-1] == "Book it tomorrow at 15:00"


@pytest.mark.asyncio
async def test_generate_uses_fallback_when_openai_fails() -> None:
    provider = _build_provider()
    provider._client = SimpleNamespace(chat=SimpleNamespace(completions=_FailCreate()))

    message = IncomingMessage(user_id=1, chat_id=1, text="What is the weather?")
    result = await provider.generate(message=message, context={})

    assert result == HELLO_FALLBACK_RESPONSE
