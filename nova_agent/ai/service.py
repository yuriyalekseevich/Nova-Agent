import json
import logging

from pydantic import ValidationError

from nova_agent.ai.prompts import build_agent_router_prompt
from nova_agent.ai.providers.base import AIProvider, ToolCall, ToolCallingAIProvider
from nova_agent.ai.tools import TOOLS_BY_NAME, ToolExecutor, ToolRegistry, build_tool_schemas
from nova_agent.config.constants import AGENT_ROUTER_NAME, AGENT_UNAVAILABLE_MESSAGE
from nova_agent.core.exceptions import AIProviderError
from nova_agent.models.context import RequestContext
from nova_agent.models.message import IncomingMessage
from nova_agent.models.response import AgentResponse
from nova_agent.models.tools import AgentToolName, SaveQuickNoteArgs, ToolArgs

logger = logging.getLogger(__name__)


class AIService:
    """The agent brain: decides what a message means and makes it happen.

    Everything the regex detector does not claim arrives here. The model picks
    one tool, this class validates the arguments against that tool's schema, and
    the matching executor performs the effect.

    Two things are deliberately never dropped. A message the model turns into an
    unusable tool call still becomes a Quick Note, because the user's words are
    worth more than our confidence about which database they belong in. And a
    message the model answers in prose stays prose — a question is not content.
    """

    def __init__(
        self,
        provider: AIProvider | ToolCallingAIProvider,
        tool_registry: ToolRegistry | None = None,
        *,
        strict_tools: bool = True,
    ) -> None:
        self._provider = provider
        self._tool_registry = tool_registry
        self._tool_schemas = build_tool_schemas(strict=strict_tools)

    async def ask(self, message: IncomingMessage, context: RequestContext) -> AgentResponse:
        """Plain conversation, no tools. Used by the chat path."""
        logger.debug("ai_service_request_started provider=%s", self._provider.name)
        text = await self._provider.generate(message=message, context=context)
        logger.debug("ai_service_request_finished provider=%s", self._provider.name)
        return AgentResponse(text=text, provider=self._provider.name)

    async def route(self, message: IncomingMessage, context: RequestContext) -> AgentResponse:
        """Pick a tool for ``message`` and run it, or answer the user directly."""
        if self._tool_registry is None:
            return await self.ask(message, context)

        logger.info("🧠 [Agent] Choosing a tool...")
        try:
            choice = await self._provider.choose_tool(
                system_prompt=build_agent_router_prompt(context.to_prompt_variables()),
                user_prompt=message.text,
                tools=self._tool_schemas,
            )
        except AIProviderError:
            # No tool was chosen, so we have no idea whether this was a note or a
            # question. Saying so beats guessing and writing a junk Notion row.
            logger.exception("❌ [Agent] Tool routing failed. user_text=%r", message.text)
            return _unavailable()

        if choice.tool_call is not None:
            return await self._run_tool(choice.tool_call, message, context)

        if choice.text:
            logger.info("🔀 [Agent] No tool matched — answering directly.")
            logger.debug("agent_route_chat_reply chars=%s", len(choice.text))
            return AgentResponse(text=choice.text, provider=self._provider.name)

        logger.warning("agent_route_empty_reply falling_back_to_quick_note")
        return await self._save_as_quick_note(message, context)

    async def _run_tool(
        self,
        tool_call: ToolCall,
        message: IncomingMessage,
        context: RequestContext,
    ) -> AgentResponse:
        tool = TOOLS_BY_NAME.get(tool_call.name.strip())
        if tool is None:
            logger.warning("agent_route_unknown_tool tool=%s", tool_call.name)
            return await self._save_as_quick_note(message, context)

        args = _parse_arguments(tool.args_model, tool_call.arguments)
        if args is None:
            logger.warning("agent_route_unusable_arguments tool=%s", tool_call.name)
            return await self._save_as_quick_note(message, context)

        executor = self._resolve(tool.name.value)
        if executor is None:
            return await self._save_as_quick_note(message, context)

        logger.info("🔀 [Agent] Tool selected: %s.", tool.name.value)
        logger.debug("agent_route_tool_selected tool=%s", tool.name.value)
        return await executor.execute(args, message, context)

    async def _save_as_quick_note(
        self,
        message: IncomingMessage,
        context: RequestContext,
    ) -> AgentResponse:
        """Last line of defence: keep the message rather than lose it."""
        executor = self._resolve(AgentToolName.SAVE_QUICK_NOTE.value)
        text = message.text.strip()
        if executor is None or not text:
            return _unavailable()

        logger.info("🔀 [Agent] Ambiguous message — saving to Quick Notes.")
        return await executor.execute(SaveQuickNoteArgs(note=text), message, context)

    def _resolve(self, name: str) -> ToolExecutor | None:
        return self._tool_registry.resolve(name) if self._tool_registry is not None else None


def _parse_arguments(args_model: type[ToolArgs], raw: str) -> ToolArgs | None:
    """Validate provider-supplied arguments, or report them unusable."""
    try:
        payload = json.loads(raw or "{}")
    except ValueError:
        logger.debug("agent_tool_arguments_not_json raw=%r", raw)
        return None
    if not isinstance(payload, dict):
        logger.debug("agent_tool_arguments_not_object raw=%r", raw)
        return None
    try:
        return args_model.model_validate(payload)
    except ValidationError as exc:
        logger.debug("agent_tool_arguments_invalid model=%s error=%s", args_model.__name__, exc)
        return None


def _unavailable() -> AgentResponse:
    return AgentResponse(text=AGENT_UNAVAILABLE_MESSAGE, provider=AGENT_ROUTER_NAME)
