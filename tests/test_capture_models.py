from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError

from nova_agent.models.capture import CaptureCategory, CaptureDraft, PendingCapture

KYIV = ZoneInfo("Europe/Kyiv")


def test_capture_draft_is_frozen() -> None:
    draft = CaptureDraft(
        summary="Ann's Birthday",
        extracted_date=datetime(2027, 1, 31, tzinfo=KYIV),
        suggested_category=CaptureCategory.NOTE,
        confirmation_text="Save note: Ann's Birthday?",
    )

    with pytest.raises(ValidationError):
        draft.summary = "Other"  # type: ignore[misc]


def test_capture_draft_rejects_naive_extracted_date() -> None:
    with pytest.raises(ValidationError):
        CaptureDraft(
            summary="Ann's Birthday",
            extracted_date=datetime(2027, 1, 31),
            confirmation_text="Save it?",
        )


def test_capture_draft_allows_missing_date() -> None:
    draft = CaptureDraft(
        summary="Buy milk",
        confirmation_text="Save note: Buy milk?",
    )

    assert draft.extracted_date is None
    assert draft.suggested_category is CaptureCategory.AMBIGUOUS


def test_pending_capture_owner_and_expiry() -> None:
    pending = PendingCapture(
        token="v9BQUbyBsKcuCUvKGan1uQ",
        user_id=42,
        chat_id=77,
        draft=CaptureDraft(
            summary="Ann's Birthday",
            confirmation_text="Save note: Ann's Birthday?",
        ),
        expires_at=datetime(2026, 7, 31, 12, 0, tzinfo=timezone.utc),
    )

    assert pending.belongs_to(42, 77)
    assert not pending.belongs_to(99, 77)
    assert pending.is_expired(datetime(2026, 7, 31, 12, 0, tzinfo=timezone.utc))
    assert not pending.is_expired(datetime(2026, 7, 31, 11, 59, tzinfo=timezone.utc))
