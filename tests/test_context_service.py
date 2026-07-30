import pytest

from nova_agent.core.exceptions import ConfigurationError
from nova_agent.models.context import RequestContext
from nova_agent.models.message import IncomingMessage
from nova_agent.services.context_service import ContextService


@pytest.mark.asyncio
async def test_build_context_returns_typed_timezone_aware_context() -> None:
    service = ContextService(timezone_name="Europe/Kyiv")

    context = await service.build_context(IncomingMessage(user_id=5, chat_id=6, text="hi there"))

    assert isinstance(context, RequestContext)
    assert (context.user_id, context.chat_id) == (5, 6)
    assert context.timezone == "Europe/Kyiv"
    assert context.current_datetime.utcoffset() is not None


def test_unknown_timezone_fails_fast() -> None:
    with pytest.raises(ConfigurationError):
        ContextService(timezone_name="Mars/Olympus")
