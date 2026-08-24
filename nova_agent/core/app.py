import logging

from telegram.ext import Application

from nova_agent.ai.providers.openai_provider import OpenAIProvider
from nova_agent.ai.service import AIService
from nova_agent.config.settings import get_settings
from nova_agent.core.exceptions import ConfigurationError
from nova_agent.core.logging import attach_error_log_handler, configure_logging
from nova_agent.models.callback import CallbackAction
from nova_agent.models.intent import Intent
from nova_agent.models.tools import AgentToolName
from nova_agent.services.agent.delegating_executors import (
    CreateReminderExecutor,
    ManageCalendarExecutor,
    ManageRemindersExecutor,
    SearchNotesExecutor,
)
from nova_agent.services.agent.notion_executors import (
    SaveBookmarkExecutor,
    SaveFitnessLogExecutor,
    SaveIdeaExecutor,
    SaveKnowledgeEntryExecutor,
    SaveQuickNoteExecutor,
    SaveSpendExecutor,
    SaveTravelLogExecutor,
)
from nova_agent.services.agent.registry import ToolExecutorRegistry
from nova_agent.services.calendar.agenda_memory import LastAgendaStore
from nova_agent.services.calendar.deletion_state import PendingDeletionStore
from nova_agent.services.calendar.handlers import CalendarCallbackHandler, CalendarHandler
from nova_agent.services.calendar.parser import AICalendarRequestParser
from nova_agent.services.calendar.service import GoogleCalendarService
from nova_agent.services.calendar.state import PendingEventStore
from nova_agent.services.callback_router import CallbackRouterService
from nova_agent.services.callbacks.registry import CallbackHandlerRegistry
from nova_agent.services.capture.handlers import (
    CaptureCallbackHandler,
    CaptureFollowupHandler,
    CaptureHandler,
)
from nova_agent.services.capture.parser import AICaptureRequestParser
from nova_agent.services.capture.state import PendingCaptureStore
from nova_agent.services.context_service import ContextService
from nova_agent.services.handlers.chat_handler import ChatHandler
from nova_agent.services.handlers.greeting_handler import GreetingHandler
from nova_agent.services.handlers.registry import IntentHandlerRegistry
from nova_agent.services.intent_detector import IntentDetector
from nova_agent.services.message_router import MessageRouterService
from nova_agent.services.notes.factory import create_notes_service
from nova_agent.services.notes.handlers import NotesCallbackHandler, NotesHandler
from nova_agent.services.notes.state import PendingNoteDeletionStore
from nova_agent.services.tasks.factory import create_tasks_service
from nova_agent.services.tasks.handlers import RemindersCallbackHandler, RemindersHandler
from nova_agent.services.tasks.list_memory import LastRemindersStore
from nova_agent.services.tasks.state import PendingReminderActionStore
from nova_agent.stt.providers.groq_stt_provider import GroqSttProvider
from nova_agent.stt.service import SttService
from nova_agent.telegram.bot import build_telegram_app
from nova_agent.telegram.service import TelegramService

logger = logging.getLogger(__name__)


def create_and_run_app() -> None:
    settings = get_settings()
    configure_logging(settings.log_level, settings.log_format)
    logger.debug(
        "configuration_loaded app_env=%s provider=%s",
        settings.app_env,
        settings.default_ai_provider,
    )

    if not settings.telegram_bot_token:
        raise ConfigurationError("TELEGRAM_BOT_TOKEN is required")
    if not settings.openai_api_key:
        raise ConfigurationError("OPENAI_API_KEY is required")
    if not settings.openai_base_url:
        raise ConfigurationError("OPENAI_BASE_URL is required")
    if not settings.notion_api_key:
        raise ConfigurationError("NOTION_API_KEY is required")
    if not settings.notion_databases.get("default"):
        raise ConfigurationError(
            "NOTION_DATABASES must include a non-empty 'default' database id"
        )

    provider = OpenAIProvider(settings)
    stt_provider = GroqSttProvider(settings)
    stt_service = SttService(provider=stt_provider)
    context_service = ContextService(timezone_name=settings.default_timezone)
    agenda_memory = LastAgendaStore(ttl_seconds=settings.calendar_confirmation_ttl_seconds)
    reminders_list_memory = LastRemindersStore(
        ttl_seconds=settings.calendar_confirmation_ttl_seconds
    )
    pending_reminder_actions = PendingReminderActionStore(
        ttl_seconds=settings.calendar_confirmation_ttl_seconds
    )
    intent_detector = IntentDetector(
        has_calendar_context=agenda_memory.has_context,
        has_reminders_context=reminders_list_memory.has_context,
        match_reminders_followup=reminders_list_memory.matches_followup,
        has_reminders_awaiting=pending_reminder_actions.has_awaiting,
    )

    calendar_service = GoogleCalendarService(
        credentials_path=settings.google_credentials_path,
        calendar_id=settings.google_calendar_id,
        timeout_seconds=settings.calendar_timeout_seconds,
    )
    if not calendar_service.credentials_path.is_file():
        # Not fatal: chat, expenses and tasks keep working, and the calendar
        # handler answers with a clear message instead of the bot refusing to boot.
        logger.warning(
            "google_calendar_credentials_missing path=%s",
            calendar_service.credentials_path,
        )
    pending_events = PendingEventStore(ttl_seconds=settings.calendar_confirmation_ttl_seconds)
    pending_deletions = PendingDeletionStore(
        ttl_seconds=settings.calendar_confirmation_ttl_seconds
    )
    calendar_handler = CalendarHandler(
        parser=AICalendarRequestParser(provider=provider),
        calendar_service=calendar_service,
        pending_events=pending_events,
        pending_deletions=pending_deletions,
        agenda_memory=agenda_memory,
    )

    pending_captures = PendingCaptureStore(
        ttl_seconds=settings.calendar_confirmation_ttl_seconds
    )
    capture_handler = CaptureHandler(
        parser=AICaptureRequestParser(provider=provider),
        pending_captures=pending_captures,
    )

    notes_service = create_notes_service(settings)
    # ERROR+ records go to Notion through the same client as everything else, so
    # they queue behind one rate limiter instead of racing note writes.
    error_log_handler = (
        attach_error_log_handler(notes_service) if notes_service.logs_database_id else None
    )
    if error_log_handler is None:
        logger.info("notion_error_log_disabled reason=no_logs_database_configured")

    pending_note_deletions = PendingNoteDeletionStore(
        ttl_seconds=settings.calendar_confirmation_ttl_seconds
    )
    notes_handler = NotesHandler(
        notes_service=notes_service,
        pending_deletions=pending_note_deletions,
    )

    tasks_service = create_tasks_service(settings)
    if not tasks_service.credentials_path.is_file():
        logger.warning(
            "google_tasks_credentials_missing path=%s",
            tasks_service.credentials_path,
        )
    reminders_handler = RemindersHandler(
        reminders_service=tasks_service,
        pending_actions=pending_reminder_actions,
        list_memory=reminders_list_memory,
    )

    # Every tool the model may pick, bound to the thing that carries it out.
    # The delegating executors hand the untouched message to handlers that own
    # their own parsing, which is what keeps the calendar flow byte-identical.
    tool_registry = ToolExecutorRegistry(
        executors={
            AgentToolName.SAVE_SPEND: SaveSpendExecutor(notes_service),
            AgentToolName.SAVE_IDEA: SaveIdeaExecutor(notes_service),
            AgentToolName.SAVE_BOOKMARK: SaveBookmarkExecutor(notes_service),
            AgentToolName.SAVE_FITNESS_LOG: SaveFitnessLogExecutor(notes_service),
            AgentToolName.SAVE_TRAVEL_LOG: SaveTravelLogExecutor(notes_service),
            AgentToolName.SAVE_KNOWLEDGE_ENTRY: SaveKnowledgeEntryExecutor(notes_service),
            AgentToolName.SAVE_QUICK_NOTE: SaveQuickNoteExecutor(notes_service),
            AgentToolName.CREATE_REMINDER: CreateReminderExecutor(capture_handler),
            AgentToolName.SEARCH_NOTES: SearchNotesExecutor(notes_handler),
            AgentToolName.MANAGE_REMINDERS: ManageRemindersExecutor(reminders_handler),
            AgentToolName.MANAGE_CALENDAR: ManageCalendarExecutor(calendar_handler),
        }
    )
    logger.info(
        "agent_tools_registered tools=%s",
        ",".join(tool_registry.registered_tools),
    )

    ai_service = AIService(
        provider=provider,
        tool_registry=tool_registry,
        strict_tools=settings.openai_tool_strict,
    )
    chat_handler = ChatHandler(ai_service=ai_service)

    handler_registry = IntentHandlerRegistry(
        handlers={
            Intent.CHAT: chat_handler,
            Intent.GREETING: GreetingHandler(),
            Intent.CREATE_EVENT: calendar_handler,
            Intent.MANAGE_REMINDERS: reminders_handler,
        },
        fallback_handler=chat_handler,
    )
    logger.info(
        "intent_handlers_registered intents=%s",
        ",".join(intent.value for intent in handler_registry.registered_intents),
    )

    calendar_callback_handler = CalendarCallbackHandler(
        calendar_service=calendar_service,
        pending_events=pending_events,
        pending_deletions=pending_deletions,
        agenda_memory=agenda_memory,
    )
    capture_callback_handler = CaptureCallbackHandler(
        pending_captures=pending_captures,
        notes_service=notes_service,
        tasks_service=tasks_service,
        calendar_service=calendar_service,
    )
    capture_followup_handler = CaptureFollowupHandler(
        pending_captures=pending_captures,
        callback_handler=capture_callback_handler,
    )
    notes_callback_handler = NotesCallbackHandler(
        notes_service=notes_service,
        pending_deletions=pending_note_deletions,
    )
    reminders_callback_handler = RemindersCallbackHandler(
        reminders_service=tasks_service,
        pending_actions=pending_reminder_actions,
        list_memory=reminders_list_memory,
    )
    callback_registry = CallbackHandlerRegistry(
        handlers={
            CallbackAction.CALENDAR_APPROVE: calendar_callback_handler,
            CallbackAction.CALENDAR_APPROVE_OVERLAP: calendar_callback_handler,
            CallbackAction.CALENDAR_FIND_ALTERNATIVES: calendar_callback_handler,
            CallbackAction.CALENDAR_SELECT_ALT: calendar_callback_handler,
            CallbackAction.CALENDAR_DECLINE: calendar_callback_handler,
            CallbackAction.CALENDAR_DELETE_CONFIRM: calendar_callback_handler,
            CallbackAction.CALENDAR_DELETE_DECLINE: calendar_callback_handler,
            CallbackAction.CALENDAR_DELETE_SELECT: calendar_callback_handler,
            CallbackAction.CALENDAR_DELETE_ALL: calendar_callback_handler,
            CallbackAction.CAPTURE_SAVE_NOTE: capture_callback_handler,
            CallbackAction.CAPTURE_SAVE_TASK: capture_callback_handler,
            CallbackAction.CAPTURE_SAVE_EVENT: capture_callback_handler,
            CallbackAction.NOTE_DELETE_CONFIRM: notes_callback_handler,
            CallbackAction.NOTE_DELETE_DECLINE: notes_callback_handler,
            CallbackAction.NOTE_DELETE_SELECT: notes_callback_handler,
            CallbackAction.NOTE_DELETE_ALL: notes_callback_handler,
            CallbackAction.REMINDER_SELECT: reminders_callback_handler,
            CallbackAction.REMINDER_CANCEL: reminders_callback_handler,
            CallbackAction.REMINDER_CONFIRM: reminders_callback_handler,
            CallbackAction.REMINDER_APPLY_ALL: reminders_callback_handler,
            CallbackAction.REMINDER_DELETE: reminders_callback_handler,
            CallbackAction.REMINDER_RENAME: reminders_callback_handler,
            CallbackAction.REMINDER_RESCHEDULE: reminders_callback_handler,
        }
    )
    logger.info(
        "callback_handlers_registered actions=%s",
        ",".join(action.value for action in callback_registry.registered_actions),
    )

    router = MessageRouterService(
        context_service=context_service,
        intent_detector=intent_detector,
        handler_registry=handler_registry,
        ai_service=ai_service,
        capture_followup_handler=capture_followup_handler,
    )
    callback_router = CallbackRouterService(
        context_service=context_service,
        handler_registry=callback_registry,
    )
    telegram_service = TelegramService(
        router=router,
        stt_service=stt_service,
        callback_router=callback_router,
    )

    async def _start_background_tasks(_: Application) -> None:
        if error_log_handler is not None:
            error_log_handler.start()
            logger.debug("notion_error_log_consumer_started")

    async def _stop_background_tasks(_: Application) -> None:
        if error_log_handler is not None:
            await error_log_handler.aclose()

    logger.info("Starting %s in %s", settings.app_name, settings.app_env)
    app = build_telegram_app(
        settings=settings,
        telegram_service=telegram_service,
        post_init=_start_background_tasks,
        post_shutdown=_stop_background_tasks,
    )
    logger.info("telegram_polling_start")
    app.run_polling()
