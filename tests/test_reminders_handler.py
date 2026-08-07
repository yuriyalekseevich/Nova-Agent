from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from nova_agent.config.constants import (
    REMINDERS_ACTION_DELETE_LABEL,
    REMINDERS_ACTION_RENAME_LABEL,
    REMINDERS_ACTION_RESCHEDULE_LABEL,
    REMINDERS_ASK_NEW_DUE_MESSAGE,
    REMINDERS_ASK_NEW_TITLE_MESSAGE,
    REMINDERS_BROWSE_FOOTER,
    REMINDERS_BROWSE_OVERDUE_INTRO,
    REMINDERS_COMPLETED_MESSAGE,
    REMINDERS_CONFIRM_BUTTON_LABEL,
    REMINDERS_DELETE_ALL_CONFIRM_PROMPT,
    REMINDERS_DELETE_CONFIRM_PROMPT,
    REMINDERS_DELETED_ALL_MESSAGE,
    REMINDERS_DELETED_MESSAGE,
    REMINDERS_NONE_FOUND_MESSAGE,
    REMINDERS_PICK_PROMPT,
    REMINDERS_PREVIEW_LIMIT,
    REMINDERS_RESCHEDULED_MESSAGE,
    REMINDERS_SELECT_PROMPT,
    REMINDERS_UPDATED_MESSAGE,
)
from nova_agent.models.callback import CallbackAction, IncomingCallback, parse_callback_data
from nova_agent.models.context import RequestContext
from nova_agent.models.message import IncomingMessage
from nova_agent.services.tasks.handlers import RemindersCallbackHandler, RemindersHandler
from nova_agent.services.tasks.list_memory import LastRemindersStore
from nova_agent.services.tasks.query import parse_reminder_request
from nova_agent.services.tasks.state import PendingReminderActionStore

KYIV = ZoneInfo("Europe/Kyiv")
USER_ID = 42
CHAT_ID = 77


class _StubRemindersService:
    def __init__(self, matches: list[dict[str, str]] | None = None) -> None:
        self._matches = matches or []
        self.list_queries: list[tuple[str | None, datetime | None]] = []
        self.completed: list[str] = []
        self.deleted: list[str] = []
        self.updated: list[tuple[str, str]] = []
        self.rescheduled: list[tuple[str, datetime]] = []

    async def create_reminder(self, title: str, due_date: datetime | None = None) -> bool:
        _ = (title, due_date)
        return True

    async def list_reminders(
        self,
        query: str | None = None,
        *,
        due_before: datetime | None = None,
    ) -> list[dict[str, str]]:
        self.list_queries.append((query, due_before))
        matches = list(self._matches)
        if query is not None:
            needle = query.casefold()
            matches = [m for m in matches if needle in m["name"].casefold()]
        if due_before is not None:
            filtered: list[dict[str, str]] = []
            for item in matches:
                due_raw = (item.get("due") or "").strip()
                if not due_raw:
                    continue
                due = datetime.fromisoformat(due_raw)
                if due.tzinfo is None:
                    due = due.replace(tzinfo=due_before.tzinfo)
                if due < due_before:
                    filtered.append(item)
            matches = filtered
        return matches

    async def complete_reminder(self, reminder_id: str) -> bool:
        self.completed.append(reminder_id)
        return True

    async def delete_reminder(self, reminder_id: str) -> bool:
        self.deleted.append(reminder_id)
        return True

    async def update_reminder(self, reminder_id: str, new_title: str) -> bool:
        self.updated.append((reminder_id, new_title))
        return True

    async def update_reminder_due(self, reminder_id: str, due_date: datetime) -> bool:
        self.rescheduled.append((reminder_id, due_date))
        return True


def _context() -> RequestContext:
    return RequestContext(
        user_id=USER_ID,
        chat_id=CHAT_ID,
        current_datetime=datetime(2026, 7, 31, 20, 50, tzinfo=KYIV),
        timezone="Europe/Kyiv",
    )


def test_parse_reminder_request_delete_complete_update() -> None:
    delete = parse_reminder_request("delete reminder buy milk")
    assert delete is not None
    assert delete.kind == "delete"
    assert delete.query == "buy milk"
    assert delete.apply_all is False

    complete = parse_reminder_request("complete reminder call Ann")
    assert complete is not None
    assert complete.kind == "complete"
    assert "ann" in complete.query.casefold()

    update = parse_reminder_request("rename reminder milk to buy oat milk")
    assert update is not None
    assert update.kind == "update"
    assert update.query == "milk"
    assert update.new_title == "buy oat milk"


def test_parse_reminder_request_english_word_in_title_and_all() -> None:
    request = parse_reminder_request("remove all reminders with english word in the title")
    assert request is not None
    assert request.kind == "delete"
    assert request.query == "english"
    assert request.apply_all is True


def test_parse_reminder_request_past_due_list() -> None:
    request = parse_reminder_request(
        "Do you see any reminders with the date in the past?"
    )
    assert request is not None
    assert request.kind == "list"
    assert request.due_filter == "past"
    assert request.query == ""


def test_parse_reminder_request_ignores_create_phrasing() -> None:
    assert parse_reminder_request("remind me to buy milk") is None
    assert parse_reminder_request("create reminder for groceries") is None


@pytest.mark.asyncio
async def test_single_match_delete_asks_confirmation() -> None:
    service = _StubRemindersService([{"id": "rem-1", "name": "Buy milk"}])
    store = PendingReminderActionStore()
    handler = RemindersHandler(
        reminders_service=service,
        pending_actions=store,
    )

    response = await handler.handle(
        message=IncomingMessage(
            user_id=USER_ID,
            chat_id=CHAT_ID,
            text="delete reminder buy milk",
        ),
        context=_context(),
    )

    assert service.deleted == []
    assert response.text == REMINDERS_DELETE_CONFIRM_PROMPT.format(name="Buy milk")
    assert response.buttons
    assert response.buttons[0].label == REMINDERS_CONFIRM_BUTTON_LABEL
    callback = parse_callback_data(USER_ID, CHAT_ID, response.buttons[0].callback_data)
    confirmed = await RemindersCallbackHandler(
        reminders_service=service,
        pending_actions=store,
    ).handle(
        callback=IncomingCallback(
            user_id=USER_ID,
            chat_id=CHAT_ID,
            action=CallbackAction.REMINDER_CONFIRM,
            token=callback.token,
        ),
        context=_context(),
    )
    assert service.deleted == ["rem-1"]
    assert confirmed.text == REMINDERS_DELETED_MESSAGE.format(name="Buy milk")


@pytest.mark.asyncio
async def test_single_match_completes_and_updates() -> None:
    service = _StubRemindersService([{"id": "rem-1", "name": "Buy milk"}])
    handler = RemindersHandler(
        reminders_service=service,
        pending_actions=PendingReminderActionStore(),
    )

    completed = await handler.handle(
        message=IncomingMessage(
            user_id=USER_ID,
            chat_id=CHAT_ID,
            text="complete reminder milk",
        ),
        context=_context(),
    )
    assert service.completed == ["rem-1"]
    assert completed.text == REMINDERS_COMPLETED_MESSAGE.format(name="Buy milk")

    updated = await handler.handle(
        message=IncomingMessage(
            user_id=USER_ID,
            chat_id=CHAT_ID,
            text="rename reminder milk to buy oat milk",
        ),
        context=_context(),
    )
    assert service.updated == [("rem-1", "buy oat milk")]
    assert updated.text == REMINDERS_UPDATED_MESSAGE.format(
        old_name="Buy milk",
        new_name="buy oat milk",
    )


@pytest.mark.asyncio
async def test_multiple_matches_offer_selection_then_confirm_delete() -> None:
    service = _StubRemindersService(
        [
            {"id": "rem-1", "name": "Buy milk"},
            {"id": "rem-2", "name": "Buy oat milk"},
        ]
    )
    store = PendingReminderActionStore()
    handler = RemindersHandler(reminders_service=service, pending_actions=store)

    response = await handler.handle(
        message=IncomingMessage(
            user_id=USER_ID,
            chat_id=CHAT_ID,
            text="delete reminder milk",
        ),
        context=_context(),
    )

    assert service.deleted == []
    assert REMINDERS_SELECT_PROMPT.format(action="delete") == response.text
    assert response.buttons
    assert "Buy milk" in response.buttons[0].label
    callback = parse_callback_data(USER_ID, CHAT_ID, response.buttons[0].callback_data)
    assert callback.action is CallbackAction.REMINDER_SELECT

    callback_handler = RemindersCallbackHandler(
        reminders_service=service,
        pending_actions=store,
    )
    confirm_prompt = await callback_handler.handle(
        callback=IncomingCallback(
            user_id=USER_ID,
            chat_id=CHAT_ID,
            action=CallbackAction.REMINDER_SELECT,
            token=callback.token,
            option=0,
        ),
        context=_context(),
    )
    assert service.deleted == []
    assert confirm_prompt.text == REMINDERS_DELETE_CONFIRM_PROMPT.format(name="Buy milk")
    confirm_cb = parse_callback_data(USER_ID, CHAT_ID, confirm_prompt.buttons[0].callback_data)
    confirmed = await callback_handler.handle(
        callback=IncomingCallback(
            user_id=USER_ID,
            chat_id=CHAT_ID,
            action=CallbackAction.REMINDER_CONFIRM,
            token=confirm_cb.token,
        ),
        context=_context(),
    )
    assert service.deleted == ["rem-1"]
    assert confirmed.text == REMINDERS_DELETED_MESSAGE.format(name="Buy milk")


@pytest.mark.asyncio
async def test_zero_matches_informs_user() -> None:
    handler = RemindersHandler(
        reminders_service=_StubRemindersService([]),
        pending_actions=PendingReminderActionStore(),
    )

    response = await handler.handle(
        message=IncomingMessage(
            user_id=USER_ID,
            chat_id=CHAT_ID,
            text="delete reminder unicorn",
        ),
        context=_context(),
    )

    assert response.text == REMINDERS_NONE_FOUND_MESSAGE.format(query="unicorn")


@pytest.mark.asyncio
async def test_remove_all_english_word_in_title_offers_bulk_delete() -> None:
    service = _StubRemindersService(
        [
            {"id": "rem-1", "name": "English 15.30"},
            {"id": "rem-2", "name": "English"},
            {"id": "rem-3", "name": "Встреча с подругой Иры"},
            {"id": "rem-4", "name": "Go to market, buy flowers at 9:00 AM"},
        ]
    )
    store = PendingReminderActionStore()
    handler = RemindersHandler(reminders_service=service, pending_actions=store)

    response = await handler.handle(
        message=IncomingMessage(
            user_id=USER_ID,
            chat_id=CHAT_ID,
            text="remove all reminders with english word in the title",
        ),
        context=_context(),
    )

    assert service.list_queries == [("english", None)]
    assert "English 15.30" in response.text
    assert "English" in response.text
    assert "Встреча с подругой Иры" not in response.text
    assert "Go to market" not in response.text
    assert REMINDERS_DELETE_ALL_CONFIRM_PROMPT.format(
        count=2,
        list="• English 15.30\n• English",
    ) == response.text
    assert response.buttons
    assert response.buttons[0].label == REMINDERS_CONFIRM_BUTTON_LABEL

    callback = parse_callback_data(USER_ID, CHAT_ID, response.buttons[0].callback_data)
    assert callback.action is CallbackAction.REMINDER_CONFIRM

    confirmed = await RemindersCallbackHandler(
        reminders_service=service,
        pending_actions=store,
    ).handle(
        callback=IncomingCallback(
            user_id=USER_ID,
            chat_id=CHAT_ID,
            action=CallbackAction.REMINDER_CONFIRM,
            token=callback.token,
        ),
        context=_context(),
    )
    assert service.deleted == ["rem-1", "rem-2"]
    assert confirmed.text == REMINDERS_DELETED_ALL_MESSAGE.format(count=2)


@pytest.mark.asyncio
async def test_list_past_due_shows_preview_and_action_menu() -> None:
    service = _StubRemindersService(
        [
            {
                "id": "rem-1",
                "name": "English 15.30",
                "due": "2024-06-14T14:00:00",
            },
            {
                "id": "rem-2",
                "name": "Go to market, buy flowers at 9:00 AM",
                "due": "2026-08-09T09:00:00",
            },
            {
                "id": "rem-3",
                "name": "No date",
                "due": "",
            },
        ]
    )
    memory = LastRemindersStore()
    store = PendingReminderActionStore()
    handler = RemindersHandler(
        reminders_service=service,
        pending_actions=store,
        list_memory=memory,
    )

    response = await handler.handle(
        message=IncomingMessage(
            user_id=USER_ID,
            chat_id=CHAT_ID,
            text="Do you see any reminders with the date in the past?",
        ),
        context=_context(),
    )

    assert service.list_queries[0][0] is None
    assert service.list_queries[0][1] == datetime(2026, 7, 31, 20, 50, tzinfo=KYIV)
    assert REMINDERS_BROWSE_OVERDUE_INTRO.format(total=1, shown=1, s="") in response.text
    assert "English 15.30" in response.text
    assert "Go to market" not in response.text
    assert "No date" not in response.text
    assert REMINDERS_PICK_PROMPT.format(name="English 15.30") in response.text
    assert [button.label for button in response.buttons[:3]] == [
        REMINDERS_ACTION_DELETE_LABEL,
        REMINDERS_ACTION_RENAME_LABEL,
        REMINDERS_ACTION_RESCHEDULE_LABEL,
    ]
    assert memory.has_context(USER_ID, CHAT_ID)


@pytest.mark.asyncio
async def test_list_past_due_preview_limits_to_five() -> None:
    matches = [
        {
            "id": f"rem-{index}",
            "name": f"Old task {index}",
            "due": f"2025-0{(index % 9) + 1}-01T10:00:00",
        }
        for index in range(1, 12)
    ]
    service = _StubRemindersService(matches)
    store = PendingReminderActionStore()
    handler = RemindersHandler(
        reminders_service=service,
        pending_actions=store,
        list_memory=LastRemindersStore(),
    )

    response = await handler.handle(
        message=IncomingMessage(
            user_id=USER_ID,
            chat_id=CHAT_ID,
            text="show overdue reminders",
        ),
        context=_context(),
    )

    assert REMINDERS_BROWSE_OVERDUE_INTRO.format(
        total=11,
        shown=REMINDERS_PREVIEW_LIMIT,
        s="s",
    ) in response.text
    assert REMINDERS_BROWSE_FOOTER in response.text
    # Preview buttons + cancel
    assert len(response.buttons) == REMINDERS_PREVIEW_LIMIT + 1
    assert "Old task 1" in response.text
    assert "Old task 11" not in response.text


@pytest.mark.asyncio
async def test_followup_delete_it_uses_listed_reminder() -> None:
    service = _StubRemindersService(
        [
            {
                "id": "rem-1",
                "name": "Встреча с подругой Иры",
                "due": "2025-08-22T00:00:00",
            }
        ]
    )
    memory = LastRemindersStore()
    store = PendingReminderActionStore()
    handler = RemindersHandler(
        reminders_service=service,
        pending_actions=store,
        list_memory=memory,
    )

    listed = await handler.handle(
        message=IncomingMessage(
            user_id=USER_ID,
            chat_id=CHAT_ID,
            text="Do you see any reminders with the date in the past?",
        ),
        context=_context(),
    )
    assert "Встреча с подругой Иры" in listed.text

    followup = await handler.handle(
        message=IncomingMessage(
            user_id=USER_ID,
            chat_id=CHAT_ID,
            text="could you delete it?",
        ),
        context=_context(),
    )
    assert service.deleted == []
    assert followup.text == REMINDERS_DELETE_CONFIRM_PROMPT.format(name="Встреча с подругой Иры")
    assert followup.buttons
    callback = parse_callback_data(USER_ID, CHAT_ID, followup.buttons[0].callback_data)
    assert callback.action is CallbackAction.REMINDER_CONFIRM

    confirmed = await RemindersCallbackHandler(
        reminders_service=service,
        pending_actions=store,
        list_memory=memory,
    ).handle(
        callback=IncomingCallback(
            user_id=USER_ID,
            chat_id=CHAT_ID,
            action=CallbackAction.REMINDER_CONFIRM,
            token=callback.token,
        ),
        context=_context(),
    )
    assert service.deleted == ["rem-1"]
    assert confirmed.text == REMINDERS_DELETED_MESSAGE.format(name="Встреча с подругой Иры")
    assert not memory.has_context(USER_ID, CHAT_ID)


@pytest.mark.asyncio
async def test_followup_title_opens_action_menu() -> None:
    service = _StubRemindersService(
        [
            {
                "id": "rem-1",
                "name": "Встреча с подругой Иры",
                "due": "2025-08-22T00:00:00",
            }
        ]
    )
    memory = LastRemindersStore()
    store = PendingReminderActionStore()
    handler = RemindersHandler(
        reminders_service=service,
        pending_actions=store,
        list_memory=memory,
    )

    await handler.handle(
        message=IncomingMessage(
            user_id=USER_ID,
            chat_id=CHAT_ID,
            text="show overdue reminders",
        ),
        context=_context(),
    )

    followup = await handler.handle(
        message=IncomingMessage(
            user_id=USER_ID,
            chat_id=CHAT_ID,
            text="Встреча с подругой Иры · 22 Aug 2025, 00:00",
        ),
        context=_context(),
    )
    assert REMINDERS_PICK_PROMPT.format(name="Встреча с подругой Иры") in followup.text
    assert followup.buttons[0].label == REMINDERS_ACTION_DELETE_LABEL


@pytest.mark.asyncio
async def test_rename_and_reschedule_from_action_menu() -> None:
    service = _StubRemindersService(
        [
            {
                "id": "rem-1",
                "name": "Встреча с подругой Иры",
                "due": "2025-08-22T00:00:00",
            }
        ]
    )
    memory = LastRemindersStore()
    store = PendingReminderActionStore()
    handler = RemindersHandler(
        reminders_service=service,
        pending_actions=store,
        list_memory=memory,
    )
    callbacks = RemindersCallbackHandler(
        reminders_service=service,
        pending_actions=store,
        list_memory=memory,
    )

    listed = await handler.handle(
        message=IncomingMessage(
            user_id=USER_ID,
            chat_id=CHAT_ID,
            text="show overdue reminders",
        ),
        context=_context(),
    )
    rename_button = next(
        button
        for button in listed.buttons
        if button.label == REMINDERS_ACTION_RENAME_LABEL
    )
    rename_cb = parse_callback_data(USER_ID, CHAT_ID, rename_button.callback_data)
    ask_title = await callbacks.handle(
        callback=IncomingCallback(
            user_id=USER_ID,
            chat_id=CHAT_ID,
            action=CallbackAction.REMINDER_RENAME,
            token=rename_cb.token,
        ),
        context=_context(),
    )
    assert ask_title.text == REMINDERS_ASK_NEW_TITLE_MESSAGE.format(
        name="Встреча с подругой Иры"
    )
    assert store.has_awaiting(USER_ID, CHAT_ID)

    renamed = await handler.handle(
        message=IncomingMessage(
            user_id=USER_ID,
            chat_id=CHAT_ID,
            text="Coffee with Ira's friend",
        ),
        context=_context(),
    )
    assert service.updated == [("rem-1", "Coffee with Ira's friend")]
    assert renamed.text == REMINDERS_UPDATED_MESSAGE.format(
        old_name="Встреча с подругой Иры",
        new_name="Coffee with Ira's friend",
    )
    assert not store.has_awaiting(USER_ID, CHAT_ID)

    # Fresh list → reschedule path
    service._matches[0]["name"] = "Coffee with Ira's friend"
    listed = await handler.handle(
        message=IncomingMessage(
            user_id=USER_ID,
            chat_id=CHAT_ID,
            text="show overdue reminders",
        ),
        context=_context(),
    )
    due_button = next(
        button
        for button in listed.buttons
        if button.label == REMINDERS_ACTION_RESCHEDULE_LABEL
    )
    due_cb = parse_callback_data(USER_ID, CHAT_ID, due_button.callback_data)
    ask_due = await callbacks.handle(
        callback=IncomingCallback(
            user_id=USER_ID,
            chat_id=CHAT_ID,
            action=CallbackAction.REMINDER_RESCHEDULE,
            token=due_cb.token,
        ),
        context=_context(),
    )
    assert ask_due.text == REMINDERS_ASK_NEW_DUE_MESSAGE.format(
        name="Coffee with Ira's friend"
    )

    moved = await handler.handle(
        message=IncomingMessage(
            user_id=USER_ID,
            chat_id=CHAT_ID,
            text="tomorrow at 10:00",
        ),
        context=_context(),
    )
    assert len(service.rescheduled) == 1
    assert service.rescheduled[0][0] == "rem-1"
    assert service.rescheduled[0][1] == datetime(2026, 8, 1, 10, 0, tzinfo=KYIV)
    assert moved.text == REMINDERS_RESCHEDULED_MESSAGE.format(
        name="Coffee with Ira's friend",
        when="1 Aug 2026, 10:00",
    )


@pytest.mark.asyncio
async def test_title_search_followup_finds_reminder_outside_preview() -> None:
    matches = [
        {
            "id": f"rem-{index}",
            "name": f"Old task {index}",
            "due": f"2025-0{(index % 9) + 1}-01T10:00:00",
        }
        for index in range(1, 8)
    ]
    matches.append(
        {
            "id": "rem-hidden",
            "name": "Birthday cake for Ann",
            "due": "2024-01-01T09:00:00",
        }
    )
    service = _StubRemindersService(matches)
    memory = LastRemindersStore()
    handler = RemindersHandler(
        reminders_service=service,
        pending_actions=PendingReminderActionStore(),
        list_memory=memory,
    )

    await handler.handle(
        message=IncomingMessage(
            user_id=USER_ID,
            chat_id=CHAT_ID,
            text="show overdue reminders",
        ),
        context=_context(),
    )

    found = await handler.handle(
        message=IncomingMessage(
            user_id=USER_ID,
            chat_id=CHAT_ID,
            text="birthday cake",
        ),
        context=_context(),
    )
    assert "Birthday cake for Ann" in found.text
    assert REMINDERS_PICK_PROMPT.format(name="Birthday cake for Ann") in found.text
