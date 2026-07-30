import re

from nova_agent.models.intent import Intent
from nova_agent.models.message import IncomingMessage


class IntentDetector:
    _greetings = frozenset({"hello", "hi"})
    _expense_pattern = re.compile(r"\b(spent|expense|cost|paid)\b", re.IGNORECASE)
    _task_pattern = re.compile(r"\b(task|todo|remind)\b", re.IGNORECASE)
    # Plurals and agenda/appointment wording so "meetings tomorrow" / "my agenda"
    # reach the calendar handler instead of falling through to generic chat.
    _event_pattern = re.compile(
        r"\b(meetings?|events?|calendar|schedules?|agenda|appointments?|upcoming|slots?)\b"
        r"|(\bam i free\b)|(\bfree slots?\b)|(\bempty slots?\b)",
        re.IGNORECASE,
    )

    def detect(self, message: IncomingMessage) -> Intent:
        text = message.text.strip()
        if text.lower() in self._greetings:
            return Intent.GREETING
        if self._expense_pattern.search(text):
            return Intent.CREATE_EXPENSE
        if self._task_pattern.search(text):
            return Intent.CREATE_TASK
        if self._event_pattern.search(text):
            return Intent.CREATE_EVENT
        return Intent.CHAT
