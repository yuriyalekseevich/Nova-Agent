import logging

from nova_agent.stt.providers.base import BaseSttProvider

logger = logging.getLogger(__name__)


class SttService:
    def __init__(self, provider: BaseSttProvider) -> None:
        self._provider = provider

    async def transcribe_audio(self, audio_bytes: bytes, filename: str) -> str | None:
        logger.debug(
            "stt_service_request_started provider=%s audio_bytes=%s filename=%s",
            self._provider.name,
            len(audio_bytes),
            filename,
        )
        text = await self._provider.transcribe(audio_bytes=audio_bytes, filename=filename)
        if text:
            logger.info("🗣️ [STT] Successfully transcribed voice.")
            logger.debug(
                "stt_service_request_finished provider=%s transcript_chars=%s",
                self._provider.name,
                len(text),
            )
        else:
            logger.warning(
                "❌ [STT] Transcription returned no text. provider=%s audio_bytes=%s",
                self._provider.name,
                len(audio_bytes),
            )
        return text
