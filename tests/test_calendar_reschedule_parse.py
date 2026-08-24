from datetime import datetime
from zoneinfo import ZoneInfo

from nova_agent.services.calendar.reschedule_parse import (
    looks_like_agenda_reschedule,
    parse_reschedule_target,
)

KYIV = ZoneInfo("Europe/Kyiv")
EVENT_START = datetime(2026, 8, 18, 12, 0, tzinfo=KYIV)


def test_looks_like_reschedule_for_move_verbs() -> None:
    assert looks_like_agenda_reschedule("move it to 9 am")
    assert looks_like_agenda_reschedule("перенеси на 9 утра")
    assert looks_like_agenda_reschedule("на 9")


def test_parse_reschedule_target_keeps_event_day() -> None:
    target = parse_reschedule_target(
        "move it to 9 am",
        event_start=EVENT_START,
        tzinfo=KYIV,
    )
    assert target == datetime(2026, 8, 18, 9, 0, tzinfo=KYIV)


def test_parse_reschedule_target_from_russian_phrase() -> None:
    target = parse_reschedule_target(
        "перенеси на 9",
        event_start=EVENT_START,
        tzinfo=KYIV,
    )
    assert target == datetime(2026, 8, 18, 9, 0, tzinfo=KYIV)
