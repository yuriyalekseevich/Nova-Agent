import json

import pytest

from nova_agent.models.context import RequestContext
from nova_agent.services.router.classifier import IntentClassifier, IntentType


class FakeStructuredProvider:
    def __init__(self, payload: dict[str, str]) -> None:
        self._payload = payload
        self.calls: list[tuple[str, str]] = []

    @property
    def name(self) -> str:
        return "fake"

    async def complete_json(self, system_prompt: str, user_prompt: str) -> str:
        self.calls.append((system_prompt, user_prompt))
        return json.dumps(self._payload)


@pytest.fixture
def context() -> RequestContext:
    from datetime import datetime
    from zoneinfo import ZoneInfo

    return RequestContext(
        user_id=1,
        chat_id=1,
        timezone="Europe/Kyiv",
        current_datetime=datetime(2026, 8, 14, 12, 0, tzinfo=ZoneInfo("Europe/Kyiv")),
    )


@pytest.mark.asyncio
async def test_classifier_spends_intent(context: RequestContext) -> None:
    provider = FakeStructuredProvider({"intent": "spends"})
    classifier = IntentClassifier(provider=provider)
    result = await classifier.classify("I spent 30 euro on fuel", context)
    assert result is IntentType.SPENDS


@pytest.mark.asyncio
async def test_classifier_calendar_intent(context: RequestContext) -> None:
    provider = FakeStructuredProvider({"intent": "calendar"})
    classifier = IntentClassifier(provider=provider)
    result = await classifier.classify("book a meeting tomorrow at 15:00", context)
    assert result is IntentType.CALENDAR


@pytest.mark.asyncio
async def test_classifier_idea_intent(context: RequestContext) -> None:
    provider = FakeStructuredProvider({"intent": "idea"})
    classifier = IntentClassifier(provider=provider)
    result = await classifier.classify("I have an app idea for fitness tracking", context)
    assert result is IntentType.IDEA


@pytest.mark.asyncio
async def test_classifier_quick_note_intent(context: RequestContext) -> None:
    provider = FakeStructuredProvider({"intent": "quick_note"})
    classifier = IntentClassifier(provider=provider)
    result = await classifier.classify("people think more when it is cool", context)
    assert result is IntentType.QUICK_NOTE


@pytest.mark.asyncio
async def test_classifier_regex_fallback_on_provider_failure(context: RequestContext) -> None:
    class FailingProvider:
        @property
        def name(self) -> str:
            return "fail"

        async def complete_json(self, system_prompt: str, user_prompt: str) -> str:
            raise RuntimeError("network down")

    classifier = IntentClassifier(provider=FailingProvider())
    assert await classifier.classify("потратил 23 евро в Studenac", context) is IntentType.SPENDS
    assert await classifier.classify("забронируй встречу в понедельник", context) is IntentType.CALENDAR
    assert await classifier.classify("у меня появилась идея", context) is IntentType.IDEA
    assert await classifier.classify("люди больше думают когда прохладно", context) is IntentType.QUICK_NOTE
