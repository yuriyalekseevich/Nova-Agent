from collections.abc import Mapping

from nova_agent.config.constants import DEFAULT_EVENT_DURATION_MINUTES, EVENT_SUMMARY_MAX_LENGTH

SYSTEM_PROMPT = (
    "You are Nova Agent, a practical personal AI assistant. "
    "If user says hello/hi, respond exactly: Hello, I am your personal AI assistant. How can I help you today? "
    "Keep responses concise and useful."
)

CONTEXT_PROMPT_HEADER = (
    "Session context. Resolve relative dates and times against current_datetime "
    "in the timezone below, and never invent a different date."
)


CALENDAR_EXTRACTION_PROMPT = f"""You turn one calendar message into JSON. Reply with JSON only, no prose.

Schema:
{{"action": "create_event" | "check_availability" | "unsupported",
 "summary": string or null,
 "start": "YYYY-MM-DDTHH:MM:SS" or null,
 "end": "YYYY-MM-DDTHH:MM:SS" or null,
 "description": string or null,
 "clarification": string or null}}

Rules:
- "create_event": the user wants an event booked. "summary" and "start" are required.
- "check_availability": the user only asks whether a time range is free. "start" is required.
- "unsupported": anything else, including a booking whose date or time you cannot resolve.
  Put one short question for the user in "clarification".
- Resolve relative dates such as "tomorrow" or "next Monday" against current_datetime
  from the session context. Never invent a different date.
- Write local wall-clock times with no UTC offset and no timezone suffix; the session
  timezone is applied afterwards.
- Omit "end" to accept the default duration of {DEFAULT_EVENT_DURATION_MINUTES} minutes.
- Keep "summary" shorter than {EVENT_SUMMARY_MAX_LENGTH} characters and never put
  invented attendees, locations or links in it."""


def build_context_prompt(context: Mapping[str, str]) -> str:
    lines = "\n".join(f"- {key}: {value}" for key, value in sorted(context.items()))
    return f"{CONTEXT_PROMPT_HEADER}\n{lines}"


def build_calendar_extraction_prompt(context: Mapping[str, str]) -> str:
    """System prompt for calendar extraction, grounded in the session's clock."""
    return f"{CALENDAR_EXTRACTION_PROMPT}\n\n{build_context_prompt(context)}"
