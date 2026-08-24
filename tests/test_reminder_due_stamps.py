"""Due stamps arrive loose, and the reminder list is rendered from them.

Backends emit single-digit months and hours ("2025-8-22T0:0:00"), which is not
valid ISO-8601, so this parser exists instead of ``datetime.fromisoformat``. A
stamp it cannot read must still show the user something, never an exception.
"""

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pytest

from nova_agent.services.tasks.base import format_reminder_due, parse_due_stamp

KYIV = ZoneInfo("Europe/Kyiv")


def test_a_loose_stamp_is_rendered_for_a_human() -> None:
    assert format_reminder_due("2025-8-22T0:0:00", tz=KYIV) == "22 Aug 2025, 00:00"


def test_single_digit_fields_and_a_space_separator_are_both_accepted() -> None:
    assert format_reminder_due("2026-1-5 9:07", tz=KYIV) == "5 Jan 2026, 09:07"


def test_seconds_are_optional() -> None:
    assert parse_due_stamp("2026-8-24T14:30", fallback_tz=KYIV) == datetime(
        2026, 8, 24, 14, 30, tzinfo=KYIV
    )


def test_a_naive_stamp_is_stamped_with_the_users_zone_not_utc() -> None:
    """The backend reports wall-clock time, so reading it as UTC shifts the hour."""
    parsed = parse_due_stamp("2026-8-24T14:30:00", fallback_tz=KYIV)

    assert parsed is not None
    assert parsed.tzinfo is KYIV
    assert parsed.astimezone(timezone.utc).hour == 11


def test_an_aware_stamp_is_shown_in_the_users_zone() -> None:
    assert format_reminder_due("2026-8-24T23:30:00", tz=KYIV) == "24 Aug 2026, 23:30"


@pytest.mark.parametrize(
    "stamp",
    ["", "   ", "tomorrow", "2026-13-40T99:99", "2026-02-30T10:00", "2026-8-24"],
)
def test_an_unreadable_stamp_is_passed_through_rather_than_raising(stamp: str) -> None:
    assert parse_due_stamp(stamp, fallback_tz=KYIV) is None
    assert format_reminder_due(stamp, tz=KYIV) == stamp.strip()


def test_formatting_works_without_a_timezone() -> None:
    assert format_reminder_due("2025-8-22T18:05:00") == "22 Aug 2025, 18:05"
