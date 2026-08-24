import asyncio
import logging
import threading

import pytest

from nova_agent.core.logging import ErrorLogWriter, QueuedErrorLogHandler


class _RecordingWriter:
    """Captures what the handler decided to persist."""

    def __init__(self) -> None:
        self.messages: list[str] = []

    async def write_error_log(self, message: str) -> bool:
        self.messages.append(message)
        return True


class _FailingWriter:
    def __init__(self, failures: int) -> None:
        self._remaining = failures
        self.messages: list[str] = []

    async def write_error_log(self, message: str) -> bool:
        if self._remaining > 0:
            self._remaining -= 1
            raise RuntimeError("notion is down")
        self.messages.append(message)
        return True


def _record(message: str, level: int = logging.ERROR) -> logging.LogRecord:
    return logging.LogRecord(
        name="nova_agent.telegram.handlers",
        level=level,
        pathname=__file__,
        lineno=1,
        msg=message,
        args=(),
        exc_info=None,
    )


async def _settle(handler: QueuedErrorLogHandler) -> None:
    """Let the consumer task run until the queue is empty."""
    queue = handler._queue  # noqa: SLF001
    assert queue is not None
    await asyncio.wait_for(queue.join(), timeout=2.0)


def test_writer_protocol_is_satisfied_structurally() -> None:
    assert isinstance(_RecordingWriter(), ErrorLogWriter)


@pytest.mark.asyncio
async def test_handler_writes_queued_records_in_order() -> None:
    writer = _RecordingWriter()
    handler = QueuedErrorLogHandler(writer)
    handler.start()

    handler.emit(_record("first failure"))
    handler.emit(_record("second failure"))
    await _settle(handler)
    await handler.aclose()

    assert [message.split(" | ")[-1] for message in writer.messages] == [
        "first failure",
        "second failure",
    ]


@pytest.mark.asyncio
async def test_records_logged_before_start_are_flushed_afterwards() -> None:
    writer = _RecordingWriter()
    handler = QueuedErrorLogHandler(writer)

    handler.emit(_record("failed during composition"))
    assert writer.messages == []

    handler.start()
    await _settle(handler)
    await handler.aclose()

    assert len(writer.messages) == 1
    assert "failed during composition" in writer.messages[0]


@pytest.mark.asyncio
async def test_emit_never_starts_a_thread() -> None:
    writer = _RecordingWriter()
    handler = QueuedErrorLogHandler(writer)
    handler.start()

    before = threading.active_count()
    for index in range(200):
        handler.emit(_record(f"failure {index}"))
    during = threading.active_count()

    await _settle(handler)
    await handler.aclose()

    assert during == before
    assert threading.active_count() == before


@pytest.mark.asyncio
async def test_handler_drops_oldest_instead_of_growing_without_bound() -> None:
    writer = _RecordingWriter()
    handler = QueuedErrorLogHandler(writer, max_queue_size=4)
    handler.start()

    for index in range(20):
        handler.emit(_record(f"failure {index}"))
    await _settle(handler)
    await handler.aclose()

    assert handler.dropped_records > 0
    assert len(writer.messages) + handler.dropped_records == 20


@pytest.mark.asyncio
async def test_pre_start_buffer_is_bounded() -> None:
    writer = _RecordingWriter()
    handler = QueuedErrorLogHandler(writer, max_queue_size=3)

    for index in range(10):
        handler.emit(_record(f"failure {index}"))

    handler.start()
    await _settle(handler)
    await handler.aclose()

    assert len(writer.messages) <= 3
    assert "failure 9" in writer.messages[-1]


@pytest.mark.asyncio
async def test_writer_failure_does_not_stop_the_consumer() -> None:
    writer = _FailingWriter(failures=1)
    handler = QueuedErrorLogHandler(writer)
    handler.start()

    handler.emit(_record("this one explodes"))
    handler.emit(_record("this one lands"))
    await _settle(handler)
    await handler.aclose()

    assert len(writer.messages) == 1
    assert "this one lands" in writer.messages[0]


@pytest.mark.asyncio
async def test_emit_survives_a_writer_that_never_returns() -> None:
    class _HangingWriter:
        def __init__(self) -> None:
            self.started = asyncio.Event()

        async def write_error_log(self, message: str) -> bool:
            self.started.set()
            await asyncio.sleep(3600)
            return True

    writer = _HangingWriter()
    handler = QueuedErrorLogHandler(writer, max_queue_size=2)
    handler.start()

    handler.emit(_record("hangs forever"))
    await asyncio.wait_for(writer.started.wait(), timeout=2.0)

    # A stuck write must not block callers or leak threads.
    before = threading.active_count()
    handler.emit(_record("still accepted"))
    assert threading.active_count() == before

    await handler.aclose(timeout=0.05)

    assert threading.active_count() == before


@pytest.mark.asyncio
async def test_records_accepted_while_the_loop_was_busy_are_still_flushed() -> None:
    writer = _RecordingWriter()
    handler = QueuedErrorLogHandler(writer)
    handler.start()

    # Emit from another thread and block the loop until it returns, so the record
    # is queued as a loop callback that has not run yet when we shut down.
    worker = threading.Thread(target=lambda: handler.emit(_record("logged mid-shutdown")))
    worker.start()
    worker.join()

    await handler.aclose()

    assert len(writer.messages) == 1
    assert "logged mid-shutdown" in writer.messages[0]
    assert handler.dropped_records == 0


@pytest.mark.asyncio
async def test_records_logged_after_aclose_are_buffered_not_dropped() -> None:
    writer = _RecordingWriter()
    handler = QueuedErrorLogHandler(writer)
    handler.start()
    await handler.aclose()

    handler.emit(_record("after shutdown"))

    assert handler.dropped_records == 0
    assert writer.messages == []


@pytest.mark.asyncio
async def test_aclose_cancels_the_consumer_and_leaves_no_pending_tasks() -> None:
    handler = QueuedErrorLogHandler(_RecordingWriter())
    handler.start()
    consumer = handler._consumer  # noqa: SLF001
    assert consumer is not None

    await handler.aclose()

    assert consumer.done()
    assert handler._consumer is None  # noqa: SLF001
    await handler.aclose()


@pytest.mark.asyncio
async def test_handler_ignores_records_below_error_through_the_logging_api() -> None:
    writer = _RecordingWriter()
    handler = QueuedErrorLogHandler(writer)
    handler.start()

    root = logging.getLogger()
    root.addHandler(handler)
    try:
        logging.getLogger("nova_agent.test").warning("not persisted")
        logging.getLogger("nova_agent.test").error("persisted")
        await _settle(handler)
    finally:
        root.removeHandler(handler)
        await handler.aclose()

    assert len(writer.messages) == 1
    assert "persisted" in writer.messages[0]
