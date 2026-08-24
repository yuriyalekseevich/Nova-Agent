import re
from collections.abc import Callable

from nova_agent.models.intent import Intent
from nova_agent.models.message import IncomingMessage


class IntentDetector:
    _greetings = frozenset({"hello", "hi"})
    _task_capture_pattern = re.compile(
        r"\b(remind me|i need a reminder|set a reminder|create reminder)\b"
        r"|\b(add|create|save|set)\b.{0,40}\b(a |an |new )?(tasks?|todos?|reminders?)\b"
        r"|\b(new task|new todo|new reminder)\b"
        r"|\bi need (a |an )?(task|todo|reminder)\b"
        r"|\b(add|create)\b.{0,40}\ba todo\b"
        r"|напомн\w*|нагадай|не забудь",
        re.IGNORECASE,
    )
    _question_pattern = re.compile(
        r"^(what|why|how|who|when|where|can you|could you|explain|tell me)\b",
        re.IGNORECASE,
    )
    # Agenda / availability only — leftover "meeting" is capture, not calendar.
    _calendar_query_pattern = re.compile(
        r"\b(do i have|have i got|show|list|find|search|any|what'?s on|whats on|what is on)\b"
        r".{0,80}\b(meetings?|events?|calendar|schedules?|agenda|appointments?)\b"
        r"|\b(agenda|upcoming|am i free|free slots?|empty slots?|my calendar|my schedule)\b"
        r"|\b(schedule|book)\b.{0,40}\b(a |an |new )?(meetings?|events?|appointments?)\b"
        r"|\b(какие|покажи|есть ли|провер\w*|посмотри).{0,40}(встреч|событ|календар|расписан|митинг)"
        r"|\b(что|какие)\s+(у меня|на\s|сегодня|завтра).{0,40}(по\s+)?(встреч|митинг|событ|календар|расписан)"
        r"|свободн|слоты",
        re.IGNORECASE,
    )
    # Plurals and agenda/appointment wording so leftover calendar vocabulary
    # still reaches the calendar handler instead of generic chat.
    _event_pattern = re.compile(
        r"\b(calendar|schedules?|agenda|upcoming|slots?)\b"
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
        r"|\b(move|reschedule|push|postpone|shift)\b"
        r"|\b(перенес|передвин|сдвин)\w*"
        r"|\b(?:на|at|to)\s+\d{1,2}(?::\d{2})?\b",
        re.IGNORECASE,
    )
    # Find/list/delete existing Apple Notes ("do I have notes about…", "remove notes about…").
    # Kept after capture so create-note phrases still triage, not search.
    _notes_manage_pattern = re.compile(
        r"\bnotes?\b.{0,80}\b(about|on|regarding|for|with)\b"
        r"|\b(do i have|have i got|show|list|find|search|any)\b.{0,40}\bnotes?\b"
        r"|\b(delete|remove)\b.{0,80}\bnotes?\b"
        r"|\bnotes?\b.{0,80}\b(delete|remove)\b"
        r"|(покажи|найди|есть ли|какие).{0,40}заметк"
        r"|(удали|удалить|убери).{0,40}заметк"
        r"|заметк.{0,40}(удали|удалить)",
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
        r"|\bmy reminders\b"
        r"|(покажи|найди|есть ли).{0,40}напоминан"
        r"|(удали|удалить|выполни|заверши).{0,40}напоминан"
        r"|мои напоминания",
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
        """Classify operational intents; content messages fall back to CHAT for legacy callers."""
        operational = self.detect_operational(message)
        return operational if operational is not None else Intent.CHAT

    def detect_operational(self, message: IncomingMessage) -> Intent | None:
        """Fast regex routing for greetings, manage flows, tasks, and calendar ops.

        Returns ``None`` when the message should go through the LLM content classifier
        (spends, calendar create, ideas, quick notes).
        """
        text = message.text.strip()
        if text.lower() in self._greetings:
            return Intent.GREETING
        if (
            self._has_reminders_awaiting is not None
            and self._has_reminders_awaiting(message.user_id, message.chat_id)
        ):
            return Intent.MANAGE_REMINDERS
        if self._notes_manage_pattern.search(text):
            return Intent.MANAGE_NOTES
        if self._reminders_manage_pattern.search(text):
            return Intent.MANAGE_REMINDERS
        if self._is_reminders_followup(message.user_id, message.chat_id, text):
            return Intent.MANAGE_REMINDERS
        if self._task_capture_pattern.search(text):
            return Intent.CAPTURE
        if self._calendar_delete_pattern.search(text) or self._calendar_query_pattern.search(text):
            return Intent.CREATE_EVENT
        if self._event_pattern.search(text):
            return Intent.CREATE_EVENT
        if (
            self._has_calendar_context is not None
            and self._has_calendar_context(message.user_id, message.chat_id)
            and self._calendar_followup_pattern.search(text)
        ):
            return Intent.CREATE_EVENT
        if self._question_pattern.search(text):
            return Intent.CHAT
        return None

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
