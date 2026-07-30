from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from nova_agent.core.exceptions import ConfigurationError
from nova_agent.models.message import IncomingMessage


class ContextService:
    def __init__(self, timezone_name: str) -> None:
        try:
            self._timezone = ZoneInfo(timezone_name)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ConfigurationError(f"Unknown timezone '{timezone_name}'") from exc
        self._timezone_name = timezone_name

    async def build_context(self, message: IncomingMessage) -> dict[str, str]:
        # Placeholder for future memory, profile and RAG context stitching.
        now = datetime.now(self._timezone)
        return {
            "user_id": str(message.user_id),
            "chat_id": str(message.chat_id),
            "timezone": self._timezone_name,
            "current_datetime": now.isoformat(timespec="seconds"),
            "current_weekday": now.strftime("%A"),
        }
