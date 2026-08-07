from enum import StrEnum


class Intent(StrEnum):
    CHAT = "chat"
    GREETING = "greeting"
    CREATE_EXPENSE = "create_expense"
    CREATE_TASK = "create_task"
    CREATE_EVENT = "create_event"
    CAPTURE = "capture"
    MANAGE_NOTES = "manage_notes"
    MANAGE_REMINDERS = "manage_reminders"
