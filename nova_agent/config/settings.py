import json
from functools import lru_cache
from typing import Any

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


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
    notion_databases: dict[str, str] = Field(
        default_factory=lambda: {
            "default": "",
            "ideas": "",
            "bookmarks": "",
            "fitness": "",
            "travel": "",
            "knowledge": "",
            "spends": "",
        },
        alias="NOTION_DATABASES",
    )

    @field_validator("notion_databases", mode="before")
    @classmethod
    def _parse_notion_databases(cls, value: Any) -> dict[str, str]:
        if value is None or value == "":
            return {
                "default": "",
                "ideas": "",
                "bookmarks": "",
                "fitness": "",
                "travel": "",
                "knowledge": "",
                "spends": "",
            }
        if isinstance(value, str):
            parsed = json.loads(value)
            if not isinstance(parsed, dict):
                raise ValueError("NOTION_DATABASES must be a JSON object")
            return _normalize_notion_database_keys(parsed)
        if isinstance(value, dict):
            return _normalize_notion_database_keys(value)
        raise ValueError("NOTION_DATABASES must be a JSON object or mapping")


def _normalize_notion_database_keys(raw: dict[Any, Any]) -> dict[str, str]:
    """Normalize env keys so ``Ideas`` and ``ideas`` resolve to the same database."""
    return {str(key).strip().casefold(): str(item).strip() for key, item in raw.items()}


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
