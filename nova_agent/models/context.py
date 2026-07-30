from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator


class RequestContext(BaseModel):
    """Request-scoped facts every intent handler can rely on.

    The boundary is deliberate: ``user_id``, ``chat_id`` and ``metadata`` are
    internal and never leave the process, while ``to_prompt_variables`` returns
    the only subset that may be handed to a third-party LLM provider.
    """

    model_config = ConfigDict(frozen=True)

    user_id: int
    chat_id: int
    current_datetime: datetime
    timezone: str = Field(min_length=1)
    metadata: dict[str, str] = Field(default_factory=dict)

    @field_validator("current_datetime")
    @classmethod
    def _reject_naive_datetime(cls, value: datetime) -> datetime:
        if value.utcoffset() is None:
            raise ValueError("current_datetime must be timezone-aware")
        return value

    def to_prompt_variables(self) -> dict[str, str]:
        """Return the prompt-safe view of this context."""
        return {
            "current_datetime": self.current_datetime.isoformat(timespec="seconds"),
            "current_date": self.current_datetime.date().isoformat(),
            "current_weekday": self.current_datetime.strftime("%A"),
            "timezone": self.timezone,
        }
