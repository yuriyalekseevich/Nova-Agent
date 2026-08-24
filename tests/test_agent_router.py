"""How the brain behaves when the model is right, vague, or wrong.

The failure paths carry most of the weight here. A model that names a tool we
never advertised, or fills it with arguments that will not validate, must still
leave the user's message somewhere they can find it — but a model that decided
the message was a question must not have it filed as a note.
"""

from datetime import datetime, timezone

import pytest

from nova_agent.config.constants import AGENT_UNAVAILABLE_MESSAGE
from nova_agent.models.context import RequestContext
from nova_agent.models.message import IncomingMessage
from nova_agent.models.tools import AgentToolName, SaveQuickNoteArgs, SaveSpendArgs
from tests.agent_helpers import FakeToolProvider, RecordingExecutor, build_ai_service

CONTEXT = RequestContext(
    user_id=1,
    chat_id=1,
    current_datetime=datetime(2026, 8, 24, 12, 0, tzinfo=timezone.utc),
    timezone="Europe/Zagreb",
)
MESSAGE = IncomingMessage(user_id=1, chat_id=1, text="потратил 23 евро в Studenac на хлеб")


def _service(provider: FakeToolProvider, **executors):
    return build_ai_service(
        provider,
        {AgentToolName[name.upper()]: executor for name, executor in executors.items()},
    )


@pytest.mark.asyncio
async def test_a_tool_call_reaches_its_executor_with_validated_arguments() -> None:
    provider = FakeToolProvider(
        tool=AgentToolName.SAVE_SPEND,
        arguments='{"place": "Studenac", "amount": 23, "spend_type": "Grocery", "note": "bread"}',
    )
    spends = RecordingExecutor()
    service = _service(provider, save_spend=spends)

    response = await service.route(MESSAGE, CONTEXT)

    assert response.text == "recorded"
    args, message = spends.calls[0]
    assert isinstance(args, SaveSpendArgs)
    assert (args.place, args.amount, args.note) == ("Studenac", 23.0, "bread")
    assert message is MESSAGE


@pytest.mark.asyncio
async def test_the_session_clock_is_handed_to_the_model() -> None:
    provider = FakeToolProvider(tool=AgentToolName.SAVE_QUICK_NOTE, arguments='{"note": "x"}')
    service = _service(provider, save_quick_note=RecordingExecutor())

    await service.route(MESSAGE, CONTEXT)

    assert "2026-08-24" in provider.system_prompts[0]
    assert "Europe/Zagreb" in provider.system_prompts[0]
    assert provider.user_prompts == [MESSAGE.text]


@pytest.mark.asyncio
async def test_prose_is_returned_as_prose_and_saved_nowhere() -> None:
    provider = FakeToolProvider(text="Gravity bends spacetime.")
    quick_notes = RecordingExecutor()
    service = _service(provider, save_quick_note=quick_notes)

    response = await service.route(
        IncomingMessage(user_id=1, chat_id=1, text="how does gravity work?"),
        CONTEXT,
    )

    assert response.text == "Gravity bends spacetime."
    assert response.provider == "fake"
    assert quick_notes.calls == []


@pytest.mark.asyncio
async def test_an_unknown_tool_name_still_keeps_the_message() -> None:
    provider = FakeToolProvider(tool="save_horoscope", arguments="{}")
    quick_notes = RecordingExecutor()
    service = _service(provider, save_quick_note=quick_notes)

    response = await service.route(MESSAGE, CONTEXT)

    assert response.text == "recorded"
    args, _ = quick_notes.calls[0]
    assert isinstance(args, SaveQuickNoteArgs)
    assert args.note == MESSAGE.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "arguments",
    [
        "not json at all",
        "[1, 2, 3]",
        '{"amount": "twenty three"}',
        '{"place": "Studenac", "amount": 23, "spend_type": "Groceries"}',
    ],
)
async def test_arguments_the_schema_rejects_fall_back_to_quick_notes(arguments: str) -> None:
    provider = FakeToolProvider(tool=AgentToolName.SAVE_SPEND, arguments=arguments)
    quick_notes = RecordingExecutor()
    service = _service(provider, save_spend=RecordingExecutor(), save_quick_note=quick_notes)

    response = await service.route(MESSAGE, CONTEXT)

    assert response.text == "recorded"
    args, _ = quick_notes.calls[0]
    assert args.note == MESSAGE.text


@pytest.mark.asyncio
async def test_an_advertised_tool_with_no_executor_falls_back_to_quick_notes() -> None:
    provider = FakeToolProvider(tool=AgentToolName.SAVE_FITNESS_LOG, arguments='{"workout": "Legs"}')
    quick_notes = RecordingExecutor()
    service = _service(provider, save_quick_note=quick_notes)

    response = await service.route(MESSAGE, CONTEXT)

    assert response.text == "recorded"
    assert quick_notes.calls[0][0].note == MESSAGE.text


@pytest.mark.asyncio
async def test_an_empty_answer_is_treated_as_ambiguous_content() -> None:
    provider = FakeToolProvider(text="")
    quick_notes = RecordingExecutor()
    service = _service(provider, save_quick_note=quick_notes)

    response = await service.route(MESSAGE, CONTEXT)

    assert response.text == "recorded"
    assert quick_notes.calls[0][0].note == MESSAGE.text


@pytest.mark.asyncio
async def test_a_provider_outage_says_so_rather_than_inventing_a_note() -> None:
    provider = FakeToolProvider(fail=True)
    quick_notes = RecordingExecutor()
    service = _service(provider, save_quick_note=quick_notes)

    response = await service.route(MESSAGE, CONTEXT)

    assert response.text == AGENT_UNAVAILABLE_MESSAGE
    assert quick_notes.calls == []


@pytest.mark.asyncio
async def test_every_advertised_tool_is_offered_to_the_model() -> None:
    provider = FakeToolProvider(text="hi")
    service = _service(provider)

    await service.route(MESSAGE, CONTEXT)

    offered = {tool["function"]["name"] for tool in provider.advertised_tools}
    assert offered == {name.value for name in AgentToolName}


@pytest.mark.asyncio
async def test_without_a_registry_the_service_is_a_plain_chat_client() -> None:
    from nova_agent.ai.service import AIService

    provider = FakeToolProvider(text="chat reply")
    service = AIService(provider=provider)

    response = await service.route(MESSAGE, CONTEXT)

    assert response.text == "chat reply"
    assert provider.user_prompts == []
