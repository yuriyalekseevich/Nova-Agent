import logging
from uuid import uuid4

from telegram import Bot, CallbackQuery, Update
from telegram.error import BadRequest
from telegram.ext import ContextTypes

from nova_agent.core.exceptions import InvalidCallbackDataError
from nova_agent.core.logging import clear_log_context, set_log_context
from nova_agent.models.response import AgentResponse
from nova_agent.telegram.keyboards import build_reply_markup
from nova_agent.telegram.service import TelegramService

logger = logging.getLogger(__name__)

CALLBACK_FAILED_MESSAGE = "Sorry, I hit an internal error while applying that action."


async def on_text_message(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    telegram_service: TelegramService,
) -> None:
    if (
        not update.message
        or not update.message.text
        or not update.effective_user
        or not update.effective_chat
    ):
        return

    req_id = uuid4().hex[:12]
    set_log_context(
        request_id=req_id,
        user_id=update.effective_user.id,
        chat_id=update.effective_chat.id,
        update_id=update.update_id,
    )

    logger.info("📥 [Telegram] Received text message from user.")
    logger.info('💬 [Input] Text to process: "%s"', update.message.text)
    try:
        response = await telegram_service.process_message(
            user_id=update.effective_user.id,
            chat_id=update.effective_chat.id,
            text=update.message.text,
        )
        logger.debug("sending_telegram_reply buttons=%s", len(response.buttons))
        await update.message.reply_text(
            response.text,
            reply_markup=build_reply_markup(
                response.buttons, buttons_per_row=response.buttons_per_row
            ),
        )
        logger.debug("telegram_reply_sent")
    except Exception:
        logger.exception(
            '❌ [Telegram] Message processing failed. user_text="%s"',
            update.message.text,
        )
        await update.message.reply_text(
            "Sorry, I hit an internal error while processing your message."
        )
    finally:
        clear_log_context()


async def on_voice_message(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    telegram_service: TelegramService,
) -> None:
    if (
        not update.message
        or not update.message.voice
        or not update.effective_user
        or not update.effective_chat
    ):
        return

    req_id = uuid4().hex[:12]
    set_log_context(
        request_id=req_id,
        user_id=update.effective_user.id,
        chat_id=update.effective_chat.id,
        update_id=update.update_id,
    )

    duration = update.message.voice.duration
    logger.info(
        "📥 [Telegram] Received voice message from user (Duration: %s sec).",
        duration,
    )
    try:
        voice = update.message.voice
        telegram_file = await context.bot.get_file(voice.file_id)
        audio_data = await telegram_file.download_as_bytearray()
        response = await telegram_service.process_voice_message(
            user_id=update.effective_user.id,
            chat_id=update.effective_chat.id,
            audio_bytes=bytes(audio_data),
            filename=f"voice_{voice.file_unique_id}.ogg",
        )

        if response is None:
            logger.warning(
                "❌ [STT] Voice transcription returned empty text (duration=%s sec).",
                duration,
            )
            await update.message.reply_text(
                "I could not transcribe that voice message. Please try speaking more clearly or send text."
            )
            return

        logger.debug("sending_telegram_reply_from_voice buttons=%s", len(response.buttons))
        await update.message.reply_text(
            response.text,
            reply_markup=build_reply_markup(
                response.buttons, buttons_per_row=response.buttons_per_row
            ),
        )
        logger.debug("telegram_reply_sent_from_voice")
    except Exception:
        logger.exception(
            "❌ [Telegram] Voice processing failed. duration_sec=%s",
            duration,
        )
        await update.message.reply_text(
            "Sorry, I hit an internal error while processing your voice message."
        )
    finally:
        clear_log_context()


async def on_callback_query(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    telegram_service: TelegramService,
) -> None:
    """Apply an inline-keyboard press and rewrite the message it came from."""
    query = update.callback_query
    if query is None or not query.data or not update.effective_user or not update.effective_chat:
        return

    chat_id = update.effective_chat.id
    set_log_context(
        request_id=uuid4().hex[:12],
        user_id=update.effective_user.id,
        chat_id=chat_id,
        update_id=update.update_id,
    )

    logger.debug("incoming_telegram_callback_query data=%s", query.data)
    answered = False
    try:
        response = await telegram_service.process_callback(
            user_id=update.effective_user.id,
            chat_id=chat_id,
            callback_data=query.data,
        )
        # Acknowledge after the handler so WIP triage can return a toast/alert
        # instead of a blank ack. Until this lands, Telegram keeps a spinner.
        if response.toast is not None:
            await query.answer(text=response.toast, show_alert=response.show_alert)
        else:
            await query.answer()
        answered = True

        if response.update_message:
            await _replace_message(
                query=query, chat_id=chat_id, bot=context.bot, response=response
            )
        logger.debug(
            "telegram_callback_applied provider=%s update_message=%s toast=%s",
            response.provider,
            response.update_message,
            response.toast is not None,
        )
    except InvalidCallbackDataError:
        # A stale keyboard from an older process, or a payload we never issued.
        logger.warning("telegram_callback_unroutable callback_data=%r", query.data)
        if not answered:
            await query.answer()
    except Exception:
        logger.exception(
            "❌ [Telegram] Callback processing failed. callback_data=%r",
            query.data,
        )
        if not answered:
            await query.answer()
        await _notify_callback_failure(query)
    finally:
        clear_log_context()


async def _replace_message(
    query: CallbackQuery,
    chat_id: int,
    bot: Bot,
    response: AgentResponse,
) -> None:
    """Rewrite the message behind the pressed button.

    Editing rather than replying keeps one card per request, and dropping the
    keyboard (``reply_markup`` defaults to ``None``) removes the buttons the user
    just resolved.
    """
    markup = build_reply_markup(response.buttons, buttons_per_row=response.buttons_per_row)

    if query.message is None:
        # Telegram hides messages it considers inaccessible; still answer the user.
        logger.debug("telegram_callback_message_inaccessible_sending_new")
        await bot.send_message(chat_id=chat_id, text=response.text, reply_markup=markup)
        return

    try:
        await query.edit_message_text(text=response.text, reply_markup=markup)
    except BadRequest as exc:
        if "not modified" in str(exc).lower():
            logger.debug("telegram_callback_message_unchanged")
            return
        raise


async def _notify_callback_failure(query: CallbackQuery) -> None:
    """Best-effort error notice.

    The query is already answered by this point, so the card itself carries the
    news; a delivery failure here must not mask the error being reported.
    """
    if query.message is None:
        return
    try:
        await query.edit_message_text(text=CALLBACK_FAILED_MESSAGE)
    except Exception:
        logger.warning("telegram_callback_failure_notice_not_delivered")
