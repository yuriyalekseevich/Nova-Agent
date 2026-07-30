from typing import Protocol, runtime_checkable

from nova_agent.models.callback import IncomingCallback
from nova_agent.models.context import RequestContext
from nova_agent.models.response import AgentResponse


@runtime_checkable
class CallbackHandler(Protocol):
    """Contract for anything the callback router can dispatch a button press to."""

    async def handle(self, callback: IncomingCallback, context: RequestContext) -> AgentResponse:
        """Act on a button press and return the text that replaces the message."""
        ...
