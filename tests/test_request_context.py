from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError

from nova_agent.models.context import RequestContext


KYIV_AFTERNOON = datetime(2026, 7, 30, 15, 30, tzinfo=ZoneInfo("Europe/Kyiv"))


def _build_context(
    current_datetime: datetime = KYIV_AFTERNOON,
    metadata: dict[str, str] | None = None,
) -> RequestContext:
    return RequestContext(
        user_id=42,
        chat_id=77,
        current_datetime=current_datetime,
        timezone="Europe/Kyiv",
        metadata=metadata or {},
    )


def test_naive_datetime_is_rejected() -> None:
    with pytest.raises(ValidationError):
        _build_context(current_datetime=datetime(2026, 7, 30, 15, 30))


def test_timezone_aware_datetime_is_accepted() -> None:
    context = _build_context(current_datetime=datetime(2026, 7, 30, 13, 30, tzinfo=timezone.utc))
    assert context.current_datetime.utcoffset() is not None


def test_prompt_variables_expose_temporal_facts() -> None:
    variables = _build_context().to_prompt_variables()

    assert variables == {
        "current_datetime": "2026-07-30T15:30:00+03:00",
        "current_date": "2026-07-30",
        "current_weekday": "Thursday",
        "timezone": "Europe/Kyiv",
    }


def test_prompt_variables_hide_internal_fields() -> None:
    context = _build_context(metadata={"request_id": "abc123"})

    rendered = " ".join(f"{key}={value}" for key, value in context.to_prompt_variables().items())

    assert "42" not in rendered
    assert "77" not in rendered
    assert "abc123" not in rendered


def test_context_is_immutable() -> None:
    context = _build_context()

    with pytest.raises(ValidationError):
        context.user_id = 1
