"""Parse agenda follow-ups that reschedule an event to a new local time."""

from __future__ import annotations

import re
from datetime import datetime, timedelta, tzinfo

from nova_agent.config.constants import CALENDAR_WORKING_HOURS_END, CALENDAR_WORKING_HOURS_START

_RESCHEDULE_VERB_RE = re.compile(
    r"\b(move|reschedule|push|postpone|shift)\b"
    r"|\b(перенес|передвин|сдвин)\w*",
    re.IGNORECASE,
)
_AT_TIME_RE = re.compile(
    r"(?:\b(?:move|reschedule|push|postpone|shift|перенес\w*|передвин\w*|сдвин\w*)\b.{0,40})?"
    r"(?:\b(?:to|at|@|на|в|к)\s+)?"
    r"(?P<hour>\d{1,2})(?::(?P<minute>\d{2}))?\s*(?P<ampm>am|pm|a\.m\.|p\.m\.|утра|вечера|дня)?"
    r"(?:\s*(?:час|hours?))?\b",
    re.IGNORECASE,
)
_BARE_TIME_RE = re.compile(
    r"\b(?P<hour>\d{1,2}):(?P<minute>\d{2})\b",
)


def looks_like_agenda_reschedule(text: str) -> bool:
    """True when the user is trying to move an event already shown in agenda."""
    cleaned = " ".join(text.strip().split())
    if not cleaned:
        return False
    if _RESCHEDULE_VERB_RE.search(cleaned):
        return True
    lowered = cleaned.casefold()
    if any(marker in lowered for marker in ("it", "this", "that", "это", "его", "её")):
        return _AT_TIME_RE.search(cleaned) is not None or _BARE_TIME_RE.search(cleaned) is not None
    return _AT_TIME_RE.search(cleaned) is not None


def parse_reschedule_target(
    text: str,
    *,
    event_start: datetime,
    tzinfo: tzinfo,
) -> datetime | None:
    """Resolve a new start time, defaulting to the event's local calendar day."""
    cleaned = " ".join(text.strip().split())
    if not cleaned:
        return None

    local_event = event_start.astimezone(tzinfo)
    base_date = local_event.date()

    bare = _BARE_TIME_RE.search(cleaned)
    if bare is not None:
        hour = int(bare.group("hour"))
        minute = int(bare.group("minute"))
        return _local_datetime(base_date, hour, minute, tzinfo)

    match = _AT_TIME_RE.search(cleaned)
    if match is None:
        return None

    hour = int(match.group("hour"))
    minute = int(match.group("minute") or 0)
    ampm = (match.group("ampm") or "").casefold()
    if ampm in {"pm", "p.m.", "вечера", "дня"} and hour < 12:
        hour += 12
    if ampm in {"am", "a.m.", "утра"} and hour == 12:
        hour = 0
    if ampm == "" and hour <= CALENDAR_WORKING_HOURS_END and hour >= CALENDAR_WORKING_HOURS_START - 1:
        # Spoken "на 9" without am/pm → morning working hours.
        pass
    elif ampm == "" and hour < 8:
        # Very small numbers without marker are still treated as morning hours.
        pass

    candidate = _local_datetime(base_date, hour, minute, tzinfo)
    if candidate is None:
        return None

    if "tomorrow" in cleaned.casefold() or "завтра" in cleaned.casefold():
        candidate = candidate + timedelta(days=1)
    return candidate


def _local_datetime(day, hour: int, minute: int, tzinfo: tzinfo) -> datetime | None:
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=tzinfo)
