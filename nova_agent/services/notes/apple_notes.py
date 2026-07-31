import asyncio
import logging
import subprocess
from typing import Protocol, runtime_checkable

from nova_agent.config.constants import CAPTURE_SUMMARY_MAX_LENGTH, NOTES_SEARCH_MAX_RESULTS
from nova_agent.models.notes import NoteMatch

logger = logging.getLogger(__name__)

DEFAULT_OSASCRIPT_TIMEOUT_SECONDS = 15.0


@runtime_checkable
class NotesService(Protocol):
    """Capability for creating, finding and deleting notes."""

    async def create_note(self, title: str, body: str = "") -> bool:
        """Create a note. Returns ``True`` on success, ``False`` on failure."""
        ...

    async def find_notes(self, query: str, *, limit: int = NOTES_SEARCH_MAX_RESULTS) -> list[NoteMatch]:
        """Return notes whose title or body contains ``query``."""
        ...

    async def delete_note(self, note_id: str) -> bool:
        """Delete one note by Apple Notes id. Returns ``True`` on success."""
        ...


class AppleNotesService:
    """Talks to the local macOS Apple Notes app via AppleScript.

    Runs ``osascript`` off the event loop so a hung Notes prompt cannot freeze
    the bot. Failures are logged and reported as ``False`` / empty lists — never
    raised into chat handlers.
    """

    def __init__(self, timeout_seconds: float = DEFAULT_OSASCRIPT_TIMEOUT_SECONDS) -> None:
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        self._timeout_seconds = timeout_seconds

    async def create_note(self, title: str, body: str = "") -> bool:
        normalized_title = title.strip()
        if not normalized_title:
            logger.warning("apple_notes_create_rejected empty_title")
            return False

        script = _build_create_note_script(normalized_title, body)
        logger.info("apple_notes_create_started")
        completed = await self._run_osascript(script)
        if completed is None or completed.returncode != 0:
            self._log_failure("apple_notes_create_failed", completed)
            return False

        logger.info("apple_notes_create_finished")
        return True

    async def find_notes(
        self,
        query: str,
        *,
        limit: int = NOTES_SEARCH_MAX_RESULTS,
    ) -> list[NoteMatch]:
        normalized = query.strip()
        if not normalized:
            logger.warning("apple_notes_find_rejected empty_query")
            return []
        if limit <= 0:
            return []

        script = _build_find_notes_script(normalized)
        logger.info("apple_notes_find_started")
        completed = await self._run_osascript(script)
        if completed is None or completed.returncode != 0:
            self._log_failure("apple_notes_find_failed", completed)
            return []

        matches = _parse_find_output(completed.stdout or "", limit=limit)
        logger.info("apple_notes_find_finished count=%s", len(matches))
        return matches

    async def delete_note(self, note_id: str) -> bool:
        normalized_id = note_id.strip()
        if not normalized_id:
            logger.warning("apple_notes_delete_rejected empty_id")
            return False

        script = _build_delete_note_script(normalized_id)
        logger.info("apple_notes_delete_started")
        completed = await self._run_osascript(script)
        if completed is None or completed.returncode != 0:
            self._log_failure("apple_notes_delete_failed", completed)
            return False

        logger.info("apple_notes_delete_finished")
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
            logger.exception("apple_notes_osascript_missing")
            return None
        except subprocess.TimeoutExpired:
            logger.exception("apple_notes_osascript_timed_out")
            return None
        except OSError:
            logger.exception("apple_notes_osascript_os_error")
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


def _build_create_note_script(title: str, body: str) -> str:
    escaped_title = _escape_applescript_string(title)
    escaped_body = _escape_applescript_string(body)
    return (
        'tell application "Notes"\n'
        "    tell default account\n"
        "        make new note with properties "
        f'{{name:"{escaped_title}", body:"{escaped_body}"}}\n'
        "    end tell\n"
        "end tell"
    )


def _build_find_notes_script(query: str) -> str:
    escaped = _escape_applescript_string(query)
    # Emit "id<TAB>title" lines. plaintext covers body without HTML tags.
    return (
        'tell application "Notes"\n'
        '    set output to ""\n'
        "    tell default account\n"
        "        repeat with n in notes\n"
        "            set noteName to name of n\n"
        '            set noteBody to ""\n'
        "            try\n"
        "                set noteBody to plaintext of n\n"
        "            end try\n"
        f'            if (noteName contains "{escaped}") or '
        f'(noteBody contains "{escaped}") then\n'
        '                set output to output & (id of n as text) & tab & '
        "noteName & linefeed\n"
        "            end if\n"
        "        end repeat\n"
        "    end tell\n"
        "    return output\n"
        "end tell"
    )


def _build_delete_note_script(note_id: str) -> str:
    escaped = _escape_applescript_string(note_id)
    return (
        'tell application "Notes"\n'
        f'    delete (first note whose id is "{escaped}")\n'
        "end tell"
    )


def _parse_find_output(stdout: str, *, limit: int) -> list[NoteMatch]:
    matches: list[NoteMatch] = []
    for raw_line in stdout.splitlines():
        line = raw_line.strip()
        if not line or "\t" not in line:
            continue
        note_id, title = line.split("\t", 1)
        note_id = note_id.strip()
        title = title.strip() or "Untitled"
        if not note_id:
            continue
        matches.append(
            NoteMatch(
                note_id=note_id,
                title=title[:CAPTURE_SUMMARY_MAX_LENGTH],
            )
        )
        if len(matches) >= limit:
            break
    return matches


def _escape_applescript_string(value: str) -> str:
    """Escape backslashes and quotes so user text cannot break out of the literal."""
    return value.replace("\\", "\\\\").replace('"', '\\"')
