"""Shared test doubles for the tool-calling agent brain."""

from nova_agent.ai.providers.base import ToolCall, ToolChoice
from nova_agent.ai.service import AIService
from nova_agent.core.exceptions import AIProviderError
from nova_agent.models.context import RequestContext
from nova_agent.models.message import IncomingMessage
from nova_agent.models.response import AgentResponse
from nova_agent.models.tools import AgentToolName, ToolArgs
from nova_agent.services.agent.registry import ToolExecutorRegistry


class FakeToolProvider:
    """Answers every routing call with the same scripted decision."""

    def __init__(
        self,
        *,
        tool: AgentToolName | str | None = None,
        arguments: str = "{}",
        text: str = "",
        fail: bool = False,
    ) -> None:
        self._tool = tool.value if isinstance(tool, AgentToolName) else tool
        self._arguments = arguments
        self._text = text
        self._fail = fail
        self.tool_calls: list[str] = []
        self.system_prompts: list[str] = []
        self.user_prompts: list[str] = []
        self.advertised_tools: list[dict] = []

    @property
    def name(self) -> str:
        return "fake"

    async def generate(self, message: IncomingMessage, context: RequestContext) -> str:
        _ = (message, context)
        return self._text or "chat reply"

    async def choose_tool(self, system_prompt, user_prompt, tools) -> ToolChoice:
        self.system_prompts.append(system_prompt)
        self.user_prompts.append(user_prompt)
        self.advertised_tools = list(tools)
        if self._fail:
            raise AIProviderError("boom")
        if self._tool is None:
            return ToolChoice(text=self._text)
        self.tool_calls.append(self._tool)
        return ToolChoice(tool_call=ToolCall(name=self._tool, arguments=self._arguments))


class RecordingExecutor:
    """Captures what it was asked to do and reports success."""

    def __init__(self, provider_name: str = "recording-executor") -> None:
        self.calls: list[tuple[ToolArgs, IncomingMessage]] = []
        self._provider_name = provider_name

    async def execute(
        self,
        args: ToolArgs,
        message: IncomingMessage,
        context: RequestContext,
    ) -> AgentResponse:
        _ = context
        self.calls.append((args, message))
        return AgentResponse(text="recorded", provider=self._provider_name)


class HandlerExecutor:
    """Adapts a plain intent handler to the tool-executor protocol."""

    def __init__(self, handler) -> None:
        self._handler = handler

    async def execute(
        self,
        args: ToolArgs,
        message: IncomingMessage,
        context: RequestContext,
    ) -> AgentResponse:
        _ = args
        return await self._handler.handle(message=message, context=context)


def build_ai_service(provider: FakeToolProvider, executors: dict) -> AIService:
    """Wire a brain with only the tools a test cares about."""
    return AIService(
        provider=provider,
        tool_registry=ToolExecutorRegistry(executors=executors),
        strict_tools=False,
    )
