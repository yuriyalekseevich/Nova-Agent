from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from nova_agent.services.tasks.apple_reminders import (
    AppleRemindersService,
    _build_complete_reminder_script,
    _build_create_reminder_script,
    _build_delete_reminder_script,
    _build_list_reminders_script,
    _build_update_due_script,
    _build_update_reminder_script,
    _escape_applescript_string,
    _parse_list_output,
    format_reminder_due,
)

KYIV = ZoneInfo("Europe/Kyiv")


def test_escape_applescript_string_neutralises_quotes_and_backslashes() -> None:
    assert _escape_applescript_string('Say "hi" \\ path') == 'Say \\"hi\\" \\\\ path'


def test_build_create_reminder_script_embeds_escaped_name() -> None:
    script = _build_create_reminder_script('Buy "milk"')

    assert 'name:"Buy \\"milk\\""' in script
    assert 'tell application "Reminders"' in script
    assert "due date" not in script


def test_build_create_reminder_script_sets_due_and_remind_me_date() -> None:
    due = datetime(2026, 8, 9, 9, 0, tzinfo=KYIV)
    script = _build_create_reminder_script("Buy flowers", due)

    assert "set year of dueDate to 2026" in script
    assert "set month of dueDate to 8" in script
    assert "set day of dueDate to 9" in script
    assert "set hours of dueDate to 9" in script
    assert "due date:dueDate, remind me date:dueDate" in script


def test_list_script_emits_id_name_and_due() -> None:
    script = _build_list_reminders_script()

    assert "ID: " in script
    assert " | NAME: " in script
    assert " | DUE: " in script
    assert "due date of r" in script
    assert "completed is false" in script
    assert "name of r contains" not in script


def test_parse_list_output_reads_id_name_due() -> None:
    matches = _parse_list_output(
        "ID: rem-1 | NAME: English 15.30 | DUE: 2024-6-14T14:0:00\n"
        "ID: rem-2 | NAME: Buy milk | DUE: \n",
        limit=8,
    )

    assert matches == [
        {"id": "rem-1", "name": "English 15.30", "due": "2024-6-14T14:0:00"},
        {"id": "rem-2", "name": "Buy milk", "due": ""},
    ]


def test_mutate_scripts_target_reminder_id() -> None:
    assert 'reminder id "rem-1"' in _build_complete_reminder_script("rem-1")
    assert 'reminder id "rem-1"' in _build_delete_reminder_script("rem-1")
    assert 'reminder id "rem-1"' in _build_update_reminder_script("rem-1", "New title")
    assert 'to "New title"' in _build_update_reminder_script("rem-1", "New title")


@pytest.mark.asyncio
async def test_list_reminders_filters_by_name_and_past_due(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _Completed:
        returncode = 0
        stderr = ""
        stdout = (
            "ID: rem-1 | NAME: English 15.30 | DUE: 2024-6-14T14:0:00\n"
            "ID: rem-2 | NAME: English | DUE: 2024-6-13T13:0:00\n"
            "ID: rem-3 | NAME: Future English | DUE: 2026-8-10T9:0:00\n"
            "ID: rem-4 | NAME: No date | DUE: \n"
        )

    monkeypatch.setattr(
        "nova_agent.services.tasks.apple_reminders.subprocess.run",
        lambda *args, **kwargs: _Completed(),
    )
    service = AppleRemindersService()
    now = datetime(2026, 8, 7, 16, 0, tzinfo=KYIV)

    by_name = await service.list_reminders("english")
    # Newest due first.
    assert [item["id"] for item in by_name] == ["rem-3", "rem-1", "rem-2"]

    overdue = await service.list_reminders(due_before=now)
    assert overdue == [
        {"id": "rem-1", "name": "English 15.30", "due": "2024-6-14T14:0:00"},
        {"id": "rem-2", "name": "English", "due": "2024-6-13T13:0:00"},
    ]


def test_format_reminder_due_is_human_readable() -> None:
    assert format_reminder_due("2025-8-22T0:0:00", tz=KYIV) == "22 Aug 2025, 00:00"


def test_build_update_due_script_sets_date_fields() -> None:
    due = datetime(2026, 8, 10, 15, 30, tzinfo=KYIV)
    script = _build_update_due_script("rem-1", due)
    assert 'reminder id "rem-1"' in script
    assert "set year of dueDate to 2026" in script
    assert "set hours of dueDate to 15" in script
    assert "set minutes of dueDate to 30" in script
    assert "set due date of r to dueDate" in script
    assert "set remind me date of r to dueDate" in script


@pytest.mark.asyncio
async def test_complete_reminder_runs_osascript(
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

    monkeypatch.setattr(
        "nova_agent.services.tasks.apple_reminders.subprocess.run",
        _fake_run,
    )
    service = AppleRemindersService()

    assert await service.complete_reminder("rem-1") is True
    assert 'set completed of (reminder id "rem-1") to true' in calls[0]


@pytest.mark.asyncio
async def test_delete_and_update_report_osascript_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _Completed:
        returncode = 1
        stderr = "execution error"
        stdout = ""

    monkeypatch.setattr(
        "nova_agent.services.tasks.apple_reminders.subprocess.run",
        lambda *args, **kwargs: _Completed(),
    )
    service = AppleRemindersService()

    assert await service.delete_reminder("rem-1") is False
    assert await service.update_reminder("rem-1", "New") is False


@pytest.mark.asyncio
async def test_list_reminders_reports_missing_osascript(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _missing(*args: Any, **kwargs: Any) -> None:
        raise FileNotFoundError("osascript")

    monkeypatch.setattr(
        "nova_agent.services.tasks.apple_reminders.subprocess.run",
        _missing,
    )
    service = AppleRemindersService()

    assert await service.list_reminders("milk") == []
    assert await service.create_reminder("Buy milk") is False
