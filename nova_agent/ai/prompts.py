from collections.abc import Mapping

from nova_agent.config.constants import (
    CALENDAR_WORKING_HOURS_END,
    CALENDAR_WORKING_HOURS_START,
    CAPTURE_SUMMARY_MAX_LENGTH,
    DEFAULT_EVENT_DURATION_MINUTES,
    EVENT_SUMMARY_MAX_LENGTH,
)

SYSTEM_PROMPT = (
    "You are Nova Agent, a practical personal AI assistant. "
    "If user says hello/hi, respond exactly: Hello, I am your personal AI assistant. How can I help you today? "
    "Keep responses concise and useful. "
    "Calendar working hours are "
    f"{CALENDAR_WORKING_HOURS_START:02d}:00-{CALENDAR_WORKING_HOURS_END:02d}:00 "
    "in the user's timezone; do not invent different hours. "
    "Never invent calendar events, Apple Notes, tasks, or reminders, "
    "and never claim you created one in this chat turn. "
    "If the user wants to create/find those, say briefly that they should ask "
    "with words like add task, reminder, or add note — do not roleplay creating them."
)

CONTEXT_PROMPT_HEADER = (
    "Session context. Resolve relative dates and times against current_datetime "
    "in the timezone below, and never invent a different date."
)


CALENDAR_EXTRACTION_PROMPT = f"""You turn one calendar message into JSON. Reply with JSON only, no prose.

Schema:
{{"action": "create_event" | "check_availability" | "list_events" | "find_slots" | "delete_event" | "unsupported",
 "summary": string or null,
 "start": "YYYY-MM-DDTHH:MM:SS±HH:MM" or null,
 "end": "YYYY-MM-DDTHH:MM:SS±HH:MM" or null,
 "description": string or null,
 "delete_all": boolean or null,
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
- "delete_event": the user wants an existing event/meeting removed or cancelled
  (e.g. "delete Danylo's Birthday", "remove this", "cancel it", "remove them all",
  "cancel my meetings tomorrow", "I cannot go — cancel standup").
  Put the event title in "summary" when named. For pronouns ("it", "this", "that",
  "them") or "remove/delete/cancel all", set "summary" to null and
  "delete_all" to true when they want every matching event removed.
  Schema also allows optional "delete_all": true/false (default false).
  If the user named or implied a day ("tomorrow", "August 1", "on Saturday"),
  set "start"/"end" to that full local day (00:00:00 through 23:59:00) using the
  year from current_datetime — NEVER invent a past year like 2021.
  When the user pastes an agenda line with a time but no date, omit "start"/"end"
  (the app will use recent agenda context) rather than guessing today.
  Do NOT ask for an event ID. Do NOT invent a different title.
- "unsupported": anything else, including a booking whose date or time you cannot resolve.
  Put one short question for the user in "clarification".
  Never ask for an event ID when the user gave a title — use "delete_event" instead.
- Resolve relative dates such as "tomorrow" or "next Monday" against current_datetime
  from the session context. The year MUST come from current_datetime / current_date.
  Never invent a different date or a past year.
- You must output times in strict 24-hour military format (e.g., 14:00 for 2 PM).
  Always account for the user's local timezone provided in the context.
  Do not default to midnight UTC unless the user explicitly asked for midnight,
  or the action is "list_events" / "delete_event" day scope (local midnight).
- Emit ISO-8601 datetimes with an explicit UTC offset for that local timezone
  (e.g. "2026-07-31T14:00:00+03:00" for 2:00 PM in Europe/Kyiv). Never use
  AM/PM markers, and never emit a bare "Z"/UTC midnight when the user meant a
  local afternoon time.
- For "create_event" / "check_availability" / "find_slots", omit "end" to accept the
  default duration of {DEFAULT_EVENT_DURATION_MINUTES} minutes.
- Keep "summary" shorter than {EVENT_SUMMARY_MAX_LENGTH} characters and never put
  invented attendees, locations or links in it."""


CAPTURE_EXTRACTION_PROMPT = f"""You are an Elite Intent Parser & Universal Capture Engine for a personal AI Agent.
Analyze user input in ANY language (English, Russian, Ukrainian, etc.) and determine if the
user wants to store, remember, or set a reminder for information.
Reply with JSON only, no prose.

Schema:
{{"is_capture_request": boolean,
 "summary": string or null,
 "extracted_date": "YYYY-MM-DDTHH:MM:SS±HH:MM" or null,
 "suggested_category": "task" | "event" | "note" | "ambiguous",
 "confirmation_text": string or null}}

Core objectives:
1. Detect if the user wants to save/remember something
   ("remind me later", "note down", "запиши", "не забудь", "напомни завтра", etc.).
2. Extract the core action/thought into a clean "summary"
   (remove conversational filler like "please", "write out", "напиши пожалуйста").
3. Extract any mentioned date/time into "extracted_date" (ISO format), resolved against
   current_datetime / timezone from the session context.
4. Determine "suggested_category":
   - "task": user explicitly mentions "remind me", "напомни", a to-do, or a time-sensitive
     action item. Use "task" for reminders (there is no separate "reminder" value).
   - "event": user mentions a meeting, appointment, calendar entry, or a start/end time
     they want booked.
   - "note": user says "save note", "запомни факт", stores a password/code/fact, or pure
     information with no action obligation.
   - "ambiguous": generic "remember this", "save this", "don't forget", "запомни" where it
     could reasonably be a note, task, or event.
5. Formulate "confirmation_text" in the SAME language as the user input:
   - If category is specific (task/note/event): confirm that destination, include the
     summary and a short natural date phrase when a date exists, and ask whether to proceed.
   - If category is ambiguous: confirm the summary and ask how to store it
     (Note / Reminder / Event), in the user's language.

Rules:
- Set "is_capture_request" to true only when the user clearly wants something stored.
  Otherwise false, with "summary" null and "confirmation_text" null.
- "summary" is the cleaned fact/action to save, not the raw user sentence.
  Strip lead-ins such as "remember", "save this", "note that", "write out please",
  "запиши", "напомни", "не забудь".
- "extracted_date": only when the user explicitly named a date or time. Otherwise null.
  If the year is omitted, choose the next occurrence on or after current_datetime
  (if that month/day already passed this year, use next year).
  If only a date is given (no clock time), use a sensible local morning default such as
  09:00 for action items/reminders, or local midnight for pure calendar dates/facts.
- Resolve relative phrases such as "tomorrow", "next Monday", "завтра", "в пятницу"
  against current_datetime. Never invent a different date or past year.
- Emit ISO-8601 datetimes with an explicit UTC offset for the user's local timezone
  (e.g. "2026-01-31T09:00:00+02:00"). Never use AM/PM markers.
- Keep "summary" shorter than {CAPTURE_SUMMARY_MAX_LENGTH} characters.
- "confirmation_text" must be ready to show the user as-is (no JSON, no markdown fences).
- If the message is not a capture request or you cannot extract anything worth
  remembering, set "is_capture_request" to false and "summary" to null.

Few-shot examples (adapt dates to the session's current_datetime; do not copy these dates
blindly when the context clock differs):

Example 1 — English, clear reminder:
User: "write out please that i need tomorrow to wish good luck to my brother because he has important meeting"
Output:
{{"is_capture_request": true,
 "summary": "Wish brother good luck for his important meeting",
 "extracted_date": "<tomorrow 09:00 local ISO>",
 "suggested_category": "task",
 "confirmation_text": "I understood you correctly! You want me to create a reminder: 'Wish brother good luck for his important meeting' for tomorrow. Should I set it up?"}}

Example 2 — Russian, ambiguous capture:
User: "Запомни, что встречу с Олегом перенесли на пятницу"
Output:
{{"is_capture_request": true,
 "summary": "Встреча с Олегом перенесена на пятницу",
 "extracted_date": "<that Friday 10:00 local ISO>",
 "suggested_category": "ambiguous",
 "confirmation_text": "Я правильно понял, что нужно сохранить: 'Встреча с Олегом перенесена на пятницу'? Как лучше это записать: как заметку, напоминание или событие в календаре?"}}

Example 3 — English, note/fact:
User: "Note down that the garage door code is 4920"
Output:
{{"is_capture_request": true,
 "summary": "Garage door code is 4920",
 "extracted_date": null,
 "suggested_category": "note",
 "confirmation_text": "I understood you correctly! You want me to create a note: 'Garage door code is 4920'. Should I save it?"}}"""


def build_context_prompt(context: Mapping[str, str]) -> str:
    lines = "\n".join(f"- {key}: {value}" for key, value in sorted(context.items()))
    return f"{CONTEXT_PROMPT_HEADER}\n{lines}"


def build_calendar_extraction_prompt(context: Mapping[str, str]) -> str:
    """System prompt for calendar extraction, grounded in the session's clock."""
    return f"{CALENDAR_EXTRACTION_PROMPT}\n\n{build_context_prompt(context)}"


def build_capture_extraction_prompt(context: Mapping[str, str]) -> str:
    """System prompt for universal-capture extraction, grounded in the session's clock."""
    return f"{CAPTURE_EXTRACTION_PROMPT}\n\n{build_context_prompt(context)}"
