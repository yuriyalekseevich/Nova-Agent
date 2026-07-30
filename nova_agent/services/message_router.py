import logging

from nova_agent.ai.service import AIService
from nova_agent.config.constants import GREETING_RESPONSE
from nova_agent.models.intent import Intent
from nova_agent.models.message import IncomingMessage
from nova_agent.models.response import AgentResponse
from nova_agent.services.context_service import ContextService
from nova_agent.services.intent_detector import IntentDetector
from nova_agent.services.future.calendar_service import CalendarService
from nova_agent.services.future.expense_service import ExpenseService
from nova_agent.services.future.task_service import TaskService

logger = logging.getLogger(__name__)


class MessageRouterService:
    def __init__(
        self,
        ai_service: AIService,
        context_service: ContextService,
        intent_detector: IntentDetector,
        calendar_service: CalendarService,
        expense_service: ExpenseService,
        task_service: TaskService,
    ) -> None:
        self._ai_service = ai_service
        self._context_service = context_service
        self._intent_detector = intent_detector
        self._calendar_service = calendar_service
        self._expense_service = expense_service
        self._task_service = task_service

    async def handle(self, message: IncomingMessage) -> AgentResponse:
        intent = self._intent_detector.detect(message)
        logger.info("message_router_intent_detected intent=%s", intent.value)

        if intent == Intent.GREETING:
            logger.info("message_router_route greeting")
            return AgentResponse(text=GREETING_RESPONSE, provider="message-router")
        if intent == Intent.CREATE_EXPENSE:
            logger.info("message_router_route expense_service")
            return await self._expense_service.handle(message)
        if intent == Intent.CREATE_TASK:
            logger.info("message_router_route task_service")
            return await self._task_service.handle(message)
        if intent == Intent.CREATE_EVENT:
            logger.info("message_router_route calendar_service")
            return await self._calendar_service.handle(message)

        logger.info("message_router_route ai_service")
        context = await self._context_service.build_context(message)
        return await self._ai_service.ask(message=message, context=context)
