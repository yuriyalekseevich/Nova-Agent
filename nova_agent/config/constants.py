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
CALENDAR_BOOK_NEXT_SLOT_BUTTON_LABEL = "🕒 Book Next Free Slot ({time})"
CALENDAR_CONFLICT_DECLINE_BUTTON_LABEL = "❌ Decline"

# How far ahead find_next_available_slot may search, and the step between candidates.
CALENDAR_NEXT_SLOT_SEARCH_DAYS = 2
CALENDAR_SLOT_STEP_SHORT_MINUTES = 30
CALENDAR_SLOT_STEP_LONG_MINUTES = 60

CALENDAR_EVENT_CREATED_MESSAGE = "✅ Event successfully added to your calendar!"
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
CALENDAR_REQUEST_UNCLEAR_MESSAGE = (
    "I could not work out the date and time for that event. "
    "Could you rephrase it, for example: 'Schedule a meeting with John tomorrow at 3 PM'?"
)
