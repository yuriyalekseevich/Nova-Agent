import re
from collections.abc import Callable

from nova_agent.models.intent import Intent
from nova_agent.models.message import IncomingMessage


class IntentDetector:
    """Cheap regex shortcuts taken before the agent brain sees a message.

    This layer exists for the three cases where an LLM round-trip is either
    wasteful or actively wrong:

    * greetings, which have one fixed answer;
    * calendar work, which must reach the calendar handler with the user's exact
      words so its own parser, overlap checks and confirmation tokens behave the
      same way they always have;
    * replies that only make sense as a continuation of the previous turn — a
      bare "delete it" after a reminder list, or a time typed into a pending
      reschedule prompt. Sent to the brain, those read as new content and would
      be filed as notes.

    Everything else returns ``None`` and is classified by ``AIService``.
    """

    _greetings = frozenset({"hello", "hi"})
    # Agenda / availability only — leftover "meeting" is content, not calendar.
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
    # still reaches the calendar handler instead of the content router.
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
    # Short follow-ups after a reminder list was shown ("delete it", "could you delete it?").
    _reminders_followup_pattern = re.compile(
        r"^\s*(delete|remove)(\s|$)"
        r"|\b(delete|remove)\s+(it|this|that|them|all)\b"
        r"|\b(could you|can you|please)\s+(delete|remove)\b",
        re.IGNORECASE,
    )
    # Title-search follow-ups should not steal calendar or note chats.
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
        """Classify with a ``CHAT`` fallback, for callers that need a concrete intent."""
        operational = self.detect_operational(message)
        return operational if operational is not None else Intent.CHAT

    def detect_operational(self, message: IncomingMessage) -> Intent | None:
        """Return the intent to shortcut to, or ``None`` to let the brain decide."""
        text = message.text.strip()
        if text.lower() in self._greetings:
            return Intent.GREETING

        # Pending conversational state wins: the user is answering our last
        # question, not starting something new.
        if (
            self._has_reminders_awaiting is not None
            and self._has_reminders_awaiting(message.user_id, message.chat_id)
        ):
            return Intent.MANAGE_REMINDERS
        # Ordered ahead of the calendar patterns, as it always has been: when a
        # reminder list and an agenda are both fresh, "delete it" means the list
        # the user is looking at. ``_reminders_title_search_skip`` keeps calendar
        # vocabulary out of this branch.
        if self._is_reminders_followup(message.user_id, message.chat_id, text):
            return Intent.MANAGE_REMINDERS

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
