import logging

from nova_agent.models.message import IncomingMessage
from nova_agent.models.response import AgentResponse
from nova_agent.services.message_router import MessageRouterService
from nova_agent.stt.service import SttService

logger = logging.getLogger(__name__)


class TelegramService:
    def __init__(self, router: MessageRouterService, stt_service: SttService) -> None:
        self._router = router
        self._stt_service = stt_service

    async def process_message(self, user_id: int, chat_id: int, text: str) -> AgentResponse:
        logger.info("telegram_service_process_message_started")
        message = IncomingMessage(user_id=user_id, chat_id=chat_id, text=text)
        response = await self._router.handle(message)
        logger.info("telegram_service_process_message_finished provider=%s", response.provider)
        return response

    async def process_voice_message(
        self,
        user_id: int,
        chat_id: int,
        audio_bytes: bytes,
        filename: str,
    ) -> AgentResponse | None:
        logger.info("telegram_service_process_voice_started audio_bytes=%s", len(audio_bytes))
        transcript = await self._stt_service.transcribe_audio(
            audio_bytes=audio_bytes,
            filename=filename,
        )
        if not transcript:
            logger.warning("telegram_service_process_voice_empty_transcript")
            return None

        logger.info("telegram_service_process_voice_transcribed transcript_chars=%s", len(transcript))
        return await self.process_message(user_id=user_id, chat_id=chat_id, text=transcript)
