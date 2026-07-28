import re

from nova_agent.models.intent import Intent
from nova_agent.models.message import IncomingMessage


class IntentDetector:
    _expense_pattern = re.compile(r"\b(spent|expense|cost|paid)\b", re.IGNORECASE)
    _task_pattern = re.compile(r"\b(task|todo|remind)\b", re.IGNORECASE)
    _event_pattern = re.compile(r"\b(meeting|event|calendar|schedule)\b", re.IGNORECASE)

    def detect(self, message: IncomingMessage) -> Intent:
        text = message.text.strip()
        if self._expense_pattern.search(text):
            return Intent.CREATE_EXPENSE
        if self._task_pattern.search(text):
            return Intent.CREATE_TASK
        if self._event_pattern.search(text):
            return Intent.CREATE_EVENT
        return Intent.CHAT
