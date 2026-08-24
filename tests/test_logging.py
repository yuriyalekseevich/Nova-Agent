import logging

import pytest

from nova_agent.core.logging import ContextFilter, HumanFormatter, set_log_context, clear_log_context


@pytest.fixture(autouse=True)
def _clear_context() -> None:
    clear_log_context()
    yield
    clear_log_context()


def test_human_formatter_hides_context_on_info() -> None:
    set_log_context(request_id="abc123", user_id=1, chat_id=2, update_id=99)
    formatter = HumanFormatter()
    record = logging.LogRecord(
        name="nova_agent.telegram.handlers",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg='📥 [Telegram] Received voice message from user (Duration: 4 sec).',
        args=(),
        exc_info=None,
    )
    ContextFilter().filter(record)
    rendered = formatter.format(record)
    assert "req=" not in rendered
    assert "user=" not in rendered
    assert "📥 [Telegram]" in rendered


def test_human_formatter_shows_context_on_error() -> None:
    set_log_context(request_id="abc123", user_id=447929432, chat_id=447929432, update_id=99)
    formatter = HumanFormatter()
    record = logging.LogRecord(
        name="nova_agent.services.calendar.handlers",
        level=logging.ERROR,
        pathname=__file__,
        lineno=1,
        msg="❌ [Calendar Handler] Failed.",
        args=(),
        exc_info=None,
    )
    ContextFilter().filter(record)
    rendered = formatter.format(record)
    assert "req=abc123" in rendered
    assert "user=447929432" in rendered
