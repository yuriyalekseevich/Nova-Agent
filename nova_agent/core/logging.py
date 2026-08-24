import asyncio
import json
import logging
import threading
from contextvars import ContextVar
from datetime import datetime, timezone


request_id_var: ContextVar[str] = ContextVar("request_id", default="-")
user_id_var: ContextVar[str] = ContextVar("user_id", default="-")
chat_id_var: ContextVar[str] = ContextVar("chat_id", default="-")
update_id_var: ContextVar[str] = ContextVar("update_id", default="-")


def set_log_context(request_id: str, user_id: int, chat_id: int, update_id: int) -> None:
    request_id_var.set(request_id)
    user_id_var.set(str(user_id))
    chat_id_var.set(str(chat_id))
    update_id_var.set(str(update_id))


def clear_log_context() -> None:
    request_id_var.set("-")
    user_id_var.set("-")
    chat_id_var.set("-")
    update_id_var.set("-")


class ContextFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = request_id_var.get()
        record.user_id = user_id_var.get()
        record.chat_id = chat_id_var.get()
        record.update_id = update_id_var.get()
        return True


def _build_context_suffix(record: logging.LogRecord) -> str:
    request_id = getattr(record, "request_id", "-")
    user_id = getattr(record, "user_id", "-")
    chat_id = getattr(record, "chat_id", "-")
    update_id = getattr(record, "update_id", "-")

    context_parts: list[str] = []
    if request_id != "-":
        context_parts.append(f"req={request_id}")
    if user_id != "-":
        context_parts.append(f"user={user_id}")
    if chat_id != "-":
        context_parts.append(f"chat={chat_id}")
    if update_id != "-":
        context_parts.append(f"upd={update_id}")

    return f" [{', '.join(context_parts)}]" if context_parts else ""


class JsonFormatter(logging.Formatter):
    """Simple JSON formatter for structured logs."""

    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        if record.levelno >= logging.ERROR:
            payload["request_id"] = getattr(record, "request_id", "-")
            payload["user_id"] = getattr(record, "user_id", "-")
            payload["chat_id"] = getattr(record, "chat_id", "-")
            payload["update_id"] = getattr(record, "update_id", "-")
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=True)


class HumanFormatter(logging.Formatter):
    """Readable single-line formatter for local development logs."""

    def format(self, record: logging.LogRecord) -> str:
        timestamp = datetime.now().strftime("%H:%M:%S")
        level = record.levelname.ljust(5)
        logger_name = record.name.ljust(36)
        message = record.getMessage()

        context = _build_context_suffix(record) if record.levelno >= logging.ERROR else ""
        rendered = f"{timestamp} | {level} | {logger_name} | {message}{context}"

        if record.exc_info:
            rendered = f"{rendered}\n{self.formatException(record.exc_info)}"
        return rendered


class NotionErrorLogHandler(logging.Handler):
    """Fire-and-forget Notion persistence for ERROR+ records."""

    def __init__(self, writer: object) -> None:
        super().__init__(level=logging.ERROR)
        self._writer = writer
        self._formatter = HumanFormatter()

    def emit(self, record: logging.LogRecord) -> None:
        try:
            message = self._formatter.format(record)
            thread = threading.Thread(
                target=_write_notion_error_log_sync,
                args=(self._writer, message),
                daemon=True,
                name="notion-error-log",
            )
            thread.start()
        except Exception:  # pragma: no cover - logging must never raise
            return


def _write_notion_error_log_sync(writer: object, message: str) -> None:
    try:
        asyncio.run(writer.write(message))  # type: ignore[attr-defined]
    except Exception:
        return


def configure_logging(
    level: str = "INFO",
    log_format: str = "human",
    *,
    notion_api_key: str = "",
    notion_logs_database_id: str = "",
) -> None:
    handler = logging.StreamHandler()
    handler.addFilter(ContextFilter())

    if log_format.lower() == "json":
        handler.setFormatter(JsonFormatter())
    else:
        handler.setFormatter(HumanFormatter())

    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(level.upper())

    if notion_api_key.strip() and notion_logs_database_id.strip():
        from nova_agent.services.logs.notion_error_log import NotionErrorLogWriter

        notion_writer = NotionErrorLogWriter(
            api_key=notion_api_key,
            database_id=notion_logs_database_id,
        )
        root.addHandler(NotionErrorLogHandler(notion_writer))

    # Avoid leaking credentials from raw HTTP URLs in third-party logs.
    logging.getLogger("httpx").setLevel(logging.WARNING)
