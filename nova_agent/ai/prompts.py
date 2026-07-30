from collections.abc import Mapping

from nova_agent.config.constants import (
    CALENDAR_WORKING_HOURS_END,
    CALENDAR_WORKING_HOURS_START,
    DEFAULT_EVENT_DURATION_MINUTES,
    EVENT_SUMMARY_MAX_LENGTH,
)

SYSTEM_PROMPT = (
    "You are Nova Agent, a practical personal AI assistant. "
    "If user says hello/hi, respond exactly: Hello, I am your personal AI assistant. How can I help you today? "
    "Keep responses concise and useful. "
    "Calendar working hours are "
    f"{CALENDAR_WORKING_HOURS_START:02d}:00-{CALENDAR_WORKING_HOURS_END:02d}:00 "
    "in the user's timezone; do not invent different hours."
)

CONTEXT_PROMPT_HEADER = (
    "Session context. Resolve relative dates and times against current_datetime "
    "in the timezone below, and never invent a different date."
)


CALENDAR_EXTRACTION_PROMPT = f"""You turn one calendar message into JSON. Reply with JSON only, no prose.

Schema:
{{"action": "create_event" | "check_availability" | "list_events" | "find_slots" | "unsupported",
 "summary": string or null,
 "start": "YYYY-MM-DDTHH:MM:SS±HH:MM" or null,
 "end": "YYYY-MM-DDTHH:MM:SS±HH:MM" or null,
 "description": string or null,
 "clarification": string or null}}

Rules:
- "create_event": the user wants an event booked. "summary" and "start" are required.
- "check_availability": the user asks whether one specific time range is free
  (e.g. "am I free tomorrow at 15:00"). "start" is required.
- "list_events": the user asks what is already on their calendar (agenda, schedule,
  upcoming meetings, "do I have anything tomorrow"). "start" and "end" are required
  and must cover the full local day of interest: 00:00:00 through 23:59:00.
- "find_slots": the user wants suggested free times to book something
  (e.g. "nearest empty slots", "when am I free", "find free slots", "open times").
  Do NOT invent a specific evening hour. Set "start" to current_datetime from the
  session context (search begins after "now"). Omit "end" unless the user named a
  meeting length; the default duration is {DEFAULT_EVENT_DURATION_MINUTES} minutes.
  Free slots are searched inside working hours
  {CALENDAR_WORKING_HOURS_START:02d}:00-{CALENDAR_WORKING_HOURS_END:02d}:00 local time.
- "unsupported": anything else, including a booking whose date or time you cannot resolve.
  Put one short question for the user in "clarification".
- Resolve relative dates such as "tomorrow" or "next Monday" against current_datetime
  from the session context. Never invent a different date.
- You must output times in strict 24-hour military format (e.g., 14:00 for 2 PM).
  Always account for the user's local timezone provided in the context.
  Do not default to midnight UTC unless the user explicitly asked for midnight,
  or the action is "list_events" (where start is local midnight of the target day).
- Emit ISO-8601 datetimes with an explicit UTC offset for that local timezone
  (e.g. "2026-07-31T14:00:00+03:00" for 2:00 PM in Europe/Kyiv). Never use
  AM/PM markers, and never emit a bare "Z"/UTC midnight when the user meant a
  local afternoon time.
- For "create_event" / "check_availability" / "find_slots", omit "end" to accept the
  default duration of {DEFAULT_EVENT_DURATION_MINUTES} minutes.
- Keep "summary" shorter than {EVENT_SUMMARY_MAX_LENGTH} characters and never put
  invented attendees, locations or links in it."""


def build_context_prompt(context: Mapping[str, str]) -> str:
    lines = "\n".join(f"- {key}: {value}" for key, value in sorted(context.items()))
    return f"{CONTEXT_PROMPT_HEADER}\n{lines}"


def build_calendar_extraction_prompt(context: Mapping[str, str]) -> str:
    """System prompt for calendar extraction, grounded in the session's clock."""
    return f"{CALENDAR_EXTRACTION_PROMPT}\n\n{build_context_prompt(context)}"
