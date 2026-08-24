import logging
from collections.abc import Mapping

from nova_agent.ai.tools import ToolExecutor
from nova_agent.models.tools import AgentToolName

logger = logging.getLogger(__name__)


class ToolExecutorRegistry:
    """Immutable tool-to-executor lookup built once during composition.

    ``resolve`` returns ``None`` rather than raising for an unknown name: the
    model can hallucinate a tool that was never advertised, and the router
    answers that by falling back to Quick Notes instead of losing the message.
    """

    def __init__(self, executors: Mapping[AgentToolName, ToolExecutor]) -> None:
        self._executors: dict[str, ToolExecutor] = {
            name.value: executor for name, executor in executors.items()
        }

    @property
    def registered_tools(self) -> tuple[str, ...]:
        return tuple(self._executors)

    def resolve(self, name: str) -> ToolExecutor | None:
        executor = self._executors.get(name.strip())
        if executor is None:
            logger.warning("agent_tool_executor_missing tool=%s", name)
        return executor
