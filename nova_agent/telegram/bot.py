import logging
from collections.abc import Callable, Coroutine
from typing import Any
from functools import partial

from telegram import Update
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, MessageHandler, filters
from telegram.ext import ContextTypes

from nova_agent.config.settings import Settings
from nova_agent.models.callback import build_callback_pattern
from nova_agent.telegram.handlers import on_callback_query, on_text_message, on_voice_message
from nova_agent.telegram.service import TelegramService

logger = logging.getLogger(__name__)


async def on_start(update, context) -> None:
    if update.message:
        await update.message.reply_text("Nova Agent is online.")


async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    if isinstance(update, Update):
        logger.exception("telegram_global_error update_id=%s", update.update_id, exc_info=context.error)
    else:
        logger.exception("telegram_global_error unknown_update", exc_info=context.error)


def build_telegram_app(
    settings: Settings,
    telegram_service: TelegramService,
    *,
    post_init: Callable[[Application], Coroutine[Any, Any, None]] | None = None,
    post_shutdown: Callable[[Application], Coroutine[Any, Any, None]] | None = None,
) -> Application:
    """Build the polling application.

    ``post_init`` and ``post_shutdown`` are the only hooks that run with the
    application's event loop alive, so anything loop-bound (background tasks,
    async flushes) has to start and stop there rather than during composition.
    """
    logger.info("building_telegram_application")
    builder = Application.builder().token(settings.telegram_bot_token)
    if post_init is not None:
        builder = builder.post_init(post_init)
    if post_shutdown is not None:
        builder = builder.post_shutdown(post_shutdown)
    app = builder.build()

    app.add_handler(CommandHandler("start", on_start))
    app.add_handler(
        MessageHandler(
            filters.TEXT & ~filters.COMMAND,
            partial(on_text_message, telegram_service=telegram_service),
        )
    )
    app.add_handler(
        MessageHandler(
            filters.VOICE,
            partial(on_voice_message, telegram_service=telegram_service),
        )
    )
    # The pattern is derived from the registered callback actions, so a new
    # confirmation flow starts receiving presses without touching this file.
    app.add_handler(
        CallbackQueryHandler(
            partial(on_callback_query, telegram_service=telegram_service),
            pattern=build_callback_pattern(),
        )
    )
    app.add_error_handler(on_error)
    logger.info("telegram_handlers_registered")
    return app
