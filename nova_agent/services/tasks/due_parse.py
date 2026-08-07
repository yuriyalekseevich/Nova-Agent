"""Lightweight relative/absolute due-date parsing for reminder reschedule replies."""

from __future__ import annotations

import calendar
import re
from datetime import datetime, timedelta, tzinfo

_TIME_RE = re.compile(
    r"\b(?:at\s+)?(?P<hour>\d{1,2})(?::(?P<minute>\d{2}))?\s*(?P<ampm>am|pm)?\b",
    re.IGNORECASE,
)
_ISO_RE = re.compile(
    r"\b(?P<year>\d{4})-(?P<month>\d{1,2})-(?P<day>\d{1,2})"
    r"(?:[ T](?P<hour>\d{1,2}):(?P<minute>\d{2}))?\b"
)
_DMY_RE = re.compile(
    r"\b(?P<day>\d{1,2})[./](?P<month>\d{1,2})(?:[./](?P<year>\d{2,4}))?"
    r"(?:[ T](?P<hour>\d{1,2}):(?P<minute>\d{2}))?\b"
)
_IN_DAYS_RE = re.compile(r"\bin\s+(?P<n>\d+)\s+days?\b", re.IGNORECASE)
_WEEKDAY_RE = re.compile(
    r"\b(?:next\s+)?(?P<day>monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b",
    re.IGNORECASE,
)

_WEEKDAYS = {
    "monday": 0,
    "tuesday": 1,
    "wednesday": 2,
    "thursday": 3,
    "friday": 4,
    "saturday": 5,
    "sunday": 6,
}


def parse_reminder_due(text: str, *, now: datetime) -> datetime | None:
    """Parse a free-text due datetime against ``now`` (timezone-aware)."""
    cleaned = " ".join(text.strip().split())
    if not cleaned:
        return None

    hour, minute = _extract_time(cleaned, default_hour=9, default_minute=0)

    iso = _ISO_RE.search(cleaned)
    if iso is not None:
        year = int(iso.group("year"))
        month = int(iso.group("month"))
        day = int(iso.group("day"))
        if iso.group("hour") is not None:
            hour = int(iso.group("hour"))
            minute = int(iso.group("minute"))
        return _safe_dt(year, month, day, hour, minute, now.tzinfo)

    dmy = _DMY_RE.search(cleaned)
    if dmy is not None:
        day = int(dmy.group("day"))
        month = int(dmy.group("month"))
        year_raw = dmy.group("year")
        year = int(year_raw) if year_raw else now.year
        if year < 100:
            year += 2000
        if dmy.group("hour") is not None:
            hour = int(dmy.group("hour"))
            minute = int(dmy.group("minute"))
        candidate = _safe_dt(year, month, day, hour, minute, now.tzinfo)
        if candidate is not None and year_raw is None and candidate < now:
            candidate = _safe_dt(year + 1, month, day, hour, minute, now.tzinfo)
        return candidate

    lowered = cleaned.casefold()
    base_date = now.date()
    if "day after tomorrow" in lowered or "послезавтра" in lowered:
        base_date = (now + timedelta(days=2)).date()
    elif "tomorrow" in lowered or "завтра" in lowered:
        base_date = (now + timedelta(days=1)).date()
    elif "today" in lowered or "сегодня" in lowered:
        base_date = now.date()
    else:
        in_days = _IN_DAYS_RE.search(cleaned)
        if in_days is not None:
            base_date = (now + timedelta(days=int(in_days.group("n")))).date()
        else:
            weekday = _WEEKDAY_RE.search(cleaned)
            if weekday is None:
                # Time-only reply → today, or tomorrow if that time already passed.
                candidate = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
                if candidate <= now:
                    candidate = candidate + timedelta(days=1)
                return candidate
            target = _WEEKDAYS[weekday.group("day").casefold()]
            delta = (target - now.weekday()) % 7
            if delta == 0 and "next" in lowered:
                delta = 7
            if delta == 0:
                # Same weekday without "next": if time already passed, jump a week.
                same_day = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
                delta = 7 if same_day <= now else 0
            base_date = (now + timedelta(days=delta)).date()

    return _safe_dt(base_date.year, base_date.month, base_date.day, hour, minute, now.tzinfo)


def _extract_time(
    text: str,
    *,
    default_hour: int,
    default_minute: int,
) -> tuple[int, int]:
    matched = _TIME_RE.search(text)
    if matched is None:
        return default_hour, default_minute
    hour = int(matched.group("hour"))
    minute = int(matched.group("minute") or "0")
    ampm = (matched.group("ampm") or "").casefold()
    if ampm == "pm" and hour < 12:
        hour += 12
    if ampm == "am" and hour == 12:
        hour = 0
    if not 0 <= hour <= 23 or not 0 <= minute <= 59:
        return default_hour, default_minute
    return hour, minute


def _safe_dt(
    year: int,
    month: int,
    day: int,
    hour: int,
    minute: int,
    tz: tzinfo | None,
) -> datetime | None:
    try:
        if month == 2 and day == 29 and not calendar.isleap(year):
            return None
        return datetime(year, month, day, hour, minute, tzinfo=tz)
    except ValueError:
        return None
