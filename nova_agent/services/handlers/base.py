from typing import Protocol, runtime_checkable

from nova_agent.models.context import RequestContext
from nova_agent.models.message import IncomingMessage
from nova_agent.models.response import AgentResponse


@runtime_checkable
class IntentHandler(Protocol):
    """Contract for anything the router can dispatch a classified message to."""

    async def handle(self, message: IncomingMessage, context: RequestContext) -> AgentResponse:
        """Answer a message whose intent this handler is registered for."""
        ...
