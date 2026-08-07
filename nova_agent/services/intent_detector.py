import re
from collections.abc import Callable

from nova_agent.models.intent import Intent
from nova_agent.models.message import IncomingMessage


class IntentDetector:
    _greetings = frozenset({"hello", "hi"})
    _expense_pattern = re.compile(r"\b(spent|expense|cost|paid)\b", re.IGNORECASE)
    # Universal capture / triage: create note/task/reminder phrases before notes-manage
    # so "add new note … for …" creates instead of searching.
    # Bare "reminder(s)" is intentionally omitted so manage phrases can match later.
    _capture_pattern = re.compile(
        r"\b(remember|save this|note that|note this|don't forget|dont forget)\b"
        r"|\b(add|create|save)\b.{0,40}\b(a |an |new )?(notes?|tasks?|todos?|reminders?)\b"
        r"|\b(new note|new task|new todo|new reminder)\b"
        r"|\b(remind me|i need a reminder|set a reminder)\b",
        re.IGNORECASE,
    )
    # Leftover task keywords → Capture (real Google Tasks only via triage buttons).
    # "reminder(s)" manage routes separately; leftover "remind" still captures.
    _task_pattern = re.compile(r"\b(tasks?|todos?|remind)\b", re.IGNORECASE)
    # Plurals and agenda/appointment wording so "meetings tomorrow" / "my agenda"
    # reach the calendar handler instead of falling through to generic chat.
    _event_pattern = re.compile(
        r"\b(meetings?|events?|calendar|schedules?|agenda|appointments?|upcoming|slots?)\b"
        r"|(\bam i free\b)|(\bfree slots?\b)|(\bempty slots?\b)",
        re.IGNORECASE,
    )
    # Cancel/delete by title ("delete Danylo's Birthday", "cancel my meeting tomorrow").
    _calendar_delete_pattern = re.compile(
        r"\b(delete|remove|cancel)\b.{0,100}\b"
        r"(event|meeting|appointment|birthday|calendar|from (my )?calendar)\b"
        r"|\b(event|meeting|appointment|birthday)\b.{0,100}\b(delete|remove|cancel)\b",
        re.IGNORECASE | re.DOTALL,
    )
    # Short follow-ups after an agenda was shown ("remove it", "delete this", "cancel them all").
    _calendar_followup_pattern = re.compile(
        r"^\s*(delete|remove|cancel)(\s|$)"
        r"|\b(delete|remove|cancel)\s+(it|this|that|them|all)\b"
        r"|\b(move|reschedule|push|postpone)\b",
        re.IGNORECASE,
    )
    # Find/list/delete existing Apple Notes ("do I have notes about…", "remove notes about…").
    # Kept after capture so create-note phrases still triage, not search.
    _notes_manage_pattern = re.compile(
        r"\bnotes?\b.{0,80}\b(about|on|regarding|for|with)\b"
        r"|\b(do i have|have i got|show|list|find|search|any)\b.{0,40}\bnotes?\b"
        r"|\b(delete|remove)\b.{0,80}\bnotes?\b"
        r"|\bnotes?\b.{0,80}\b(delete|remove)\b",
        re.IGNORECASE | re.DOTALL,
    )
    # Find/complete/delete/edit existing Apple Reminders — after capture create phrases.
    _reminders_manage_pattern = re.compile(
        r"\b(delete|remove|complete|finish|check\s*off|edit|rename|update|change)\b"
        r".{0,80}\breminders?\b"
        r"|\breminders?\b.{0,80}\b"
        r"(delete|remove|complete|finish|check\s*off|edit|rename|update|change)\b"
        r"|\b(do i have|have i got|do you see|see any|show|list|find|search|any)\b"
        r".{0,40}\breminders?\b"
        r"|\breminders?\b.{0,40}\b(overdue|in the past|past due)\b"
        r"|\bmy reminders\b",
        re.IGNORECASE | re.DOTALL,
    )
    # Short follow-ups after a reminder list was shown ("delete it", "could you delete it?").
    _reminders_followup_pattern = re.compile(
        r"^\s*(delete|remove)(\s|$)"
        r"|\b(delete|remove)\s+(it|this|that|them|all)\b"
        r"|\b(could you|can you|please)\s+(delete|remove)\b",
        re.IGNORECASE,
    )
    # Title-search follow-ups should not steal calendar / notes / expense chats.
    _reminders_title_search_skip = re.compile(
        r"\b(meetings?|events?|calendar|schedules?|agenda|appointments?|"
        r"notes?|spent|expense|cost|paid)\b"
        r"|^(what|why|how|who|when|where)\b",
        re.IGNORECASE,
    )

    def __init__(
        self,
        has_calendar_context: Callable[[int, int], bool] | None = None,
        has_reminders_context: Callable[[int, int], bool] | None = None,
        match_reminders_followup: Callable[[int, int, str], bool] | None = None,
        has_reminders_awaiting: Callable[[int, int], bool] | None = None,
    ) -> None:
        self._has_calendar_context = has_calendar_context
        self._has_reminders_context = has_reminders_context
        self._match_reminders_followup = match_reminders_followup
        self._has_reminders_awaiting = has_reminders_awaiting

    def detect(self, message: IncomingMessage) -> Intent:
        text = message.text.strip()
        if text.lower() in self._greetings:
            return Intent.GREETING
        if (
            self._has_reminders_awaiting is not None
            and self._has_reminders_awaiting(message.user_id, message.chat_id)
        ):
            return Intent.MANAGE_REMINDERS
        if self._expense_pattern.search(text):
            return Intent.CREATE_EXPENSE
        if self._capture_pattern.search(text):
            return Intent.CAPTURE
        if self._notes_manage_pattern.search(text):
            return Intent.MANAGE_NOTES
        if self._reminders_manage_pattern.search(text):
            return Intent.MANAGE_REMINDERS
        if self._is_reminders_followup(message.user_id, message.chat_id, text):
            return Intent.MANAGE_REMINDERS
        # Explicit task wording uses the same Note/Task/Event triage as capture.
        if self._task_pattern.search(text):
            return Intent.CAPTURE
        if self._calendar_delete_pattern.search(text) or self._event_pattern.search(text):
            return Intent.CREATE_EVENT
        if (
            self._has_calendar_context is not None
            and self._has_calendar_context(message.user_id, message.chat_id)
            and self._calendar_followup_pattern.search(text)
        ):
            return Intent.CREATE_EVENT
        return Intent.CHAT

    def _is_reminders_followup(self, user_id: int, chat_id: int, text: str) -> bool:
        if self._has_reminders_context is None:
            return False
        if not self._has_reminders_context(user_id, chat_id):
            return False
        if self._reminders_followup_pattern.search(text):
            return True
        if self._match_reminders_followup is not None and self._match_reminders_followup(
            user_id, chat_id, text
        ):
            return True
        # After a browse preview: accept a short remembered title fragment.
        cleaned = " ".join(text.strip().split())
        if not cleaned or len(cleaned) > 80:
            return False
        if self._reminders_title_search_skip.search(cleaned):
            return False
        return True
