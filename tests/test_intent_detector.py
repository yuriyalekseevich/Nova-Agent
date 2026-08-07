from nova_agent.models.intent import Intent
from nova_agent.models.message import IncomingMessage
from nova_agent.services.intent_detector import IntentDetector


def test_detect_expense_intent() -> None:
    detector = IntentDetector()
    message = IncomingMessage(user_id=1, chat_id=1, text="I spent 30 euro on fuel")
    assert detector.detect(message) == Intent.CREATE_EXPENSE


def test_detect_greeting_intent() -> None:
    detector = IntentDetector()
    message = IncomingMessage(user_id=1, chat_id=1, text=" Hello ")
    assert detector.detect(message) == Intent.GREETING


def test_detect_chat_intent() -> None:
    detector = IntentDetector()
    message = IncomingMessage(user_id=1, chat_id=1, text="Hello, how does gravity work?")
    assert detector.detect(message) == Intent.CHAT


def test_detect_calendar_intent_for_agenda_queries() -> None:
    detector = IntentDetector()
    phrases = (
        "Do I have meetings tomorrow?",
        "What's on my agenda tomorrow?",
        "Any upcoming appointments this week?",
        "Show my schedule for Friday",
        "could you show me the nearest empty slots to book new meeting",
        "am I free tomorrow afternoon?",
    )
    for text in phrases:
        message = IncomingMessage(user_id=1, chat_id=1, text=text)
        assert detector.detect(message) == Intent.CREATE_EVENT, text


def test_detect_capture_intent_for_remember_phrases() -> None:
    detector = IntentDetector()
    phrases = (
        "remember Ann's birthday Jan 31",
        "save this: project kickoff notes",
        "note that I prefer oat milk",
        "note this password hint",
        "don't forget the dry cleaning",
        "dont forget dentist next week",
    )
    for text in phrases:
        message = IncomingMessage(user_id=1, chat_id=1, text=text)
        assert detector.detect(message) == Intent.CAPTURE, text


def test_task_and_reminder_phrases_route_to_capture() -> None:
    detector = IntentDetector()
    phrases = (
        "remind me to call Ann",
        "lets add task - on monday we should be at hospital at 8 am",
        "i need a reminder to buy flowers for wife",
        "create reminder for me",
        "add new note to buy flowers for wife",
        "create a note about dry cleaning",
        "add a todo: buy milk",
    )
    for text in phrases:
        message = IncomingMessage(user_id=1, chat_id=1, text=text)
        assert detector.detect(message) == Intent.CAPTURE, text


def test_detect_calendar_intent_for_delete_by_title() -> None:
    detector = IntentDetector()
    phrases = (
        "delete Danylo's Birthday from calendar",
        "we need to remove Danylo's birthday from calendar",
        "cancel my meeting tomorrow",
        "I cannot go — cancel standup meeting",
        "remove the wrong birthday event",
    )
    for text in phrases:
        message = IncomingMessage(user_id=1, chat_id=1, text=text)
        assert detector.detect(message) == Intent.CREATE_EVENT, text


def test_agenda_followups_route_to_calendar_when_context_exists() -> None:
    detector = IntentDetector(has_calendar_context=lambda user_id, chat_id: True)
    for text in ("remove it", "delete this", "cancel them all", "move it 1 hour later"):
        message = IncomingMessage(user_id=1, chat_id=1, text=text)
        assert detector.detect(message) == Intent.CREATE_EVENT, text


def test_agenda_followups_stay_chat_without_context() -> None:
    detector = IntentDetector(has_calendar_context=lambda user_id, chat_id: False)
    message = IncomingMessage(user_id=1, chat_id=1, text="remove it")
    assert detector.detect(message) == Intent.CHAT


def test_detect_manage_notes_intent() -> None:
    detector = IntentDetector()
    phrases = (
        "do i have notes about atomic habits book?",
        "show my notes about Atomic Habits",
        "if you see any notes about atomic habits - remove them",
        "remove notes about atomic habits",
    )
    for text in phrases:
        message = IncomingMessage(user_id=1, chat_id=1, text=text)
        assert detector.detect(message) == Intent.MANAGE_NOTES, text


def test_note_that_still_routes_to_capture_not_manage_notes() -> None:
    detector = IntentDetector()
    message = IncomingMessage(
        user_id=1,
        chat_id=1,
        text="note that from Monday I should start reading Atomic Habits",
    )
    assert detector.detect(message) == Intent.CAPTURE


def test_add_note_create_does_not_route_to_manage_notes() -> None:
    detector = IntentDetector()
    message = IncomingMessage(
        user_id=1,
        chat_id=1,
        text="add new note to buy flowers for wife",
    )
    assert detector.detect(message) == Intent.CAPTURE


def test_detect_manage_reminders_intent() -> None:
    detector = IntentDetector()
    phrases = (
        "delete reminder buy milk",
        "complete reminder call Ann",
        "rename reminder milk to buy oat milk",
        "show my reminders",
        "list reminders about milk",
        "Do you see any reminders with the date in the past?",
        "show overdue reminders",
    )
    for text in phrases:
        message = IncomingMessage(user_id=1, chat_id=1, text=text)
        assert detector.detect(message) == Intent.MANAGE_REMINDERS, text


def test_create_reminder_still_routes_to_capture_not_manage() -> None:
    detector = IntentDetector()
    phrases = (
        "remind me to buy milk",
        "create reminder for groceries",
        "i need a reminder to call Ann",
    )
    for text in phrases:
        message = IncomingMessage(user_id=1, chat_id=1, text=text)
        assert detector.detect(message) == Intent.CAPTURE, text


def test_reminders_followups_route_when_list_context_exists() -> None:
    detector = IntentDetector(
        has_reminders_context=lambda user_id, chat_id: True,
        match_reminders_followup=lambda user_id, chat_id, text: "встреча" in text.casefold(),
    )
    phrases = (
        "could you delete it?",
        "delete it",
        "Встреча с подругой Иры · 2025-8-22T0:0:00",
    )
    for text in phrases:
        message = IncomingMessage(user_id=1, chat_id=1, text=text)
        assert detector.detect(message) == Intent.MANAGE_REMINDERS, text


def test_reminders_followups_stay_chat_without_context() -> None:
    detector = IntentDetector(has_reminders_context=lambda user_id, chat_id: False)
    message = IncomingMessage(user_id=1, chat_id=1, text="could you delete it?")
    assert detector.detect(message) == Intent.CHAT


def test_reminders_title_fragment_routes_with_list_context() -> None:
    detector = IntentDetector(has_reminders_context=lambda user_id, chat_id: True)
    message = IncomingMessage(user_id=1, chat_id=1, text="birthday cake")
    assert detector.detect(message) == Intent.MANAGE_REMINDERS


def test_reminders_awaiting_edit_routes_plain_reply() -> None:
    detector = IntentDetector(has_reminders_awaiting=lambda user_id, chat_id: True)
    message = IncomingMessage(user_id=1, chat_id=1, text="tomorrow at 10:00")
    assert detector.detect(message) == Intent.MANAGE_REMINDERS
