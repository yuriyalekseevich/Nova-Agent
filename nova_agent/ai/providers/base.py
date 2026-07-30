from abc import ABC, abstractmethod

from nova_agent.models.context import RequestContext
from nova_agent.models.message import IncomingMessage


class AIProvider(ABC):
    @property
    @abstractmethod
    def name(self) -> str:
        """Provider name for tracing and response metadata."""

    @abstractmethod
    async def generate(self, message: IncomingMessage, context: RequestContext) -> str:
        """Generate a text response for a message."""
