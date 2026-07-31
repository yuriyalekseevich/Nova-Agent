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

NOTES_HANDLER_NAME = "notes-handler"
NOTES_CALLBACK_HANDLER_NAME = "notes-callback-handler"
NOTES_SEARCH_MAX_RESULTS = 8
NOTES_LIST_HEADER = "Here are the matching Apple Notes:"
NOTES_NONE_FOUND_MESSAGE = 'I could not find any Apple Notes matching "{query}".'
NOTES_UNAVAILABLE_MESSAGE = (
    "⚠️ I could not reach Apple Notes right now. Please try again on this Mac."
)
NOTES_DELETE_CONFIRM_BUTTON_LABEL = "🗑️ Delete"
NOTES_DELETE_ALL_BUTTON_LABEL = "🗑️ Delete all"
NOTES_DELETE_KEEP_BUTTON_LABEL = "↩️ Keep"
NOTES_DELETE_SELECT_BUTTON_LABEL = "🗑️ {title}"
NOTES_DELETE_HINT = "Tap 🗑️ to remove a note:"
NOTES_DELETE_CONFIRM_PROMPT = 'Delete this Apple Note?\n\n"{title}"'
NOTES_DELETE_ALL_CONFIRM_PROMPT = (
    "Delete these {count} Apple Notes?\n\n{list}"
)
NOTES_DELETED_MESSAGE = '✅ Deleted from Apple Notes: "{title}"'
NOTES_DELETED_ALL_MESSAGE = "✅ Deleted {count} notes from Apple Notes."
NOTES_DELETE_DECLINED_MESSAGE = "👌 Kept in Apple Notes."
NOTES_DELETE_FAILED_MESSAGE = (
    "⚠️ I could not delete that note. Nothing was removed, please try again."
)
NOTES_QUERY_UNCLEAR_MESSAGE = (
    "Which notes should I look for? For example: "
    '"do I have notes about Atomic Habits" or '
    '"remove notes about Atomic Habits".'
)

CAPTURE_NOTE_BUTTON_LABEL = "📝 Note"
CAPTURE_TASK_BUTTON_LABEL = "✅ Task"
CAPTURE_EVENT_BUTTON_LABEL = "📅 Event"

CAPTURE_TRIAGE_PROMPT = "How would you like to save this?"
CAPTURE_DATE_FOUND_LABEL = "Date found: {when}"
CAPTURE_NOTE_SAVED_MESSAGE = "✅ Saved to Apple Notes: {summary}"
CAPTURE_TASK_SAVED_MESSAGE = "✅ Saved to Google Tasks: {summary}"
CAPTURE_EVENT_SAVED_MESSAGE = "✅ Saved to Google Calendar: {summary}"
CAPTURE_NOTE_FAILED_MESSAGE = (
    "⚠️ I could not save that to Apple Notes. Nothing was saved, please try again."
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
