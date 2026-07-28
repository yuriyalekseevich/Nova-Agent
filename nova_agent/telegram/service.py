import logging

from nova_agent.models.message import IncomingMessage
from nova_agent.models.response import AgentResponse
from nova_agent.services.message_router import MessageRouterService

logger = logging.getLogger(__name__)


class TelegramService:
    def __init__(self, router: MessageRouterService) -> None:
        self._router = router

    async def process_message(self, user_id: int, chat_id: int, text: str) -> AgentResponse:
        logger.info("telegram_service_process_message_started")
        message = IncomingMessage(user_id=user_id, chat_id=chat_id, text=text)
        response = await self._router.handle(message)
        logger.info("telegram_service_process_message_finished provider=%s", response.provider)
        return response
