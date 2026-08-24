import asyncio
import logging
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from openai import APITimeoutError, AsyncOpenAI

from nova_agent.config.settings import Settings
from nova_agent.stt.providers.base import BaseSttProvider

logger = logging.getLogger(__name__)


class GroqSttProvider(BaseSttProvider):
    def __init__(self, settings: Settings) -> None:
        self._model = settings.stt_model
        self._timeout_seconds = settings.stt_timeout_seconds
        self._client = AsyncOpenAI(
            api_key=settings.openai_api_key,
            base_url="https://api.groq.com/openai/v1",
        )

    @property
    def name(self) -> str:
        return "groq_stt"

    async def transcribe(self, audio_bytes: bytes, filename: str) -> str | None:
        if not audio_bytes:
            logger.warning("stt_provider_empty_audio_payload")
            return None

        suffix = Path(filename).suffix or ".ogg"
        temp_path = ""

        try:
            with NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
                tmp.write(audio_bytes)
                temp_path = tmp.name

            with open(temp_path, "rb") as file_handle:
                logger.debug(
                    "stt_provider_transcription_started provider=%s model=%s timeout=%s",
                    self.name,
                    self._model,
                    self._timeout_seconds,
                )
                result = await self._client.audio.transcriptions.create(
                    file=file_handle,
                    model=self._model,
                    timeout=self._timeout_seconds,
                )

            transcript = (getattr(result, "text", "") or "").strip()
            if not transcript:
                logger.warning(
                    "stt_provider_empty_transcript provider=%s model=%s audio_bytes=%s",
                    self.name,
                    self._model,
                    len(audio_bytes),
                )
                return None

            logger.debug(
                "stt_provider_transcription_finished provider=%s transcript_chars=%s",
                self.name,
                len(transcript),
            )
            return transcript
        except (asyncio.TimeoutError, APITimeoutError):
            logger.error(
                "❌ [STT] Transcription timed out. provider=%s model=%s timeout=%s audio_bytes=%s",
                self.name,
                self._model,
                self._timeout_seconds,
                len(audio_bytes),
            )
            return None
        except Exception as exc:  # pragma: no cover - provider/network errors
            logger.exception(
                "❌ [STT] Transcription failed. provider=%s model=%s audio_bytes=%s error=%s",
                self.name,
                self._model,
                len(audio_bytes),
                str(exc),
            )
            return None
        finally:
            if temp_path:
                try:
                    os.remove(temp_path)
                except FileNotFoundError:
                    pass
                except OSError as exc:
                    logger.warning(
                        "stt_provider_tempfile_cleanup_failed path=%s error=%s",
                        temp_path,
                        str(exc),
                    )
