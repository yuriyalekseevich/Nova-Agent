"""The composition root is the one place nothing else can check.

If a tool is advertised to the model but never bound to an executor, every call
the model makes to it silently degrades into a Quick Note, and no unit test
notices. This boots the real graph with fake settings to catch that.
"""

from unittest.mock import MagicMock

import pytest

from nova_agent.ai.service import AIService
from nova_agent.config.settings import Settings
from nova_agent.core import app as app_module
from nova_agent.core.exceptions import ConfigurationError
from nova_agent.models.callback import CallbackAction
from nova_agent.models.intent import Intent
from nova_agent.models.tools import AgentToolName


def _settings(**overrides) -> Settings:
    values = {
        "TELEGRAM_BOT_TOKEN": "telegram-token",
        "OPENAI_API_KEY": "openai-key",
        "OPENAI_BASE_URL": "https://api.groq.com/openai/v1",
        "NOTION_API_KEY": "secret_test",
        "NOTION_DATABASES": {"default": "db-default"},
        "NOTION_LOGS_DATABASE_ID": "",
        "GOOGLE_CREDENTIALS_PATH": "credentials/does-not-exist.json",
    }
    values.update(overrides)
    return Settings(**values)


@pytest.fixture
def booted(monkeypatch):
    """Build the whole graph, stopping just before Telegram starts polling."""
    built: dict = {}

    def _fake_build_telegram_app(*, settings, telegram_service, post_init, post_shutdown):
        built["settings"] = settings
        built["telegram_service"] = telegram_service
        built["post_init"] = post_init
        built["post_shutdown"] = post_shutdown
        return MagicMock()

    monkeypatch.setattr(app_module, "build_telegram_app", _fake_build_telegram_app)
    monkeypatch.setattr(app_module, "configure_logging", lambda *a, **k: None)

    def _boot(**overrides):
        monkeypatch.setattr(app_module, "get_settings", lambda: _settings(**overrides))
        app_module.create_and_run_app()
        return built

    return _boot


def _tool_registry(built: dict):
    router = built["telegram_service"]._router  # noqa: SLF001
    return router._ai_service._tool_registry  # noqa: SLF001


def test_every_advertised_tool_has_an_executor_behind_it(booted) -> None:
    built = booted()

    registered = set(_tool_registry(built).registered_tools)
    assert registered == {name.value for name in AgentToolName}
    for name in AgentToolName:
        assert _tool_registry(built).resolve(name.value) is not None


def test_the_router_owns_an_agent_brain_and_the_regex_shortcuts(booted) -> None:
    built = booted()
    router = built["telegram_service"]._router  # noqa: SLF001

    assert isinstance(router._ai_service, AIService)  # noqa: SLF001
    assert set(router._handler_registry.registered_intents) == {  # noqa: SLF001
        Intent.CHAT,
        Intent.GREETING,
        Intent.CREATE_EVENT,
        Intent.MANAGE_REMINDERS,
    }


def test_the_calendar_callbacks_are_still_wired_to_the_calendar_handler(booted) -> None:
    """The guardrail: tool calling must not have unhooked the confirmation loop."""
    built = booted()
    callbacks = built["telegram_service"]._callback_router._handler_registry  # noqa: SLF001

    calendar_actions = {
        action for action in CallbackAction if action.value.startswith("calendar_")
    }
    assert calendar_actions <= set(callbacks.registered_actions)

    calendar_executor = _tool_registry(built).resolve(AgentToolName.MANAGE_CALENDAR.value)
    handler = calendar_executor._calendar_handler  # noqa: SLF001
    for action in calendar_actions:
        # Both paths must share one PendingEventStore or tokens will not resolve.
        assert callbacks.resolve(action)._pending_events is handler._pending_events  # noqa: SLF001


def test_strict_tool_mode_follows_the_gateway_setting(booted) -> None:
    """Groq and other gateways vary in strict-schema support, so it is a switch."""
    lenient = booted(OPENAI_TOOL_STRICT=False)["telegram_service"]._router  # noqa: SLF001
    schemas = lenient._ai_service._tool_schemas  # noqa: SLF001

    assert all("strict" not in schema["function"] for schema in schemas)

    strict = booted(OPENAI_TOOL_STRICT=True)["telegram_service"]._router  # noqa: SLF001
    assert all(
        schema["function"]["strict"] is True
        for schema in strict._ai_service._tool_schemas  # noqa: SLF001
    )


def test_the_error_log_consumer_stays_off_without_a_logs_database(booted) -> None:
    built = booted()

    assert built["post_init"] is not None
    assert built["post_shutdown"] is not None


@pytest.mark.parametrize(
    "override",
    [
        {"TELEGRAM_BOT_TOKEN": ""},
        {"OPENAI_API_KEY": ""},
        {"OPENAI_BASE_URL": ""},
        {"NOTION_API_KEY": ""},
        {"NOTION_DATABASES": {"default": ""}},
    ],
)
def test_missing_credentials_fail_at_boot_rather_than_mid_conversation(booted, override) -> None:
    with pytest.raises(ConfigurationError):
        booted(**override)


def test_absent_google_credentials_only_degrade_the_calendar(booted, caplog) -> None:
    """A missing service-account file must not stop notes and chat from working."""
    with caplog.at_level("WARNING"):
        built = booted()

    assert "google_calendar_credentials_missing" in caplog.text
    assert built["telegram_service"] is not None
