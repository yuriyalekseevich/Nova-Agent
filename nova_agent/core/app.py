import logging

from nova_agent.ai.providers.openai_provider import OpenAIProvider
from nova_agent.ai.service import AIService
from nova_agent.config.settings import get_settings
from nova_agent.core.exceptions import ConfigurationError
from nova_agent.core.logging import configure_logging
from nova_agent.models.intent import Intent
from nova_agent.services.context_service import ContextService
from nova_agent.services.handlers.calendar_handler import CalendarHandler
from nova_agent.services.handlers.chat_handler import ChatHandler
from nova_agent.services.handlers.expense_handler import ExpenseHandler
from nova_agent.services.handlers.greeting_handler import GreetingHandler
from nova_agent.services.handlers.registry import IntentHandlerRegistry
from nova_agent.services.handlers.task_handler import TaskHandler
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

    chat_handler = ChatHandler(ai_service=ai_service)
    handler_registry = IntentHandlerRegistry(
        handlers={
            Intent.CHAT: chat_handler,
            Intent.GREETING: GreetingHandler(),
            Intent.CREATE_EVENT: CalendarHandler(),
            Intent.CREATE_EXPENSE: ExpenseHandler(),
            Intent.CREATE_TASK: TaskHandler(),
        },
        fallback_handler=chat_handler,
    )
    logger.info(
        "intent_handlers_registered intents=%s",
        ",".join(intent.value for intent in handler_registry.registered_intents),
    )

    router = MessageRouterService(
        context_service=context_service,
        intent_detector=intent_detector,
        handler_registry=handler_registry,
    )
    telegram_service = TelegramService(router=router, stt_service=stt_service)

    logger.info("Starting %s in %s", settings.app_name, settings.app_env)
    app = build_telegram_app(settings=settings, telegram_service=telegram_service)
    logger.info("telegram_polling_start")
    app.run_polling()
