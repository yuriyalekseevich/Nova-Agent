import re
from datetime import datetime, tzinfo
from typing import Protocol, runtime_checkable


@runtime_checkable
class BaseTasksService(Protocol):
    """Capability for persisting a captured task to a cloud task list."""

    async def create_task(self, title: str, due_date: datetime | None = None) -> bool:
        """Create a task. Returns ``True`` on success, ``False`` on failure."""
        ...


@runtime_checkable
class RemindersService(Protocol):
    """Capability for creating, listing and mutating reminders."""

    async def create_reminder(self, title: str, due_date: datetime | None = None) -> bool:
        """Create a reminder. Returns ``True`` on success, ``False`` on failure."""
        ...

    async def list_reminders(
        self,
        query: str | None = None,
        *,
        due_before: datetime | None = None,
    ) -> list[dict[str, str]]:
        """Return incomplete reminders, optionally filtered by name and/or due date."""
        ...

    async def complete_reminder(self, reminder_id: str) -> bool:
        """Mark one reminder completed by id."""
        ...

    async def delete_reminder(self, reminder_id: str) -> bool:
        """Delete one reminder by id."""
        ...

    async def update_reminder(self, reminder_id: str, new_title: str) -> bool:
        """Rename one reminder by id."""
        ...

    async def update_reminder_due(self, reminder_id: str, due_date: datetime) -> bool:
        """Set due/remind-me date for one reminder by id."""
        ...


# Backends report due dates as a loose "2025-8-22T0:0:00" stamp: single-digit
# months and hours are normal, so this is not an ISO-8601 parse.
_DUE_STAMP_RE = re.compile(
    r"^(?P<year>\d{4})-(?P<month>\d{1,2})-(?P<day>\d{1,2})"
    r"[T ](?P<hour>\d{1,2}):(?P<minute>\d{1,2})(?::(?P<second>\d{1,2}))?$"
)


def format_reminder_due(value: str, *, tz: tzinfo | None = None) -> str:
    """Turn a backend due stamp into a short human-readable label."""
    parsed = parse_due_stamp(value, fallback_tz=tz)
    if parsed is None:
        return value.strip()
    local = parsed.astimezone(tz) if tz is not None and parsed.tzinfo is not None else parsed
    return f"{local.day} {local.strftime('%b %Y, %H:%M')}"


def parse_due_stamp(value: str, *, fallback_tz: tzinfo | None) -> datetime | None:
    """Read a due stamp, or ``None`` when it is blank or malformed."""
    text = value.strip()
    if not text:
        return None
    matched = _DUE_STAMP_RE.fullmatch(text)
    if matched is None:
        return None
    try:
        parsed = datetime(
            int(matched.group("year")),
            int(matched.group("month")),
            int(matched.group("day")),
            int(matched.group("hour")),
            int(matched.group("minute")),
            int(matched.group("second") or "0"),
        )
    except ValueError:
        return None
    if fallback_tz is not None:
        return parsed.replace(tzinfo=fallback_tz)
    return parsed
