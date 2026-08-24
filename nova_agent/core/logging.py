import asyncio
import json
import logging
from collections import deque
from contextlib import suppress
from contextvars import ContextVar
from datetime import datetime, timezone
from typing import Protocol, runtime_checkable

# A Notion outage must never queue errors without bound; older records are the
# ones we drop, because the newest failure is the one being investigated.
ERROR_LOG_QUEUE_SIZE = 100
ERROR_LOG_DRAIN_TIMEOUT_SECONDS = 5.0

logger = logging.getLogger(__name__)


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


@runtime_checkable
class ErrorLogWriter(Protocol):
    """Durable sink for ERROR+ records. Implementations must not raise."""

    async def write_error_log(self, message: str) -> bool:
        """Persist one formatted record. Returns ``True`` when it was stored."""
        ...


class QueuedErrorLogHandler(logging.Handler):
    """Ships ERROR+ records to ``writer`` from a single task on the app loop.

    ``emit`` is called on whatever thread logged the record - a python-telegram-bot
    worker, the event loop, or the main thread during composition - so it only
    formats the record and hands it to a bounded queue. It never blocks, never
    performs I/O and never starts a thread, which is what makes a burst of errors
    or a Notion outage harmless: the queue fills, the oldest entries are dropped,
    and the bot keeps replying.

    One consumer drains the queue in order on the application loop, so error rows
    share the client and connection pool of every other Notion call instead of
    each write standing up its own.

    Records logged before ``start`` are buffered, so a failure during composition
    still reaches the sink once the loop is running.
    """

    def __init__(
        self,
        writer: ErrorLogWriter,
        *,
        max_queue_size: int = ERROR_LOG_QUEUE_SIZE,
    ) -> None:
        super().__init__(level=logging.ERROR)
        self.setFormatter(HumanFormatter())
        self._writer = writer
        self._max_queue_size = max_queue_size
        self._pending: deque[str] = deque(maxlen=max_queue_size)
        self._queue: asyncio.Queue[str] | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._consumer: asyncio.Task[None] | None = None
        self._dropped = 0

    @property
    def dropped_records(self) -> int:
        return self._dropped

    def start(self) -> None:
        """Bind to the running loop and begin draining. Idempotent."""
        if self._consumer is not None:
            return

        self._loop = asyncio.get_running_loop()
        queue: asyncio.Queue[str] = asyncio.Queue(maxsize=self._max_queue_size)
        self._queue = queue
        self._consumer = self._loop.create_task(self._drain(queue), name="error-log-writer")
        while self._pending:
            self._offer(queue, self._pending.popleft())

    async def aclose(self, timeout: float = ERROR_LOG_DRAIN_TIMEOUT_SECONDS) -> None:
        """Flush what is queued, then stop the consumer. Safe to call twice."""
        consumer, queue = self._consumer, self._queue
        self._consumer = None
        # Unbind the loop first so records logged from here on buffer instead of
        # racing the drain we are about to await.
        self._loop = None

        if queue is not None:
            # Records accepted while the loop was busy are still sitting in the
            # loop's callback queue; one turn lets them reach ``queue``.
            await asyncio.sleep(0)
            with suppress(asyncio.TimeoutError):
                await asyncio.wait_for(queue.join(), timeout=timeout)
        self._queue = None
        if consumer is not None:
            consumer.cancel()
            with suppress(asyncio.CancelledError):
                await consumer
        if self._dropped:
            # Below this handler's own level, so it cannot feed itself.
            logger.info("error_log_records_dropped count=%s", self._dropped)

    def emit(self, record: logging.LogRecord) -> None:
        try:
            message = self.format(record)
        except Exception:  # pragma: no cover - logging must never raise
            self.handleError(record)
            return

        loop, queue = self._loop, self._queue
        if loop is None or queue is None:
            self._pending.append(message)
            return

        try:
            # Bind the message to the queue that was live when we accepted it, so
            # a concurrent shutdown drains it instead of discarding it.
            loop.call_soon_threadsafe(self._offer, queue, message)
        except RuntimeError:
            # The loop closed while shutting down; stderr already has the record.
            self._dropped += 1

    def _offer(self, queue: "asyncio.Queue[str]", message: str) -> None:
        try:
            queue.put_nowait(message)
        except asyncio.QueueFull:
            self._dropped += 1

    async def _drain(self, queue: "asyncio.Queue[str]") -> None:
        while True:
            message = await queue.get()
            try:
                await self._writer.write_error_log(message)
            except asyncio.CancelledError:
                raise
            except Exception:
                # Debug, not error: reporting a failed error-write at ERROR would
                # hand this handler its own failure to write, forever.
                logger.debug("error_log_write_failed", exc_info=True)
            finally:
                queue.task_done()


def configure_logging(level: str = "INFO", log_format: str = "human") -> None:
    handler = logging.StreamHandler()
    handler.addFilter(ContextFilter())

    if log_format.lower() == "json":
        handler.setFormatter(JsonFormatter())
    else:
        handler.setFormatter(HumanFormatter())

    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(level.upper())

    # Avoid leaking credentials from raw HTTP URLs in third-party logs.
    logging.getLogger("httpx").setLevel(logging.WARNING)


def attach_error_log_handler(
    writer: ErrorLogWriter,
    *,
    max_queue_size: int = ERROR_LOG_QUEUE_SIZE,
) -> QueuedErrorLogHandler:
    """Route ERROR+ records to ``writer``; call ``start`` once the loop is running."""
    handler = QueuedErrorLogHandler(writer, max_queue_size=max_queue_size)
    logging.getLogger().addHandler(handler)
    return handler
