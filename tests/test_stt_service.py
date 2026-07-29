from types import SimpleNamespace

import pytest

from nova_agent.config.settings import Settings
from nova_agent.stt.providers.groq_stt_provider import GroqSttProvider
from nova_agent.stt.service import SttService


class _SuccessCreate:
    async def create(self, **kwargs):
        _ = kwargs
        return SimpleNamespace(text="  transcribed text  ")


class _TimeoutCreate:
    async def create(self, **kwargs):
        _ = kwargs
        raise TimeoutError("request timeout")


class _FakeProvider:
    @property
    def name(self) -> str:
        return "fake_stt"

    async def transcribe(self, audio_bytes: bytes, filename: str) -> str | None:
        _ = (audio_bytes, filename)
        return "hello"


@pytest.mark.asyncio
async def test_stt_service_returns_provider_transcript() -> None:
    service = SttService(provider=_FakeProvider())

    result = await service.transcribe_audio(audio_bytes=b"voice", filename="voice.ogg")

    assert result == "hello"


@pytest.mark.asyncio
async def test_groq_provider_returns_none_for_empty_audio() -> None:
    provider = GroqSttProvider(Settings(OPENAI_API_KEY="test-key"))

    result = await provider.transcribe(audio_bytes=b"", filename="voice.ogg")

    assert result is None


@pytest.mark.asyncio
async def test_groq_provider_returns_clean_transcript() -> None:
    provider = GroqSttProvider(Settings(OPENAI_API_KEY="test-key"))
    provider._client = SimpleNamespace(audio=SimpleNamespace(transcriptions=_SuccessCreate()))

    result = await provider.transcribe(audio_bytes=b"voice-bytes", filename="voice.ogg")

    assert result == "transcribed text"


@pytest.mark.asyncio
async def test_groq_provider_returns_none_on_timeout() -> None:
    provider = GroqSttProvider(Settings(OPENAI_API_KEY="test-key"))
    provider._client = SimpleNamespace(audio=SimpleNamespace(transcriptions=_TimeoutCreate()))

    result = await provider.transcribe(audio_bytes=b"voice-bytes", filename="voice.ogg")

    assert result is None
