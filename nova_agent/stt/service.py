import logging

from nova_agent.stt.providers.base import BaseSttProvider

logger = logging.getLogger(__name__)


class SttService:
    def __init__(self, provider: BaseSttProvider) -> None:
        self._provider = provider

    async def transcribe_audio(self, audio_bytes: bytes, filename: str) -> str | None:
        logger.info("stt_service_request_started provider=%s", self._provider.name)
        text = await self._provider.transcribe(audio_bytes=audio_bytes, filename=filename)
        logger.info(
            "stt_service_request_finished provider=%s has_text=%s",
            self._provider.name,
            bool(text),
        )
        return text
