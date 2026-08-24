"""The tool catalogue advertised to the model, derived from the argument models.

Schemas are generated rather than hand-written so the description the provider
sees and the validation the router applies can never drift apart. Two rewrites
turn a pydantic schema into something an OpenAI-compatible endpoint accepts in
strict mode: references are inlined, and every object is closed with all of its
properties required.
"""

from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from nova_agent.models.context import RequestContext
from nova_agent.models.message import IncomingMessage
from nova_agent.models.response import AgentResponse
from nova_agent.models.tools import (
    AgentToolName,
    CreateReminderArgs,
    ManageCalendarArgs,
    ManageRemindersArgs,
    SaveBookmarkArgs,
    SaveFitnessLogArgs,
    SaveIdeaArgs,
    SaveKnowledgeEntryArgs,
    SaveQuickNoteArgs,
    SaveSpendArgs,
    SaveTravelLogArgs,
    SearchNotesArgs,
    ToolArgs,
)

# Strict mode accepts a documented subset of JSON Schema; these two carry no
# meaning for the model and are rejected as unknown keywords.
_STRICT_UNSUPPORTED_KEYWORDS = ("default", "title")


@dataclass(frozen=True, slots=True)
class AgentTool:
    """One capability the router can hand to the model."""

    name: AgentToolName
    description: str
    args_model: type[ToolArgs]


@runtime_checkable
class ToolRegistry(Protocol):
    """Lookup from advertised tool name to the thing that runs it."""

    def resolve(self, name: str) -> "ToolExecutor | None":
        """Return the executor for ``name``, or ``None`` when nothing is registered."""
        ...


@runtime_checkable
class ToolExecutor(Protocol):
    """Runs one tool call. Receives the original message, not just the arguments.

    Handlers that own their own parsing — calendar, capture, reminders — need
    the untouched text; the arguments alone would be a lossy paraphrase.
    """

    async def execute(
        self,
        args: ToolArgs,
        message: IncomingMessage,
        context: RequestContext,
    ) -> AgentResponse:
        """Perform the tool's effect and describe the outcome to the user."""
        ...


AGENT_TOOLS: tuple[AgentTool, ...] = (
    AgentTool(
        name=AgentToolName.SAVE_SPEND,
        description=(
            "Log money the user spent, paid, bought or lent. Works in any language "
            "('spent', 'paid', 'потратил', 'отдал', 'potratil'). Use whenever a "
            "purchase and an amount are both present."
        ),
        args_model=SaveSpendArgs,
    ),
    AgentTool(
        name=AgentToolName.SAVE_IDEA,
        description=(
            "Save a product, app, feature or business idea the user came up with. "
            "Use only for inventive proposals, not for facts or observations."
        ),
        args_model=SaveIdeaArgs,
    ),
    AgentTool(
        name=AgentToolName.SAVE_BOOKMARK,
        description=(
            "Save a link the user wants to return to later. Requires an http(s) URL "
            "in the message."
        ),
        args_model=SaveBookmarkArgs,
    ),
    AgentTool(
        name=AgentToolName.SAVE_FITNESS_LOG,
        description=(
            "Record a workout, run, gym session or body metric the user just reported."
        ),
        args_model=SaveFitnessLogArgs,
    ),
    AgentTool(
        name=AgentToolName.SAVE_TRAVEL_LOG,
        description=(
            "Record trip plans: destinations, dates, itineraries, bookings, packing lists."
        ),
        args_model=SaveTravelLogArgs,
    ),
    AgentTool(
        name=AgentToolName.SAVE_KNOWLEDGE_ENTRY,
        description=(
            "Record reference material the user is learning or wants to look up later: "
            "explanations, how-tos, definitions, study notes."
        ),
        args_model=SaveKnowledgeEntryArgs,
    ),
    AgentTool(
        name=AgentToolName.SAVE_QUICK_NOTE,
        description=(
            "Save any other fact, thought, observation, code or password worth keeping. "
            "This is the catch-all: prefer it over guessing at a more specific tool."
        ),
        args_model=SaveQuickNoteArgs,
    ),
    AgentTool(
        name=AgentToolName.CREATE_REMINDER,
        description=(
            "The user wants to be reminded to do something, or described a task or "
            "to-do ('remind me to…', 'напомни…', 'не забудь…'). Takes no arguments: "
            "the app re-reads the message and asks the user how to save it."
        ),
        args_model=CreateReminderArgs,
    ),
    AgentTool(
        name=AgentToolName.SEARCH_NOTES,
        description=(
            "Look up or delete notes the user saved earlier ('do I have notes about X', "
            "'remove notes about X'). Never use this to save something new."
        ),
        args_model=SearchNotesArgs,
    ),
    AgentTool(
        name=AgentToolName.MANAGE_REMINDERS,
        description=(
            "Browse, rename, reschedule, complete or delete reminders that already "
            "exist ('show my reminders', 'delete reminder buy milk'). Takes no arguments."
        ),
        args_model=ManageRemindersArgs,
    ),
    AgentTool(
        name=AgentToolName.MANAGE_CALENDAR,
        description=(
            "Anything about the calendar: booking a meeting or event, checking the "
            "agenda, finding free slots, moving or cancelling an event. Takes no "
            "arguments — the app re-reads the message with its calendar parser."
        ),
        args_model=ManageCalendarArgs,
    ),
)

TOOLS_BY_NAME: dict[str, AgentTool] = {tool.name.value: tool for tool in AGENT_TOOLS}


def build_tool_schemas(*, strict: bool = True) -> list[dict[str, Any]]:
    """Render the catalogue in OpenAI's ``tools`` format."""
    return [
        {
            "type": "function",
            "function": {
                "name": tool.name.value,
                "description": tool.description,
                "parameters": build_parameters_schema(tool.args_model, strict=strict),
                **({"strict": True} if strict else {}),
            },
        }
        for tool in AGENT_TOOLS
    ]


def build_parameters_schema(
    args_model: type[ToolArgs],
    *,
    strict: bool = True,
) -> dict[str, Any]:
    """Turn one argument model into a provider-ready parameters schema."""
    schema = args_model.model_json_schema()
    definitions = schema.pop("$defs", {})
    # The class docstrings behind these are notes to maintainers, not guidance
    # for the model; the tool's own ``description`` is what should steer it.
    schema.pop("description", None)
    inlined = _inline_references(schema, definitions)
    return _close_objects(inlined) if strict else inlined


def _inline_references(node: Any, definitions: dict[str, Any]) -> Any:
    """Resolve ``$ref`` and single-branch ``allOf`` so no ``$defs`` section is needed."""
    if isinstance(node, list):
        return [_inline_references(item, definitions) for item in node]
    if not isinstance(node, dict):
        return node

    if "$ref" in node:
        siblings = {key: value for key, value in node.items() if key != "$ref"}
        target = definitions[node["$ref"].rsplit("/", maxsplit=1)[-1]]
        return {
            **_resolved_definition(target, definitions),
            **_inline_references(siblings, definitions),
        }

    branches = node.get("allOf")
    if isinstance(branches, list) and len(branches) == 1:
        siblings = {key: value for key, value in node.items() if key != "allOf"}
        return {
            **_resolved_definition(branches[0], definitions),
            **_inline_references(siblings, definitions),
        }

    return {key: _inline_references(value, definitions) for key, value in node.items()}


def _resolved_definition(target: dict[str, Any], definitions: dict[str, Any]) -> dict[str, Any]:
    """Inline a shared definition without its class docstring.

    An enum's ``description`` documents the Python type. Dropping it here lets
    the field's own ``description`` come through instead of being shadowed by,
    or concatenated with, prose about the workspace column.
    """
    resolved = _inline_references(target, definitions)
    if isinstance(resolved, dict):
        return {
            key: value
            for key, value in resolved.items()
            if key not in ("description", "title")
        }
    return resolved


def _close_objects(node: Any) -> Any:
    """Make every object closed and fully required, as strict mode demands.

    Optional arguments stay expressible because their schema already admits
    ``null``; listing them in ``required`` asks the model to be explicit about
    leaving them out rather than silently omitting a key.
    """
    if isinstance(node, list):
        return [_close_objects(item) for item in node]
    if not isinstance(node, dict):
        return node

    cleaned = {
        key: _close_objects(value)
        for key, value in node.items()
        if key not in _STRICT_UNSUPPORTED_KEYWORDS
    }
    properties = cleaned.get("properties")
    if isinstance(properties, dict):
        cleaned["type"] = "object"
        cleaned["additionalProperties"] = False
        cleaned["required"] = list(properties)
    return cleaned
