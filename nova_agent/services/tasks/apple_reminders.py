import asyncio
import logging
import re
import subprocess
from datetime import datetime, tzinfo
from typing import Protocol, runtime_checkable

from nova_agent.config.constants import CAPTURE_SUMMARY_MAX_LENGTH, REMINDERS_FETCH_MAX

logger = logging.getLogger(__name__)

DEFAULT_OSASCRIPT_TIMEOUT_SECONDS = 15.0

_LIST_LINE_RE = re.compile(
    r"^ID:\s*(?P<id>.+?)\s*\|\s*NAME:\s*(?P<name>.*?)\s*\|\s*DUE:\s*(?P<due>.*)$",
    re.IGNORECASE,
)
_DUE_STAMP_RE = re.compile(
    r"^(?P<year>\d{4})-(?P<month>\d{1,2})-(?P<day>\d{1,2})"
    r"[T ](?P<hour>\d{1,2}):(?P<minute>\d{1,2})(?::(?P<second>\d{1,2}))?$"
)


@runtime_checkable
class RemindersService(Protocol):
    """Capability for creating, listing and mutating Apple Reminders."""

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


class AppleRemindersService:
    """Talks to the local macOS Reminders app via AppleScript.

    Runs ``osascript`` off the event loop so a hung Reminders prompt cannot
    freeze the bot. Failures are logged and reported as ``False`` / empty lists
    — never raised into chat handlers.
    """

    def __init__(self, timeout_seconds: float = DEFAULT_OSASCRIPT_TIMEOUT_SECONDS) -> None:
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        self._timeout_seconds = timeout_seconds

    async def create_reminder(self, title: str, due_date: datetime | None = None) -> bool:
        normalized_title = title.strip()
        if not normalized_title:
            logger.warning("apple_reminders_create_rejected empty_title")
            return False
        if due_date is not None and due_date.utcoffset() is None:
            logger.warning("apple_reminders_create_rejected naive_due_date")
            return False

        script = _build_create_reminder_script(normalized_title, due_date)
        logger.info("apple_reminders_create_started has_due=%s", due_date is not None)
        completed = await self._run_osascript(script)
        if completed is None or completed.returncode != 0:
            self._log_failure("apple_reminders_create_failed", completed)
            return False

        logger.info("apple_reminders_create_finished")
        return True

    async def list_reminders(
        self,
        query: str | None = None,
        *,
        due_before: datetime | None = None,
    ) -> list[dict[str, str]]:
        normalized_query = query.strip() if query is not None else None
        if normalized_query is not None and not normalized_query:
            logger.warning("apple_reminders_list_rejected empty_query")
            return []
        if due_before is not None and due_before.utcoffset() is None:
            logger.warning("apple_reminders_list_rejected naive_due_before")
            return []

        # Always list incomplete reminders, then filter in Python.
        script = _build_list_reminders_script()
        logger.info(
            "apple_reminders_list_started has_query=%s has_due_before=%s",
            normalized_query is not None,
            due_before is not None,
        )
        completed = await self._run_osascript(script)
        if completed is None or completed.returncode != 0:
            self._log_failure("apple_reminders_list_failed", completed)
            return []

        matches = _parse_list_output(completed.stdout or "", limit=REMINDERS_FETCH_MAX)
        if normalized_query is not None:
            needle = normalized_query.casefold()
            matches = [item for item in matches if needle in item["name"].casefold()]
        if due_before is not None:
            matches = [
                item for item in matches if _is_due_before(item.get("due", ""), due_before)
            ]
        matches = _sort_matches(matches, due_before=due_before)[:REMINDERS_FETCH_MAX]
        logger.info("apple_reminders_list_finished count=%s", len(matches))
        return matches

    async def complete_reminder(self, reminder_id: str) -> bool:
        normalized_id = reminder_id.strip()
        if not normalized_id:
            logger.warning("apple_reminders_complete_rejected empty_id")
            return False

        script = _build_complete_reminder_script(normalized_id)
        logger.info("apple_reminders_complete_started")
        completed = await self._run_osascript(script)
        if completed is None or completed.returncode != 0:
            self._log_failure("apple_reminders_complete_failed", completed)
            return False

        logger.info("apple_reminders_complete_finished")
        return True

    async def delete_reminder(self, reminder_id: str) -> bool:
        normalized_id = reminder_id.strip()
        if not normalized_id:
            logger.warning("apple_reminders_delete_rejected empty_id")
            return False

        script = _build_delete_reminder_script(normalized_id)
        logger.info("apple_reminders_delete_started")
        completed = await self._run_osascript(script)
        if completed is None or completed.returncode != 0:
            self._log_failure("apple_reminders_delete_failed", completed)
            return False

        logger.info("apple_reminders_delete_finished")
        return True

    async def update_reminder(self, reminder_id: str, new_title: str) -> bool:
        normalized_id = reminder_id.strip()
        normalized_title = new_title.strip()
        if not normalized_id:
            logger.warning("apple_reminders_update_rejected empty_id")
            return False
        if not normalized_title:
            logger.warning("apple_reminders_update_rejected empty_title")
            return False

        script = _build_update_reminder_script(normalized_id, normalized_title)
        logger.info("apple_reminders_update_started")
        completed = await self._run_osascript(script)
        if completed is None or completed.returncode != 0:
            self._log_failure("apple_reminders_update_failed", completed)
            return False

        logger.info("apple_reminders_update_finished")
        return True

    async def update_reminder_due(self, reminder_id: str, due_date: datetime) -> bool:
        normalized_id = reminder_id.strip()
        if not normalized_id:
            logger.warning("apple_reminders_due_rejected empty_id")
            return False
        if due_date.utcoffset() is None:
            logger.warning("apple_reminders_due_rejected naive_due_date")
            return False

        script = _build_update_due_script(normalized_id, due_date)
        logger.info("apple_reminders_due_started")
        completed = await self._run_osascript(script)
        if completed is None or completed.returncode != 0:
            self._log_failure("apple_reminders_due_failed", completed)
            return False

        logger.info("apple_reminders_due_finished")
        return True

    async def _run_osascript(self, script: str) -> subprocess.CompletedProcess[str] | None:
        try:
            return await asyncio.to_thread(
                subprocess.run,
                ["osascript", "-e", script],
                capture_output=True,
                text=True,
                check=False,
                timeout=self._timeout_seconds,
            )
        except FileNotFoundError:
            logger.exception("apple_reminders_osascript_missing")
            return None
        except subprocess.TimeoutExpired:
            logger.exception("apple_reminders_osascript_timed_out")
            return None
        except OSError:
            logger.exception("apple_reminders_osascript_os_error")
            return None

    def _log_failure(
        self,
        event: str,
        completed: subprocess.CompletedProcess[str] | None,
    ) -> None:
        if completed is None:
            return
        stderr = (completed.stderr or "").strip()
        logger.warning(
            "%s returncode=%s stderr=%s",
            event,
            completed.returncode,
            stderr[:200],
        )


def _build_create_reminder_script(title: str, due_date: datetime | None = None) -> str:
    escaped_title = _escape_applescript_string(title)
    if due_date is None:
        return (
            'tell application "Reminders"\n'
            "    make new reminder with properties "
            f'{{name:"{escaped_title}"}}\n'
            "end tell"
        )

    local = due_date.astimezone(due_date.tzinfo)
    return (
        "set dueDate to current date\n"
        f"set year of dueDate to {local.year}\n"
        f"set month of dueDate to {local.month}\n"
        f"set day of dueDate to {local.day}\n"
        f"set hours of dueDate to {local.hour}\n"
        f"set minutes of dueDate to {local.minute}\n"
        "set seconds of dueDate to 0\n"
        'tell application "Reminders"\n'
        "    make new reminder with properties "
        f'{{name:"{escaped_title}", due date:dueDate, remind me date:dueDate}}\n'
        "end tell"
    )


def _build_list_reminders_script() -> str:
    # Emit stable "ID: … | NAME: … | DUE: …" lines. DUE is blank when unset.
    return (
        'tell application "Reminders"\n'
        '    set output to ""\n'
        "    repeat with r in (reminders whose completed is false)\n"
        '        set dueStamp to ""\n'
        "        try\n"
        "            set d to due date of r\n"
        "            set y to year of d as integer\n"
        "            set m to month of d as integer\n"
        "            set dy to day of d as integer\n"
        "            set h to hours of d as integer\n"
        "            set mi to minutes of d as integer\n"
        '            set dueStamp to (y as text) & "-" & (m as text) & "-" & '
        '(dy as text) & "T" & (h as text) & ":" & (mi as text) & ":00"\n'
        "        end try\n"
        '        set output to output & "ID: " & (id of r as text) '
        '& " | NAME: " & (name of r) & " | DUE: " & dueStamp & linefeed\n'
        "    end repeat\n"
        "    return output\n"
        "end tell"
    )


def _build_complete_reminder_script(reminder_id: str) -> str:
    escaped = _escape_applescript_string(reminder_id)
    return f'tell application "Reminders" to set completed of (reminder id "{escaped}") to true'


def _build_delete_reminder_script(reminder_id: str) -> str:
    escaped = _escape_applescript_string(reminder_id)
    return f'tell application "Reminders" to delete (reminder id "{escaped}")'


def _build_update_reminder_script(reminder_id: str, new_title: str) -> str:
    escaped_id = _escape_applescript_string(reminder_id)
    escaped_title = _escape_applescript_string(new_title)
    return (
        'tell application "Reminders" to set name of '
        f'(reminder id "{escaped_id}") to "{escaped_title}"'
    )


def _build_update_due_script(reminder_id: str, due_date: datetime) -> str:
    escaped_id = _escape_applescript_string(reminder_id)
    local = due_date.astimezone(due_date.tzinfo)
    return (
        "set dueDate to current date\n"
        f"set year of dueDate to {local.year}\n"
        f"set month of dueDate to {local.month}\n"
        f"set day of dueDate to {local.day}\n"
        f"set hours of dueDate to {local.hour}\n"
        f"set minutes of dueDate to {local.minute}\n"
        "set seconds of dueDate to 0\n"
        'tell application "Reminders"\n'
        f'    set r to reminder id "{escaped_id}"\n'
        "    set due date of r to dueDate\n"
        "    set remind me date of r to dueDate\n"
        "end tell"
    )


def _sort_matches(
    matches: list[dict[str, str]],
    *,
    due_before: datetime | None,
) -> list[dict[str, str]]:
    """Latest first: for overdue lists, newest past dates; otherwise named order."""

    def sort_key(item: dict[str, str]) -> tuple[int, float, str]:
        due = _parse_due_stamp(item.get("due", ""), fallback_tz=due_before.tzinfo if due_before else None)
        name = item.get("name", "").casefold()
        if due is None:
            return (1, 0.0, name)
        # Negate timestamp so newer dues come first.
        return (0, -due.timestamp(), name)

    return sorted(matches, key=sort_key)


def _parse_list_output(stdout: str, *, limit: int) -> list[dict[str, str]]:
    matches: list[dict[str, str]] = []
    for raw_line in stdout.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        matched = _LIST_LINE_RE.match(line)
        if matched is not None:
            reminder_id = matched.group("id").strip()
            name = matched.group("name").strip()
            due = matched.group("due").strip()
        else:
            # Fallback for older "ID: … | NAME: …" lines without DUE.
            if "|" not in line or not line.upper().startswith("ID:"):
                continue
            parts = [part.strip() for part in line.split("|")]
            reminder_id = parts[0].replace("ID:", "", 1).strip() if parts else ""
            name = parts[1].replace("NAME:", "", 1).strip() if len(parts) > 1 else ""
            due = parts[2].replace("DUE:", "", 1).strip() if len(parts) > 2 else ""

        if not reminder_id:
            continue
        matches.append(
            {
                "id": reminder_id,
                "name": (name or "Untitled")[:CAPTURE_SUMMARY_MAX_LENGTH],
                "due": due,
            }
        )
        if len(matches) >= limit:
            break
    return matches


def _is_due_before(due_stamp: str, due_before: datetime) -> bool:
    due = _parse_due_stamp(due_stamp, fallback_tz=due_before.tzinfo)
    if due is None:
        return False
    return due < due_before


def format_reminder_due(value: str, *, tz: tzinfo | None = None) -> str:
    """Turn an AppleScript due stamp into a short human-readable label."""
    parsed = _parse_due_stamp(value, fallback_tz=tz)
    if parsed is None:
        return value.strip()
    local = parsed.astimezone(tz) if tz is not None and parsed.tzinfo is not None else parsed
    return f"{local.day} {local.strftime('%b %Y, %H:%M')}"


def _parse_due_stamp(value: str, *, fallback_tz: tzinfo | None) -> datetime | None:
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


def _escape_applescript_string(value: str) -> str:
    """Escape backslashes and quotes so user text cannot break out of the literal."""
    return value.replace("\\", "\\\\").replace('"', '\\"')
