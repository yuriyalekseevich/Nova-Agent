import logging

from nova_agent.ai.providers.openai_provider import OpenAIProvider
from nova_agent.ai.service import AIService
from nova_agent.config.settings import get_settings
from nova_agent.core.exceptions import ConfigurationError
from nova_agent.core.logging import configure_logging
from nova_agent.services.context_service import ContextService
from nova_agent.services.future.calendar_service import CalendarService
from nova_agent.services.future.expense_service import ExpenseService
from nova_agent.services.future.task_service import TaskService
from nova_agent.stt.providers.groq_stt_provider import GroqSttProvider
from nova_agent.stt.service import SttService
from nova_agent.services.intent_detector import IntentDetector
from nova_agent.services.message_router import MessageRouterService
from nova_agent.telegram.bot import build_telegram_app
from nova_agent.telegram.service import TelegramService

logger = logging.getLogger(__name__)


def create_and_run_app() -> None:
    settings = get_settings()
    configure_logging(settings.log_level, settings.log_format)
    logger.info("configuration_loaded app_env=%s provider=%s", settings.app_env, settings.default_ai_provider)

    if not settings.telegram_bot_token:
        raise ConfigurationError("TELEGRAM_BOT_TOKEN is required")
    if not settings.openai_api_key:
        raise ConfigurationError("OPENAI_API_KEY is required")
    if not settings.openai_base_url:
        raise ConfigurationError("OPENAI_BASE_URL is required")

    provider = OpenAIProvider(settings)
    stt_provider = GroqSttProvider(settings)
    ai_service = AIService(provider=provider)
    stt_service = SttService(provider=stt_provider)
    context_service = ContextService(timezone_name=settings.default_timezone)
    intent_detector = IntentDetector()

    router = MessageRouterService(
        ai_service=ai_service,
        context_service=context_service,
        intent_detector=intent_detector,
        calendar_service=CalendarService(),
        expense_service=ExpenseService(),
        task_service=TaskService(),
    )
    telegram_service = TelegramService(router=router, stt_service=stt_service)

    logger.info("Starting %s in %s", settings.app_name, settings.app_env)
    app = build_telegram_app(settings=settings, telegram_service=telegram_service)
    logger.info("telegram_polling_start")
    app.run_polling()
