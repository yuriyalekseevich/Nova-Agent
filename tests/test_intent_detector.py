from nova_agent.models.intent import Intent
from nova_agent.models.message import IncomingMessage
from nova_agent.services.intent_detector import IntentDetector


def test_detect_expense_is_deferred_to_content_classifier() -> None:
    detector = IntentDetector()
    message = IncomingMessage(user_id=1, chat_id=1, text="I spent 30 euro on fuel")
    assert detector.detect_operational(message) is None
    assert detector.detect(message) == Intent.CHAT


def test_detect_russian_expense_is_deferred_to_content_classifier() -> None:
    detector = IntentDetector()
    message = IncomingMessage(user_id=1, chat_id=1, text="потратил 23 евро в Studenac")
    assert detector.detect_operational(message) is None


def test_detect_greeting_intent() -> None:
    detector = IntentDetector()
    message = IncomingMessage(user_id=1, chat_id=1, text=" Hello ")
    assert detector.detect_operational(message) == Intent.GREETING


def test_detect_chat_intent_for_questions() -> None:
    detector = IntentDetector()
    message = IncomingMessage(user_id=1, chat_id=1, text="How does gravity work?")
    assert detector.detect_operational(message) == Intent.CHAT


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
        assert detector.detect_operational(message) == Intent.CREATE_EVENT, text


def test_remember_phrases_deferred_to_content_classifier() -> None:
    detector = IntentDetector()
    phrases = (
        "remember Ann's birthday Jan 31",
        "save this: project kickoff notes",
        "note that I prefer oat milk",
        "don't forget the dry cleaning",
    )
    for text in phrases:
        message = IncomingMessage(user_id=1, chat_id=1, text=text)
        assert detector.detect_operational(message) is None, text


def test_task_and_reminder_phrases_route_to_capture() -> None:
    detector = IntentDetector()
    phrases = (
        "remind me to call Ann",
        "i need a reminder to buy flowers for wife",
        "create reminder for me",
        "add a todo: buy milk",
    )
    for text in phrases:
        message = IncomingMessage(user_id=1, chat_id=1, text=text)
        assert detector.detect_operational(message) == Intent.CAPTURE, text


def test_detect_calendar_intent_for_delete_by_title() -> None:
    detector = IntentDetector()
    phrases = (
        "delete Danylo's Birthday from calendar",
        "cancel my meeting tomorrow",
        "remove the wrong birthday event",
    )
    for text in phrases:
        message = IncomingMessage(user_id=1, chat_id=1, text=text)
        assert detector.detect_operational(message) == Intent.CREATE_EVENT, text


def test_agenda_followups_route_to_calendar_when_context_exists() -> None:
    detector = IntentDetector(has_calendar_context=lambda user_id, chat_id: True)
    for text in ("remove it", "delete this", "cancel them all", "move it 1 hour later"):
        message = IncomingMessage(user_id=1, chat_id=1, text=text)
        assert detector.detect_operational(message) == Intent.CREATE_EVENT, text


def test_agenda_followups_deferred_without_context() -> None:
    detector = IntentDetector(has_calendar_context=lambda user_id, chat_id: False)
    message = IncomingMessage(user_id=1, chat_id=1, text="remove it")
    assert detector.detect_operational(message) is None


def test_detect_manage_notes_intent() -> None:
    detector = IntentDetector()
    phrases = (
        "do i have notes about atomic habits book?",
        "remove notes about atomic habits",
    )
    for text in phrases:
        message = IncomingMessage(user_id=1, chat_id=1, text=text)
        assert detector.detect_operational(message) == Intent.MANAGE_NOTES, text


def test_note_phrases_deferred_to_content_classifier() -> None:
    detector = IntentDetector()
    message = IncomingMessage(
        user_id=1,
        chat_id=1,
        text="note that from Monday I should start reading Atomic Habits",
    )
    assert detector.detect_operational(message) is None


def test_add_note_create_deferred_to_content_classifier() -> None:
    detector = IntentDetector()
    message = IncomingMessage(
        user_id=1,
        chat_id=1,
        text="remember dry cleaning pickup on Friday",
    )
    assert detector.detect_operational(message) is None


def test_detect_manage_reminders_intent() -> None:
    detector = IntentDetector()
    phrases = (
        "delete reminder buy milk",
        "show my reminders",
        "show overdue reminders",
    )
    for text in phrases:
        message = IncomingMessage(user_id=1, chat_id=1, text=text)
        assert detector.detect_operational(message) == Intent.MANAGE_REMINDERS, text


def test_spoken_reminder_phrases_still_route_to_capture() -> None:
    detector = IntentDetector()
    phrases = (
        "i need a reminder to review the Flutter course next Saturday",
        "напомни в субботу повторить flutter",
        "не забудь про встречу в понедельник",
    )
    for text in phrases:
        message = IncomingMessage(user_id=1, chat_id=1, text=text)
        assert detector.detect_operational(message) == Intent.CAPTURE, text


def test_spoken_note_phrases_deferred_to_classifier() -> None:
    detector = IntentDetector()
    phrases = (
        "add note that i need to repeat all flutter rules",
        "добавь заметку что мне нужно повторить все правила flutter",
        "запиши что надо купить мяч",
    )
    for text in phrases:
        message = IncomingMessage(user_id=1, chat_id=1, text=text)
        assert detector.detect_operational(message) is None, text


def test_calendar_agenda_queries_still_beat_meeting_keywords() -> None:
    detector = IntentDetector()
    phrases = (
        "Do I have meetings tomorrow?",
        "schedule a meeting tomorrow at 15:00",
        "какие у меня встречи завтра",
        "Проверь мой календарь",
    )
    for text in phrases:
        message = IncomingMessage(user_id=1, chat_id=1, text=text)
        assert detector.detect_operational(message) == Intent.CREATE_EVENT, text


def test_create_reminder_still_routes_to_capture_not_manage() -> None:
    detector = IntentDetector()
    phrases = (
        "remind me to buy milk",
        "create reminder for groceries",
        "i need a reminder to call Ann",
    )
    for text in phrases:
        message = IncomingMessage(user_id=1, chat_id=1, text=text)
        assert detector.detect_operational(message) == Intent.CAPTURE, text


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
        assert detector.detect_operational(message) == Intent.MANAGE_REMINDERS, text


def test_reminders_followups_deferred_without_context() -> None:
    detector = IntentDetector(has_reminders_context=lambda user_id, chat_id: False)
    message = IncomingMessage(user_id=1, chat_id=1, text="delete it")
    assert detector.detect_operational(message) is None


def test_reminders_title_fragment_routes_with_list_context() -> None:
    detector = IntentDetector(has_reminders_context=lambda user_id, chat_id: True)
    message = IncomingMessage(user_id=1, chat_id=1, text="birthday cake")
    assert detector.detect_operational(message) == Intent.MANAGE_REMINDERS


def test_reminders_awaiting_edit_routes_plain_reply() -> None:
    detector = IntentDetector(has_reminders_awaiting=lambda user_id, chat_id: True)
    message = IncomingMessage(user_id=1, chat_id=1, text="tomorrow at 10:00")
    assert detector.detect_operational(message) == Intent.MANAGE_REMINDERS
