import logging
from uuid import uuid4

from telegram import Update
from telegram.ext import ContextTypes

from nova_agent.core.logging import clear_log_context, set_log_context
from nova_agent.telegram.service import TelegramService

logger = logging.getLogger(__name__)


async def on_text_message(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    telegram_service: TelegramService,
) -> None:
    if not update.message or not update.message.text or not update.effective_user:
        return

    req_id = uuid4().hex[:12]
    set_log_context(
        request_id=req_id,
        user_id=update.effective_user.id,
        chat_id=update.effective_chat.id,
        update_id=update.update_id,
    )

    logger.info("incoming_telegram_message")
    try:
        response = await telegram_service.process_message(
            user_id=update.effective_user.id,
            chat_id=update.effective_chat.id,
            text=update.message.text,
        )
        logger.info("sending_telegram_reply")
        await update.message.reply_text(response.text)
        logger.info("telegram_reply_sent")
    except Exception:
        logger.exception("telegram_message_processing_failed")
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
    if not update.message or not update.message.voice or not update.effective_user:
        return

    req_id = uuid4().hex[:12]
    set_log_context(
        request_id=req_id,
        user_id=update.effective_user.id,
        chat_id=update.effective_chat.id,
        update_id=update.update_id,
    )

    logger.info("incoming_telegram_voice_message duration=%s", update.message.voice.duration)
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
            logger.warning("telegram_voice_transcription_empty")
            await update.message.reply_text(
                "I could not transcribe that voice message. Please try speaking more clearly or send text."
            )
            return

        logger.info("sending_telegram_reply_from_voice")
        await update.message.reply_text(response.text)
        logger.info("telegram_reply_sent_from_voice")
    except Exception:
        logger.exception("telegram_voice_processing_failed")
        await update.message.reply_text(
            "Sorry, I hit an internal error while processing your voice message."
        )
    finally:
        clear_log_context()
