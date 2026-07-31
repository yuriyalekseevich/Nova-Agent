import re
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class NotesRequest:
    """Interpreted notes manage request (list/search vs delete)."""

    query: str
    delete: bool


_DELETE_PATTERN = re.compile(
    r"\b(delete|remove)\b",
    re.IGNORECASE,
)
_QUERY_PATTERNS = (
    re.compile(
        r"\bnotes?\b(?:\s+\w+){0,4}\s+(?:about|on|regarding|for|with)\s+(.+)$",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:about|on|regarding)\s+(.+?)\s+notes?\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:find|search|show|list|any)\s+notes?\s+(?:about|on|regarding|for|with)?\s*(.+)$",
        re.IGNORECASE,
    ),
)


_CREATE_NOTE_PATTERN = re.compile(
    r"\b(add|create|save)\b.{0,40}\b(a |an |new )?notes?\b|\bnew note\b",
    re.IGNORECASE,
)


def parse_notes_request(text: str) -> NotesRequest | None:
    """Extract a notes search/delete query from free text.

    Returns ``None`` when the message is not a notes manage request we can act on.
    """
    cleaned = " ".join(text.strip().split())
    if not cleaned:
        return None

    # Create phrasing belongs to Capture triage, not notes search/delete.
    if _CREATE_NOTE_PATTERN.search(cleaned):
        return None

    delete = _DELETE_PATTERN.search(cleaned) is not None and bool(
        re.search(r"\bnotes?\b", cleaned, re.IGNORECASE)
    )
    mentions_notes = bool(re.search(r"\bnotes?\b", cleaned, re.IGNORECASE))
    if not mentions_notes:
        return None

    query: str | None = None
    for pattern in _QUERY_PATTERNS:
        matched = pattern.search(cleaned)
        if matched is None:
            continue
        candidate = _clean_query(matched.group(1))
        if candidate:
            query = candidate
            break

    if query is None:
        # "show my notes" / "list notes" with no topic — refuse rather than dump everything.
        return NotesRequest(query="", delete=delete) if delete else None

    return NotesRequest(query=query, delete=delete)


def _clean_query(value: str) -> str:
    text = value.strip().strip("\"'.,!?")
    text = re.split(r"\s*[-–—]\s*", text, maxsplit=1)[0]
    text = re.sub(
        r"\b(remove|delete)\b.*$",
        "",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(
        r"\b(from apple notes|in apple notes|please|for me|them|it|book)\b",
        "",
        text,
        flags=re.IGNORECASE,
    )
    text = " ".join(text.split()).strip(" \"'.,!?")
    return text
