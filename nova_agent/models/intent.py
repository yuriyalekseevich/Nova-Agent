from enum import StrEnum


class Intent(StrEnum):
    CHAT = "chat"
    CREATE_EXPENSE = "create_expense"
    CREATE_TASK = "create_task"
    CREATE_EVENT = "create_event"
