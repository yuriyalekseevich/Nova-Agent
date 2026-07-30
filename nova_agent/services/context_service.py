from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from nova_agent.core.exceptions import ConfigurationError
from nova_agent.models.context import RequestContext
from nova_agent.models.message import IncomingMessage


class ContextService:
    def __init__(self, timezone_name: str) -> None:
        try:
            self._timezone = ZoneInfo(timezone_name)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ConfigurationError(f"Unknown timezone '{timezone_name}'") from exc
        self._timezone_name = timezone_name

    async def build_context(self, message: IncomingMessage) -> RequestContext:
        return await self.build_context_for(user_id=message.user_id, chat_id=message.chat_id)

    async def build_context_for(self, user_id: int, chat_id: int) -> RequestContext:
        """Build a context for an interaction that carries no message text.

        Button presses need the same clock and timezone as a typed message, so
        both entry points share this one implementation.
        """
        # Placeholder for future memory, profile and RAG context stitching.
        return RequestContext(
            user_id=user_id,
            chat_id=chat_id,
            current_datetime=datetime.now(self._timezone),
            timezone=self._timezone_name,
        )
