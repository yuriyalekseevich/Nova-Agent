from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from nova_agent.models.context import RequestContext
from nova_agent.models.message import IncomingMessage


@dataclass(frozen=True, slots=True)
class ToolCall:
    """One tool the model asked us to run, with arguments still unparsed.

    ``arguments`` stays a raw JSON string because validating it is the caller's
    job: the provider has no opinion on which schema applies to which name.
    """

    name: str
    arguments: str


@dataclass(frozen=True, slots=True)
class ToolChoice:
    """What the model did with a tool-enabled turn.

    Exactly one of the two is meaningful: a model that calls a tool has nothing
    to say yet, and a model that answers in prose declined every tool. Keeping
    both on one object lets the router tell "chose to chat" apart from "the call
    produced nothing at all", which are handled very differently.
    """

    tool_call: ToolCall | None = None
    text: str = ""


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


@runtime_checkable
class ToolCallingAIProvider(Protocol):
    """Providers that can pick a tool for a message.

    Separate from ``StructuredAIProvider`` because the failure modes differ: a
    tool call is a routing decision, so the router needs the exception rather
    than a fallback sentence it would have to guess the meaning of.
    """

    @property
    def name(self) -> str:
        """Provider name for tracing and response metadata."""
        ...

    async def choose_tool(
        self,
        system_prompt: str,
        user_prompt: str,
        tools: Sequence[dict[str, Any]],
    ) -> ToolChoice:
        """Let the model call one of ``tools`` or answer in prose.

        Raises:
            AIProviderError: the provider failed or returned nothing usable.
        """
        ...
