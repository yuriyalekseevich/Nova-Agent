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
