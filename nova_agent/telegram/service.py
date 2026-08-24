import logging

from nova_agent.models.message import IncomingMessage
from nova_agent.models.response import AgentResponse
from nova_agent.services.callback_router import CallbackRouterService
from nova_agent.services.message_router import MessageRouterService
from nova_agent.stt.service import SttService

logger = logging.getLogger(__name__)


class TelegramService:
    def __init__(
        self,
        router: MessageRouterService,
        stt_service: SttService,
        callback_router: CallbackRouterService,
    ) -> None:
        self._router = router
        self._stt_service = stt_service
        self._callback_router = callback_router

    async def process_message(self, user_id: int, chat_id: int, text: str) -> AgentResponse:
        logger.debug("telegram_service_process_message_started user_id=%s chat_id=%s", user_id, chat_id)
        message = IncomingMessage(user_id=user_id, chat_id=chat_id, text=text)
        response = await self._router.handle(message)
        logger.debug("telegram_service_process_message_finished provider=%s", response.provider)
        return response

    async def process_voice_message(
        self,
        user_id: int,
        chat_id: int,
        audio_bytes: bytes,
        filename: str,
    ) -> AgentResponse | None:
        logger.debug(
            "telegram_service_process_voice_started audio_bytes=%s filename=%s",
            len(audio_bytes),
            filename,
        )
        transcript = await self._stt_service.transcribe_audio(
            audio_bytes=audio_bytes,
            filename=filename,
        )
        if not transcript:
            logger.warning(
                "❌ [STT] Transcription failed or empty. audio_bytes=%s filename=%s",
                len(audio_bytes),
                filename,
            )
            return None

        logger.info('💬 [Input] Text to process: "%s"', transcript)
        return await self.process_message(user_id=user_id, chat_id=chat_id, text=transcript)

    async def process_callback(
        self,
        user_id: int,
        chat_id: int,
        callback_data: str,
    ) -> AgentResponse:
        """Apply a button press.

        Raises:
            InvalidCallbackDataError: the payload is stale, forged or unhandled.
        """
        logger.debug("telegram_service_process_callback_started callback_data=%s", callback_data)
        response = await self._callback_router.handle(
            user_id=user_id,
            chat_id=chat_id,
            callback_data=callback_data,
        )
        logger.debug("telegram_service_process_callback_finished provider=%s", response.provider)
        return response
