import json
from functools import lru_cache
from typing import Any

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from nova_agent.models.notion import NotionDatabaseKey, default_notion_databases


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_name: str = Field(default="Nova Agent", alias="APP_NAME")
    app_env: str = Field(default="development", alias="APP_ENV")
    log_level: str = Field(default="INFO", alias="LOG_LEVEL")
    log_format: str = Field(default="human", alias="LOG_FORMAT")

    telegram_bot_token: str = Field(default="", alias="TELEGRAM_BOT_TOKEN")

    default_ai_provider: str = Field(default="openai", alias="DEFAULT_AI_PROVIDER")
    default_timezone: str = Field(default="UTC", alias="DEFAULT_TIMEZONE")
    openai_api_key: str = Field(default="", alias="OPENAI_API_KEY")
    openai_base_url: str = Field(default="https://api.groq.com/openai/v1", alias="OPENAI_BASE_URL")
    openai_model: str = Field(default="gpt-4o-mini", alias="OPENAI_MODEL")
    # OpenAI-compatible gateways (Groq, vLLM, …) vary in strict-schema support.
    # Turning this off keeps tool calling working; arguments are validated
    # against the same pydantic models either way.
    openai_tool_strict: bool = Field(default=True, alias="OPENAI_TOOL_STRICT")
    default_stt_provider: str = Field(default="groq", alias="DEFAULT_STT_PROVIDER")
    stt_model: str = Field(default="whisper-large-v3-turbo", alias="STT_MODEL")
    stt_timeout_seconds: float = Field(default=25.0, alias="STT_TIMEOUT_SECONDS")

    google_credentials_path: str = Field(
        default="credentials/google_service_account.json",
        alias="GOOGLE_CREDENTIALS_PATH",
    )
    google_calendar_id: str = Field(default="primary", alias="GOOGLE_CALENDAR_ID")
    google_tasks_user_email: str = Field(
        default="maliyov533@gmail.com",
        alias="GOOGLE_TASKS_USER_EMAIL",
    )
    calendar_timeout_seconds: float = Field(default=20.0, alias="CALENDAR_TIMEOUT_SECONDS")
    calendar_confirmation_ttl_seconds: float = Field(
        default=900.0,
        alias="CALENDAR_CONFIRMATION_TTL_SECONDS",
    )

    notion_api_key: str = Field(default="", alias="NOTION_API_KEY")
    notion_logs_database_id: str = Field(default="", alias="NOTION_LOGS_DATABASE_ID")
    notion_timeout_seconds: float = Field(default=20.0, alias="NOTION_TIMEOUT_SECONDS")
    notion_databases: dict[str, str] = Field(
        default_factory=default_notion_databases,
        alias="NOTION_DATABASES",
    )

    @field_validator("notion_databases", mode="before")
    @classmethod
    def _parse_notion_databases(cls, value: Any) -> dict[str, str]:
        if value is None or value == "":
            return default_notion_databases()
        if isinstance(value, str):
            parsed = json.loads(value)
            if not isinstance(parsed, dict):
                raise ValueError("NOTION_DATABASES must be a JSON object")
            return _normalize_notion_database_keys(parsed)
        if isinstance(value, dict):
            return _normalize_notion_database_keys(value)
        raise ValueError("NOTION_DATABASES must be a JSON object or mapping")


def _normalize_notion_database_keys(raw: dict[Any, Any]) -> dict[str, str]:
    """Canonicalize env keys onto the supported database set.

    ``Ideas``, ``ideas`` and ``idea`` all land on the same entry, and every
    supported key is always present (unset ones as ``""``) so a partial
    ``NOTION_DATABASES`` cannot produce a missing-key lookup later. Unrecognised
    keys are kept as-is: a workspace may carry databases we do not model yet.
    """
    normalized = default_notion_databases()
    for key, item in raw.items():
        canonical = NotionDatabaseKey.try_resolve(str(key))
        name = canonical.value if canonical is not None else str(key).strip().casefold()
        normalized[name] = str(item).strip()
    return normalized


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
