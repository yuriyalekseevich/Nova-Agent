GREETING_RESPONSE = "Hello, I am your personal AI assistant."
HELLO_FALLBACK_RESPONSE = "Hello, I am your personal AI assistant."
DEFAULT_TIMEOUT_SECONDS = 20

CALENDAR_HANDLER_NAME = "calendar-handler"
CALENDAR_CALLBACK_HANDLER_NAME = "calendar-callback-handler"

DEFAULT_EVENT_DURATION_MINUTES = 60
EVENT_SUMMARY_MAX_LENGTH = 100
EVENT_DESCRIPTION_MAX_LENGTH = 1000

CALENDAR_APPROVE_BUTTON_LABEL = "🟢 Approve"
CALENDAR_DECLINE_BUTTON_LABEL = "🔴 Decline"
CALENDAR_BOOK_ANYWAY_BUTTON_LABEL = "🟢 Book Anyway (Overlap)"
CALENDAR_FIND_ALTERNATIVES_BUTTON_LABEL = "🔍 Find Next Free Slots"
CALENDAR_SELECT_ALT_BUTTON_LABEL = "🕒 {time}"
CALENDAR_CONFLICT_DECLINE_BUTTON_LABEL = "❌ Decline"

# How far ahead slot search may look, and the step between candidate starts.
CALENDAR_NEXT_SLOT_SEARCH_DAYS = 2
CALENDAR_AVAILABLE_SLOTS_SEARCH_DAYS = 4
CALENDAR_AVAILABLE_SLOTS_DEFAULT_LIMIT = 5
CALENDAR_SLOT_STEP_SHORT_MINUTES = 30
CALENDAR_SLOT_STEP_LONG_MINUTES = 60
CALENDAR_WORKING_HOURS_START = 9
CALENDAR_WORKING_HOURS_END = 18

CALENDAR_EVENT_CREATED_MESSAGE = "✅ Event successfully added to your calendar!"
CALENDAR_EVENT_CREATED_AT_MESSAGE = "✅ Event successfully added for {when}."
CALENDAR_EVENT_CANCELLED_MESSAGE = "❌ Event creation cancelled."
CALENDAR_EVENT_CREATE_FAILED_MESSAGE = (
    "⚠️ I could not add the event to your calendar. Nothing was saved, please try again."
)
CALENDAR_CONFIRMATION_EXPIRED_MESSAGE = (
    "⌛ This event draft is no longer available. Please send the request again."
)

CALENDAR_DELETE_CONFIRM_BUTTON_LABEL = "🗑️ Delete"
CALENDAR_DELETE_ALL_BUTTON_LABEL = "🗑️ Delete all"
CALENDAR_DELETE_KEEP_BUTTON_LABEL = "↩️ Keep"
CALENDAR_DELETE_SELECT_BUTTON_LABEL = "🗑️ {title} · {when}"
CALENDAR_DELETE_CONFIRM_PROMPT = (
    "Delete this from your calendar?\n\n"
    "{summary}\n"
    "When: {when}"
)
CALENDAR_DELETE_ALL_CONFIRM_PROMPT = (
    "Delete these {count} events from your calendar?\n\n"
    "{list}"
)
CALENDAR_DELETE_PICK_PROMPT = (
    "Which event should I delete? Tap one, or delete all."
)
CALENDAR_EVENT_DELETED_MESSAGE = "✅ Deleted from your calendar: {summary}"
CALENDAR_EVENTS_DELETED_MESSAGE = "✅ Deleted {count} events from your calendar."
CALENDAR_EVENT_RESCHEDULED_MESSAGE = "✅ Moved to {when}: {summary}"
CALENDAR_EVENT_RESCHEDULE_BUSY_MESSAGE = (
    "⚠️ {when} is already busy on your calendar. The event was not moved."
)
CALENDAR_EVENT_RESCHEDULE_UNCLEAR_MESSAGE = (
    "I couldn't tell what time to move it to. Try: \"move it to 9:00\"."
)
CALENDAR_DELETE_DECLINED_MESSAGE = "👌 Kept on your calendar."
CALENDAR_DELETE_NOT_FOUND_MESSAGE = (
    "I could not find that event on your calendar. "
    "Ask \"what meetings do I have tomorrow?\" and tap 🗑️ on the one to remove."
)
CALENDAR_DELETE_FAILED_MESSAGE = (
    "⚠️ I could not delete that event. Nothing was removed, please try again."
)
CALENDAR_DELETE_SEARCH_PAST_DAYS = 7
CALENDAR_DELETE_SEARCH_FUTURE_DAYS = 400
CALENDAR_DELETE_MAX_MATCHES = 5
CALENDAR_AGENDA_DELETE_HINT = "Tap 🗑️ to remove an event:"
CALENDAR_UNAVAILABLE_MESSAGE = (
    "⚠️ I cannot reach your Google Calendar right now. Please try again in a moment."
)
CALENDAR_NO_ALTERNATIVES_MESSAGE = (
    "I could not find a free slot in the next few working days. "
    "You can still book the original time anyway, or cancel."
)
CALENDAR_ALTERNATIVES_PROMPT = (
    "Here are the next free slots that fit. Pick one, or cancel:"
)
CALENDAR_AGENDA_CLEAR_MESSAGE = "Your schedule is clear! 🏖️"
CALENDAR_AGENDA_HEADER = "Here's your schedule:"
CALENDAR_SLOTS_HEADER = (
    "Here are the next free slots within working hours "
    f"({CALENDAR_WORKING_HOURS_START:02d}:00–{CALENDAR_WORKING_HOURS_END:02d}:00):"
)
CALENDAR_NO_SLOTS_MESSAGE = (
    "I could not find a free slot within working hours in the next few days."
)
CALENDAR_REQUEST_UNCLEAR_MESSAGE = (
    "I could not work out the date and time for that event. "
    "Could you rephrase it, for example: 'Schedule a meeting with John tomorrow at 3 PM'?"
)

CAPTURE_HANDLER_NAME = "capture-handler"
CAPTURE_CALLBACK_HANDLER_NAME = "capture-callback-handler"

CAPTURE_SUMMARY_MAX_LENGTH = 200
CAPTURE_CONFIRMATION_MAX_LENGTH = 1000

# Notion truncates rich_text and title payloads past this many characters per item.
NOTION_RICH_TEXT_LIMIT = 2000
# Title of a journal row: one UTC stamp per entry, sortable as plain text.
NOTION_LOG_DATE_FORMAT = "%Y-%m-%d %H:%M:%S UTC"

# Notion allows roughly three requests per second per integration and answers a
# burst with HTTP 429. We pace requests to stay under that, and retry the 429s
# and 5xxs we still earn when several handlers write at once.
NOTION_MIN_REQUEST_INTERVAL_SECONDS = 0.34
NOTION_MAX_ATTEMPTS = 3
NOTION_RETRY_INITIAL_SECONDS = 0.5
NOTION_RETRY_MAX_SECONDS = 8.0

NOTES_HANDLER_NAME = "notes-handler"
NOTES_CALLBACK_HANDLER_NAME = "notes-callback-handler"
NOTES_SEARCH_MAX_RESULTS = 8
NOTES_LIST_HEADER = "Here are the matching notes:"
NOTES_NONE_FOUND_MESSAGE = 'I could not find any notes matching "{query}".'
NOTES_UNAVAILABLE_MESSAGE = (
    "⚠️ I could not reach Notion right now. Please try again in a moment."
)
NOTES_DELETE_CONFIRM_BUTTON_LABEL = "🗑️ Delete"
NOTES_DELETE_ALL_BUTTON_LABEL = "🗑️ Delete all"
NOTES_DELETE_KEEP_BUTTON_LABEL = "↩️ Keep"
NOTES_DELETE_SELECT_BUTTON_LABEL = "🗑️ {title}"
NOTES_DELETE_HINT = "Tap 🗑️ to remove a note:"
NOTES_DELETE_CONFIRM_PROMPT = 'Delete this note?\n\n"{title}"'
NOTES_DELETE_ALL_CONFIRM_PROMPT = (
    "Delete these {count} notes?\n\n{list}"
)
NOTES_DELETED_MESSAGE = '✅ Deleted from Notion: "{title}"'
NOTES_DELETED_ALL_MESSAGE = "✅ Deleted {count} notes from Notion."
NOTES_DELETE_DECLINED_MESSAGE = "👌 Kept in Notion."
NOTES_DELETE_FAILED_MESSAGE = (
    "⚠️ I could not delete that note. Nothing was removed, please try again."
)
NOTES_QUERY_UNCLEAR_MESSAGE = (
    "Which notes should I look for? For example: "
    '"do I have notes about Atomic Habits" or '
    '"remove notes about Atomic Habits".'
)

REMINDERS_HANDLER_NAME = "reminders-handler"
REMINDERS_CALLBACK_HANDLER_NAME = "reminders-callback-handler"
REMINDERS_FETCH_MAX = 500
REMINDERS_PREVIEW_LIMIT = 5
REMINDERS_SEARCH_MAX_RESULTS = 8
REMINDERS_NONE_FOUND_MESSAGE = 'I could not find any reminders matching "{query}".'
REMINDERS_NONE_OVERDUE_MESSAGE = "I could not find any overdue reminders."
REMINDERS_UNAVAILABLE_MESSAGE = (
    "⚠️ I could not reach Google Tasks right now. Please try again in a moment."
)
REMINDERS_QUERY_UNCLEAR_MESSAGE = (
    "Which reminder should I change? For example: "
    '"delete reminder buy milk", "complete reminder call Ann", or '
    '"rename reminder milk to buy oat milk".'
)
REMINDERS_UPDATE_MISSING_TITLE_MESSAGE = (
    "What should I rename it to? For example: "
    '"Meeting with Ann" or "Buy oat milk".'
)
REMINDERS_UPDATE_MISSING_DUE_MESSAGE = (
    "When should I set it for? For example: "
    '"tomorrow at 9:00", "Friday 15:30", or "2026-08-10 10:00".'
)
REMINDERS_UPDATE_DUE_UNCLEAR_MESSAGE = (
    "I could not understand that date/time. Try something like "
    '"tomorrow at 9:00" or "Friday 15:30".'
)
REMINDERS_ASK_NEW_TITLE_MESSAGE = 'What should I rename "{name}" to?'
REMINDERS_ASK_NEW_DUE_MESSAGE = (
    'When should I reschedule "{name}" for?\n'
    "Examples: tomorrow at 9:00, Friday 15:30, day after tomorrow 10:00."
)
REMINDERS_BROWSE_OVERDUE_INTRO = (
    "Yes — I found {total} overdue reminder{s}. Here are the latest {shown}:"
)
REMINDERS_BROWSE_LIST_INTRO = (
    "Yes — I found {total} reminder{s}. Here are the latest {shown}:"
)
REMINDERS_BROWSE_SEARCH_INTRO = (
    "I found {total} reminder{s} matching \"{query}\". Here are the latest {shown}:"
)
REMINDERS_BROWSE_FOOTER = (
    "Tap one to delete or edit it.\n"
    "If the one you want isn't here, just tell me something you remember "
    "from the title and I'll search for it."
)
REMINDERS_PICK_PROMPT = 'What should I do with "{name}"?'
REMINDERS_SELECT_LABEL = "📌 {title}"
REMINDERS_SELECT_COMPLETE_LABEL = "✅ {title}"
REMINDERS_SELECT_DELETE_LABEL = "🗑️ {title}"
REMINDERS_SELECT_UPDATE_LABEL = "✏️ {title}"
REMINDERS_SELECT_PROMPT = "Select which reminder to {action}:"
REMINDERS_ACTION_DELETE_LABEL = "🗑️ Delete"
REMINDERS_ACTION_RENAME_LABEL = "✏️ Rename"
REMINDERS_ACTION_RESCHEDULE_LABEL = "🕒 Reschedule"
REMINDERS_APPLY_ALL_BUTTON_LABEL = "🗑️ Delete all"
REMINDERS_CONFIRM_BUTTON_LABEL = "🗑️ Delete"
REMINDERS_CANCEL_BUTTON_LABEL = "↩️ Cancel"
REMINDERS_CANCELLED_MESSAGE = "👌 No changes made to Reminders."
REMINDERS_COMPLETED_MESSAGE = '✅ Completed in Google Tasks: "{name}"'
REMINDERS_DELETED_MESSAGE = '✅ Deleted from Google Tasks: "{name}"'
REMINDERS_DELETED_ALL_MESSAGE = "✅ Deleted {count} reminders from Google Tasks."
REMINDERS_DELETE_CONFIRM_PROMPT = 'Delete this reminder?\n\n"{name}"'
REMINDERS_DELETE_ALL_CONFIRM_PROMPT = (
    "Delete these {count} reminders?\n\n{list}"
)
REMINDERS_UPDATED_MESSAGE = '✅ Renamed in Google Tasks: "{old_name}" → "{new_name}"'
REMINDERS_RESCHEDULED_MESSAGE = (
    '✅ Rescheduled in Google Tasks: "{name}" → {when}'
)
REMINDERS_FAILED_MESSAGE = (
    "⚠️ I could not update that reminder. Nothing was changed, please try again."
)
REMINDERS_SEARCH_HINT_MESSAGE = (
    "I couldn't find a reminder matching \"{query}\". "
    "Tell me another word from the title and I'll try again."
)

CAPTURE_NOTE_BUTTON_LABEL = "📝 Note"
CAPTURE_TASK_BUTTON_LABEL = "✅ Reminder"
CAPTURE_EVENT_BUTTON_LABEL = "📅 Event"
CAPTURE_SPEND_BUTTON_LABEL = "💸 Add spend"
CAPTURE_FOLLOWUP_CHOOSE_BUTTON_MESSAGE = (
    "Please tap one of the buttons below to choose how to save it."
)

CAPTURE_TRIAGE_PROMPT = "How would you like to save this?"
CAPTURE_PREVIEW_DATE_LABEL = "📅 {when}"
CAPTURE_NOTE_SAVED_MESSAGE = "✅ Saved to Notion ({category_label}): {summary}"
CAPTURE_TASK_SAVED_MESSAGE = "✅ Saved to Google Tasks: {summary}"
CAPTURE_EVENT_SAVED_MESSAGE = "✅ Saved to Google Calendar: {summary}"
CAPTURE_NOTE_FAILED_MESSAGE = (
    "⚠️ I could not save that to Notion. Nothing was saved, please try again."
)
CAPTURE_NOTE_SCHEMA_FAILED_MESSAGE = (
    "⚠️ I couldn't save that spend to Notion — your Spends database may be "
    "missing required columns (Place, Type, Amount, Currency, Date). "
    "Please adjust your Notion table and try again."
)
CAPTURE_TASK_FAILED_MESSAGE = (
    "⚠️ I could not save that to Google Tasks. Nothing was saved, please try again."
)
CAPTURE_EVENT_FAILED_MESSAGE = (
    "⚠️ I could not add the event to Google Calendar. Nothing was saved, please try again."
)
CAPTURE_CONFIRMATION_EXPIRED_MESSAGE = (
    "⌛ This draft is no longer available. Please send the request again."
)
CAPTURE_REQUEST_UNCLEAR_MESSAGE = (
    "I could not work out what you want me to remember. "
    "Could you rephrase it, for example: \"Remember Ann's birthday Jan 31\"?"
)

AGENT_ROUTER_NAME = "agent-router"
AGENT_SAVE_SCHEMA_FAILED_MESSAGE = (
    "⚠️ I couldn't save that to Notion — your {category_label} database is "
    "missing columns I need. Please check its properties and try again."
)
AGENT_UNAVAILABLE_MESSAGE = (
    "⚠️ I couldn't work out what to do with that just now. Please try again in a moment."
)
