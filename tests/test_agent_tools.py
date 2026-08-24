"""The tool catalogue is a contract with a third party we cannot test against.

These checks stand in for that: the schema must stay inside the subset strict
mode accepts, and every advertised tool must have a name the router can resolve
and arguments the router can validate.
"""

import json

import pytest
from pydantic import ValidationError

from nova_agent.ai.tools import (
    AGENT_TOOLS,
    TOOLS_BY_NAME,
    build_parameters_schema,
    build_tool_schemas,
)
from nova_agent.models.notion import SpendType
from nova_agent.models.tools import (
    AgentToolName,
    CreateReminderArgs,
    SaveQuickNoteArgs,
    SaveSpendArgs,
    SearchNotesArgs,
)


def _walk(node):
    yield node
    if isinstance(node, dict):
        for value in node.values():
            yield from _walk(value)
    elif isinstance(node, list):
        for item in node:
            yield from _walk(item)


def test_every_tool_name_is_advertised_exactly_once() -> None:
    names = [tool.name for tool in AGENT_TOOLS]

    assert len(names) == len(set(names))
    assert set(names) == set(AgentToolName)
    assert set(TOOLS_BY_NAME) == {name.value for name in AgentToolName}


def test_schemas_carry_no_unresolved_references() -> None:
    """Inlining matters: a stray ``$ref`` points at a ``$defs`` we removed."""
    blob = json.dumps(build_tool_schemas(strict=True))

    assert "$ref" not in blob
    assert "$defs" not in blob
    assert "allOf" not in blob


def test_strict_schemas_close_every_object_and_require_every_property() -> None:
    for schema in build_tool_schemas(strict=True):
        parameters = schema["function"]["parameters"]
        assert schema["function"]["strict"] is True
        for node in _walk(parameters):
            if isinstance(node, dict) and isinstance(node.get("properties"), dict):
                assert node["additionalProperties"] is False
                assert set(node["required"]) == set(node["properties"])


def test_strict_schemas_avoid_keywords_the_subset_rejects() -> None:
    for node in _walk(build_tool_schemas(strict=True)):
        if isinstance(node, dict):
            assert "default" not in node
            assert "const" not in node


def test_field_descriptions_survive_and_class_docstrings_do_not() -> None:
    spend = build_parameters_schema(SaveSpendArgs, strict=True)
    reminder = build_parameters_schema(CreateReminderArgs, strict=True)

    assert spend["properties"]["place"]["description"].startswith("Shop or service")
    assert spend["properties"]["spend_type"]["description"] == "Closest spending category."
    # The enum's own docstring would otherwise shadow the field description.
    assert spend["properties"]["spend_type"]["enum"] == [t.value for t in SpendType]
    assert "description" not in reminder


def test_non_strict_schemas_keep_optional_arguments_optional() -> None:
    schema = build_parameters_schema(SaveSpendArgs, strict=False)

    assert set(schema["required"]) == {"place", "amount", "spend_type"}


def test_optional_arguments_are_nullable_so_strict_mode_can_require_them() -> None:
    schema = build_parameters_schema(SaveSpendArgs, strict=True)
    branches = schema["properties"]["spend_date"]["anyOf"]

    assert {"type": "null"} in branches


def test_argument_models_reject_what_the_workspace_cannot_store() -> None:
    with pytest.raises(ValidationError):
        SaveSpendArgs(place="Studenac", amount=10, spend_type="Groceries")
    with pytest.raises(ValidationError):
        SaveSpendArgs(place="Studenac", amount=-1, spend_type=SpendType.GROCERY)
    with pytest.raises(ValidationError):
        SaveQuickNoteArgs(note="")
    with pytest.raises(ValidationError):
        SearchNotesArgs(query="")


def test_argument_models_ignore_extra_keys_the_model_invents() -> None:
    args = SaveQuickNoteArgs(note="Buy milk", confidence=0.9)

    assert args.note == "Buy milk"
    assert not hasattr(args, "confidence")
