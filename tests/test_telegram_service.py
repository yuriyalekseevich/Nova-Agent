import pytest

from nova_agent.models.context import RequestContext
from nova_agent.models.intent import Intent
from nova_agent.models.message import IncomingMessage
from nova_agent.models.response import AgentResponse
from nova_agent.services.callback_router import CallbackRouterService
from nova_agent.services.callbacks.registry import CallbackHandlerRegistry
from nova_agent.services.context_service import ContextService
from nova_agent.services.handlers.registry import IntentHandlerRegistry
from nova_agent.services.intent_detector import IntentDetector
from nova_agent.services.message_router import MessageRouterService
from nova_agent.models.tools import AgentToolName
from nova_agent.stt.service import SttService
from nova_agent.telegram.service import TelegramService
from tests.agent_helpers import FakeToolProvider, HandlerExecutor, build_ai_service

TRANSCRIPT = "добавь заметку что мне нужно повторить flutter"


class _RecordingHandler:
    def __init__(self) -> None:
        self.texts: list[str] = []

    async def handle(self, message: IncomingMessage, context: RequestContext) -> AgentResponse:
        _ = context
        self.texts.append(message.text)
        return AgentResponse(text=f"handled:{message.text}", provider="recording-handler")


class _FakeSttProvider:
    def __init__(self, transcript: str) -> None:
        self._transcript = transcript

    @property
    def name(self) -> str:
        return "fake_stt"

    async def transcribe(self, audio_bytes: bytes, filename: str) -> str | None:
        _ = (audio_bytes, filename)
        return self._transcript


def _build_service(handler: _RecordingHandler, transcript: str) -> TelegramService:
    return TelegramService(
        router=MessageRouterService(
            context_service=ContextService(timezone_name="Europe/Kyiv"),
            intent_detector=IntentDetector(),
            handler_registry=IntentHandlerRegistry(
                handlers={Intent.GREETING: handler},
                fallback_handler=handler,
            ),
            ai_service=build_ai_service(
                FakeToolProvider(
                    tool=AgentToolName.SAVE_QUICK_NOTE,
                    arguments='{"note": "repeat flutter"}',
                ),
                {AgentToolName.SAVE_QUICK_NOTE: HandlerExecutor(handler)},
            ),
        ),
        stt_service=SttService(provider=_FakeSttProvider(transcript)),
        callback_router=CallbackRouterService(
            context_service=ContextService(timezone_name="Europe/Kyiv"),
            handler_registry=CallbackHandlerRegistry(handlers={}),
        ),
    )


@pytest.mark.asyncio
async def test_voice_transcript_uses_the_same_process_as_text() -> None:
    handler = _RecordingHandler()
    service = _build_service(handler, TRANSCRIPT)

    spoken = await service.process_voice_message(
        user_id=1,
        chat_id=1,
        audio_bytes=b"ogg-bytes",
        filename="voice.ogg",
    )
    typed = await service.process_message(user_id=1, chat_id=1, text=TRANSCRIPT)

    assert spoken is not None
    assert spoken.text == typed.text == f"handled:{TRANSCRIPT}"
    assert handler.texts == [TRANSCRIPT, TRANSCRIPT]
