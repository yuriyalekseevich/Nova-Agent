from typing import Any

import pytest

from nova_agent.services.notes.apple_notes import (
    AppleNotesService,
    _build_create_note_script,
    _build_delete_note_script,
    _build_find_notes_script,
    _escape_applescript_string,
    _parse_find_output,
)


def test_escape_applescript_string_neutralises_quotes_and_backslashes() -> None:
    assert _escape_applescript_string('Say "hi" \\ path') == 'Say \\"hi\\" \\\\ path'


def test_build_create_note_script_embeds_escaped_properties() -> None:
    script = _build_create_note_script('Ann\'s "Birthday"', 'Line with "quotes"')

    assert 'name:"Ann\'s \\"Birthday\\""' in script
    assert 'body:"Line with \\"quotes\\""' in script
    assert 'tell application "Notes"' in script


@pytest.mark.asyncio
async def test_create_note_rejects_blank_title() -> None:
    service = AppleNotesService()

    assert await service.create_note(title="   ") is False


@pytest.mark.asyncio
async def test_create_note_runs_osascript_and_reports_success(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[list[str]] = []

    class _Completed:
        returncode = 0
        stderr = ""

    def _fake_run(args: list[str], **kwargs: Any) -> _Completed:
        calls.append(args)
        return _Completed()

    monkeypatch.setattr("nova_agent.services.notes.apple_notes.subprocess.run", _fake_run)
    service = AppleNotesService()

    assert await service.create_note(title="Ann's Birthday", body="details") is True
    assert calls[0][:2] == ["osascript", "-e"]
    assert "Ann's Birthday" in calls[0][2]


@pytest.mark.asyncio
async def test_create_note_reports_osascript_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _Completed:
        returncode = 1
        stderr = "execution error"

    monkeypatch.setattr(
        "nova_agent.services.notes.apple_notes.subprocess.run",
        lambda *args, **kwargs: _Completed(),
    )
    service = AppleNotesService()

    assert await service.create_note(title="Ann's Birthday") is False


@pytest.mark.asyncio
async def test_create_note_reports_missing_osascript(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _missing(*args: Any, **kwargs: Any) -> None:
        raise FileNotFoundError("osascript")

    monkeypatch.setattr("nova_agent.services.notes.apple_notes.subprocess.run", _missing)
    service = AppleNotesService()

    assert await service.create_note(title="Ann's Birthday") is False


def test_find_script_searches_name_and_plaintext() -> None:
    script = _build_find_notes_script("Atomic Habits")

    assert 'noteName contains "Atomic Habits"' in script
    assert 'noteBody contains "Atomic Habits"' in script


def test_parse_find_output_reads_id_and_title_lines() -> None:
    matches = _parse_find_output(
        "x-coredata://abc\tStart reading Atomic Habits on Monday\n"
        "x-coredata://def\tOther note\n",
        limit=8,
    )

    assert len(matches) == 2
    assert matches[0].note_id == "x-coredata://abc"
    assert matches[0].title == "Start reading Atomic Habits on Monday"


def test_delete_script_targets_note_id() -> None:
    script = _build_delete_note_script("x-coredata://abc")

    assert 'whose id is "x-coredata://abc"' in script


@pytest.mark.asyncio
async def test_find_notes_parses_osascript_stdout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _Completed:
        returncode = 0
        stderr = ""
        stdout = "note-1\tStart reading Atomic Habits on Monday\n"

    monkeypatch.setattr(
        "nova_agent.services.notes.apple_notes.subprocess.run",
        lambda *args, **kwargs: _Completed(),
    )
    service = AppleNotesService()

    matches = await service.find_notes("Atomic Habits")

    assert len(matches) == 1
    assert matches[0].title == "Start reading Atomic Habits on Monday"


@pytest.mark.asyncio
async def test_delete_note_runs_osascript(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    class _Completed:
        returncode = 0
        stderr = ""
        stdout = ""

    def _fake_run(args: list[str], **kwargs: Any) -> _Completed:
        calls.append(args[2])
        return _Completed()

    monkeypatch.setattr("nova_agent.services.notes.apple_notes.subprocess.run", _fake_run)
    service = AppleNotesService()

    assert await service.delete_note("note-1") is True
    assert 'whose id is "note-1"' in calls[0]
