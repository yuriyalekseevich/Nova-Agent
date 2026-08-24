from datetime import datetime
from typing import Protocol, runtime_checkable


@runtime_checkable
class BaseTasksService(Protocol):
    """Capability for persisting a captured task to a cloud task list."""

    async def create_task(self, title: str, due_date: datetime | None = None) -> bool:
        """Create a task. Returns ``True`` on success, ``False`` on failure."""
        ...
