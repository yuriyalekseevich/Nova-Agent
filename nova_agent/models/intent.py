from enum import StrEnum


class Intent(StrEnum):
    """The shortcuts ``IntentDetector`` can take before the agent brain runs.

    Deliberately small. Anything that needs the model to understand it is a tool
    call, not an intent, so this enum only names the routes a regex can claim
    with confidence.
    """

    CHAT = "chat"
    GREETING = "greeting"
    CREATE_EVENT = "create_event"
    MANAGE_REMINDERS = "manage_reminders"
