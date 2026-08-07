import re
from dataclasses import dataclass
from typing import Literal

ReminderRequestKind = Literal["list", "complete", "delete", "update"]
ReminderDueFilter = Literal["past"]


@dataclass(frozen=True, slots=True)
class ReminderRequest:
    """Interpreted reminder manage request (list / complete / delete / update)."""

    query: str
    kind: ReminderRequestKind
    new_title: str | None = None
    apply_all: bool = False
    due_filter: ReminderDueFilter | None = None


_CREATE_REMINDER_PATTERN = re.compile(
    r"\b(add|create|save|set)\b.{0,40}\b(a |an |new )?reminders?\b"
    r"|\b(new reminder|remind me|i need a reminder|set a reminder)\b",
    re.IGNORECASE,
)

_UPDATE_WITH_TITLE = re.compile(
    r"\b(?:edit|rename|update|change)\b(?:\s+(?:the|my|a|an))?\s+reminders?\s+"
    r"(?:about|named|called|for)?\s*(.+?)\s+\b(?:to|as|into)\b\s+(.+)$",
    re.IGNORECASE,
)
_UPDATE_BARE = re.compile(
    r"\b(?:edit|rename|update|change)\b.{0,80}\breminders?\b"
    r"|\breminders?\b.{0,80}\b(?:edit|rename|update|change)\b",
    re.IGNORECASE | re.DOTALL,
)
_COMPLETE_PATTERN = re.compile(
    r"\b(complete|finish|check\s*off|mark\s+(?:as\s+)?done)\b.{0,80}\breminders?\b"
    r"|\breminders?\b.{0,80}\b(complete|finish|check\s*off|mark\s+(?:as\s+)?done)\b",
    re.IGNORECASE | re.DOTALL,
)
_DELETE_PATTERN = re.compile(
    r"\b(delete|remove)\b.{0,80}\breminders?\b"
    r"|\breminders?\b.{0,80}\b(delete|remove)\b",
    re.IGNORECASE | re.DOTALL,
)
_LIST_PATTERN = re.compile(
    r"\b(show|list|find|search|any)\b.{0,40}\breminders?\b"
    r"|\b(do i have|have i got|do you see|see any)\b.{0,40}\breminders?\b"
    r"|\bmy reminders\b"
    r"|\breminders?\b.{0,40}\b(overdue|in the past|past due)\b",
    re.IGNORECASE,
)
_APPLY_ALL_PATTERN = re.compile(r"\b(all|every|все)\b", re.IGNORECASE)
_PRONOUN_DELETE_PATTERN = re.compile(
    r"^\s*(delete|remove)(\s|$)"
    r"|\b(delete|remove)\s+(it|this|that|them|all)\b"
    r"|\b(could you|can you|please)\s+(delete|remove)\b"
    r"|\b(delete|remove)\s+it\b",
    re.IGNORECASE,
)
_PAST_DUE_PATTERN = re.compile(
    r"\b("
    r"overdue|past[\s-]?due|in the past|from the past|"
    r"(with\s+)?(a\s+|the\s+)?date\s+in\s+the\s+past|"
    r"просрочен\w*|в прошлом|с прошедш\w*\s+дат\w*"
    r")\b",
    re.IGNORECASE,
)

# "english word in the title" / "with english in the name" → search needle "english"
_LANGUAGE_IN_TITLE_PATTERN = re.compile(
    r"\b(?:with\s+)?(?P<lang>english|russian|украинск\w*|английск\w*|русск\w*)"
    r"(?:\s+words?)?\s+in\s+the\s+(?:title|name)\b",
    re.IGNORECASE,
)

_QUERY_PATTERNS = (
    re.compile(
        r"\breminders?\b(?:\s+\w+){0,4}\s+(?:about|named|called|for|with|matching)\s+(.+)$",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:about|named|called|matching)\s+(.+?)\s+reminders?\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:delete|remove|complete|finish|check\s*off|edit|rename|update|change|"
        r"show|list|find|search|see)\b(?:\s+(?:the|my|a|an|all|every|any))?\s+reminders?\s+"
        r"(?:about|named|called|for|with|matching)?\s*(.+)$",
        re.IGNORECASE,
    ),
)

_LANGUAGE_NEEDLES = {
    "english": "english",
    "английск": "english",
    "russian": "russian",
    "русск": "russian",
    "украинск": "ukrainian",
}


def parse_reminder_request(text: str) -> ReminderRequest | None:
    """Extract a reminder list/mutate request from free text.

    Returns ``None`` when the message is create-phrasing (Capture) or not a
    reminders manage request we can act on.
    """
    cleaned = " ".join(text.strip().split())
    if not cleaned:
        return None

    if _CREATE_REMINDER_PATTERN.search(cleaned):
        return None

    if not re.search(r"\breminders?\b", cleaned, re.IGNORECASE):
        return None

    apply_all = _APPLY_ALL_PATTERN.search(cleaned) is not None
    due_filter: ReminderDueFilter | None = (
        "past" if _PAST_DUE_PATTERN.search(cleaned) is not None else None
    )

    update_match = _UPDATE_WITH_TITLE.search(cleaned)
    if update_match is not None:
        return ReminderRequest(
            query=_clean_query(update_match.group(1)),
            kind="update",
            new_title=_clean_query(update_match.group(2)),
            apply_all=apply_all,
            due_filter=due_filter,
        )

    if _UPDATE_BARE.search(cleaned):
        return ReminderRequest(
            query=_extract_query(cleaned, due_filter=due_filter),
            kind="update",
            new_title=None,
            apply_all=apply_all,
            due_filter=due_filter,
        )

    if _COMPLETE_PATTERN.search(cleaned):
        return ReminderRequest(
            query=_extract_query(cleaned, due_filter=due_filter),
            kind="complete",
            apply_all=apply_all,
            due_filter=due_filter,
        )

    if _DELETE_PATTERN.search(cleaned):
        return ReminderRequest(
            query=_extract_query(cleaned, due_filter=due_filter),
            kind="delete",
            apply_all=apply_all,
            due_filter=due_filter,
        )

    if _LIST_PATTERN.search(cleaned) or due_filter is not None:
        return ReminderRequest(
            query=_extract_query(cleaned, due_filter=due_filter),
            kind="list",
            apply_all=apply_all,
            due_filter=due_filter,
        )

    return None


def is_pronoun_delete(text: str) -> bool:
    """True for short follow-ups like "delete it" / "could you delete it?"."""
    cleaned = " ".join(text.strip().split())
    if not cleaned:
        return False
    return _PRONOUN_DELETE_PATTERN.search(cleaned) is not None


def _extract_query(text: str, *, due_filter: ReminderDueFilter | None) -> str:
    language_match = _LANGUAGE_IN_TITLE_PATTERN.search(text)
    if language_match is not None:
        return _language_needle(language_match.group("lang"))

    for pattern in _QUERY_PATTERNS:
        matched = pattern.search(text)
        if matched is None:
            continue
        candidate = _clean_query(matched.group(1), due_filter=due_filter)
        if candidate:
            return candidate
    return ""


def _language_needle(raw: str) -> str:
    token = raw.strip().casefold()
    for prefix, needle in _LANGUAGE_NEEDLES.items():
        if token.startswith(prefix):
            return needle
    return token


def _clean_query(value: str, *, due_filter: ReminderDueFilter | None = None) -> str:
    text = value.strip().strip("\"'.,!?")
    text = re.split(r"\s*[-–—]\s*", text, maxsplit=1)[0]

    language_match = _LANGUAGE_IN_TITLE_PATTERN.search(text)
    if language_match is not None:
        return _language_needle(language_match.group("lang"))

    if due_filter == "past":
        text = _PAST_DUE_PATTERN.sub("", text)

    text = re.sub(
        r"\bwords?\s+in\s+the\s+(?:title|name)\b",
        "",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(
        r"\bin\s+the\s+(?:title|name)\b",
        "",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(
        r"\b(remove|delete|complete|finish|check\s*off|edit|rename|update|change)\b.*$",
        "",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(
        r"\b(from apple reminders|in apple reminders|please|for me|them|it|all|every)\b",
        "",
        text,
        flags=re.IGNORECASE,
    )
    text = " ".join(text.split()).strip(" \"'.,!?")
    return text
