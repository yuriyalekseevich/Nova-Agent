from abc import ABC, abstractmethod
from typing import Protocol, runtime_checkable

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


@runtime_checkable
class StructuredAIProvider(Protocol):
    """Providers that can answer with machine-readable JSON.

    Kept separate from ``AIProvider`` so extraction consumers depend only on the
    capability they need, and so a chat-only provider stays valid. Unlike
    ``generate``, implementations must raise instead of returning fallback prose:
    a caller parsing JSON cannot do anything useful with an apology.
    """

    @property
    def name(self) -> str:
        """Provider name for tracing and response metadata."""
        ...

    async def complete_json(self, system_prompt: str, user_prompt: str) -> str:
        """Return a JSON document answering ``user_prompt``.

        Raises:
            AIProviderError: the provider failed or returned no content.
        """
        ...
