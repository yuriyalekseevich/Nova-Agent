"""The detector's contract is mostly about what it refuses to claim.

Anything it returns skips the agent brain entirely, so a pattern that reaches
too far silently disables tool routing for those messages. Each "deferred" test
below guards a category that used to be regex-routed and is now the model's job.
"""

from nova_agent.models.intent import Intent
from nova_agent.models.message import IncomingMessage
from nova_agent.services.intent_detector import IntentDetector


def _detect(detector: IntentDetector, text: str) -> Intent | None:
    return detector.detect_operational(IncomingMessage(user_id=1, chat_id=1, text=text))


def test_detect_greeting_intent() -> None:
    assert _detect(IntentDetector(), " Hello ") is Intent.GREETING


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
        assert _detect(detector, text) is Intent.CREATE_EVENT, text


def test_detect_calendar_intent_for_delete_by_title() -> None:
    detector = IntentDetector()
    phrases = (
        "delete Danylo's Birthday from calendar",
        "cancel my meeting tomorrow",
        "remove the wrong birthday event",
    )
    for text in phrases:
        assert _detect(detector, text) is Intent.CREATE_EVENT, text


def test_calendar_agenda_queries_still_beat_meeting_keywords() -> None:
    detector = IntentDetector()
    phrases = (
        "Do I have meetings tomorrow?",
        "schedule a meeting tomorrow at 15:00",
        "какие у меня встречи завтра",
        "Проверь мой календарь",
    )
    for text in phrases:
        assert _detect(detector, text) is Intent.CREATE_EVENT, text


def test_agenda_followups_route_to_calendar_when_context_exists() -> None:
    detector = IntentDetector(has_calendar_context=lambda user_id, chat_id: True)
    for text in ("remove it", "delete this", "cancel them all", "move it 1 hour later"):
        assert _detect(detector, text) is Intent.CREATE_EVENT, text


def test_agenda_followups_deferred_without_context() -> None:
    detector = IntentDetector(has_calendar_context=lambda user_id, chat_id: False)
    assert _detect(detector, "remove it") is None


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
        assert _detect(detector, text) is Intent.MANAGE_REMINDERS, text


def test_reminders_followups_deferred_without_context() -> None:
    detector = IntentDetector(has_reminders_context=lambda user_id, chat_id: False)
    assert _detect(detector, "delete it") is None


def test_reminders_title_fragment_routes_with_list_context() -> None:
    detector = IntentDetector(has_reminders_context=lambda user_id, chat_id: True)
    assert _detect(detector, "birthday cake") is Intent.MANAGE_REMINDERS


def test_reminders_awaiting_edit_routes_plain_reply() -> None:
    detector = IntentDetector(has_reminders_awaiting=lambda user_id, chat_id: True)
    assert _detect(detector, "tomorrow at 10:00") is Intent.MANAGE_REMINDERS


def test_a_fresh_reminder_list_wins_over_calendar_vocabulary_free_followups() -> None:
    """Both stores can be warm at once; "delete it" belongs to the newer list."""
    detector = IntentDetector(
        has_calendar_context=lambda user_id, chat_id: True,
        has_reminders_context=lambda user_id, chat_id: True,
    )
    assert _detect(detector, "delete it") is Intent.MANAGE_REMINDERS
    # …but an explicit calendar word still goes to the calendar.
    assert _detect(detector, "cancel my meeting tomorrow") is Intent.CREATE_EVENT


def test_spends_are_deferred_to_the_agent() -> None:
    detector = IntentDetector()
    for text in ("I spent 30 euro on fuel", "потратил 23 евро в Studenac"):
        assert _detect(detector, text) is None, text


def test_notes_management_is_deferred_to_the_agent() -> None:
    detector = IntentDetector()
    phrases = (
        "do i have notes about atomic habits book?",
        "remove notes about atomic habits",
        "note that I prefer oat milk",
        "добавь заметку что мне нужно повторить все правила flutter",
    )
    for text in phrases:
        assert _detect(detector, text) is None, text


def test_reminder_creation_and_management_are_deferred_to_the_agent() -> None:
    detector = IntentDetector()
    phrases = (
        "remind me to call Ann",
        "add a todo: buy milk",
        "напомни в субботу повторить flutter",
        "delete reminder buy milk",
        "show my reminders",
        "show overdue reminders",
    )
    for text in phrases:
        assert _detect(detector, text) is None, text


def test_questions_are_deferred_to_the_agent() -> None:
    detector = IntentDetector()
    assert _detect(detector, "How does gravity work?") is None


def test_detect_falls_back_to_chat_for_unclaimed_messages() -> None:
    detector = IntentDetector()
    message = IncomingMessage(user_id=1, chat_id=1, text="I spent 30 euro on fuel")

    assert detector.detect(message) is Intent.CHAT
