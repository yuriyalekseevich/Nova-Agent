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
