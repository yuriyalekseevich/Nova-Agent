"""End-to-end cover for the confirmation loop, from a typed message to a written event.

Only the AI provider and the Google transport are doubled; intent detection,
context building, routing, the parser, the store and both handlers are real, so
this is what catches wiring mistakes that unit tests cannot see.
"""

import json
from typing import Any

import pytest

from nova_agent.config.constants import (
    CALENDAR_EVENT_CANCELLED_MESSAGE,
    CALENDAR_EVENT_CREATED_MESSAGE,
)
from nova_agent.models.callback import CallbackAction, parse_callback_data
from nova_agent.models.context import RequestContext
from nova_agent.models.intent import Intent
from nova_agent.models.message import IncomingMessage
from nova_agent.models.response import AgentResponse
from nova_agent.services.calendar.agenda_memory import LastAgendaStore
from nova_agent.services.calendar.deletion_state import PendingDeletionStore
from nova_agent.services.calendar.handlers import CalendarCallbackHandler, CalendarHandler
from nova_agent.services.calendar.parser import AICalendarRequestParser
from nova_agent.services.calendar.service import GoogleCalendarService
from nova_agent.services.calendar.state import PendingEventStore
from nova_agent.services.callback_router import CallbackRouterService
from nova_agent.services.callbacks.registry import CallbackHandlerRegistry
from nova_agent.services.context_service import ContextService
from nova_agent.services.handlers.base import IntentHandler
from nova_agent.services.handlers.registry import IntentHandlerRegistry
from nova_agent.services.intent_detector import IntentDetector
from nova_agent.services.message_router import MessageRouterService
from nova_agent.models.tools import AgentToolName
from tests.agent_helpers import FakeToolProvider, HandlerExecutor, build_ai_service

USER_ID = 42
CHAT_ID = 77
CALENDAR_ID = "primary"
BOOKING_REQUEST = "Schedule a meeting with John tomorrow at 15:00"

EXTRACTION_REPLY = json.dumps(
    {
        "action": "create_event",
        "summary": "Meeting with John",
        "start": "2026-07-31T15:00:00",
        "end": "2026-07-31T16:00:00",
        "description": None,
        "clarification": None,
    }
)


class _StubStructuredProvider:
    @property
    def name(self) -> str:
        return "stub"

    async def complete_json(self, system_prompt: str, user_prompt: str) -> str:
        _ = (system_prompt, user_prompt)
        return EXTRACTION_REPLY


class _FakeRequest:
    def __init__(self, result: dict[str, Any]) -> None:
        self._result = result

    def execute(self) -> dict[str, Any]:
        return self._result


class _FakeFreeBusy:
    def __init__(self, busy: list[dict[str, str]] | None = None) -> None:
        self._busy = busy or []

    def query(self, *, body: dict[str, Any]) -> _FakeRequest:
        _ = body
        return _FakeRequest({"calendars": {CALENDAR_ID: {"busy": self._busy}}})


class _FakeEvents:
    def __init__(self) -> None:
        self.inserted: list[dict[str, Any]] = []
        self.listed: list[dict[str, Any]] = []
        self.deleted: list[str] = []

    def insert(self, *, calendarId: str, body: dict[str, Any]) -> _FakeRequest:  # noqa: N803
        _ = calendarId
        self.inserted.append(body)
        return _FakeRequest({"id": "evt-1", "htmlLink": "https://calendar.google.com/evt-1"})

    def list(  # noqa: A003
        self,
        *,
        calendarId: str,  # noqa: N803
        timeMin: str,  # noqa: N803
        timeMax: str,  # noqa: N803
        singleEvents: bool = True,  # noqa: N803
        orderBy: str = "startTime",  # noqa: N803
        q: str | None = None,
        maxResults: int = 50,  # noqa: N803
    ) -> _FakeRequest:
        self.listed.append(
            {
                "calendarId": calendarId,
                "timeMin": timeMin,
                "timeMax": timeMax,
                "singleEvents": singleEvents,
                "orderBy": orderBy,
                "q": q,
                "maxResults": maxResults,
            }
        )
        return _FakeRequest({"items": []})

    def delete(self, *, calendarId: str, eventId: str) -> _FakeRequest:  # noqa: N803
        _ = calendarId
        self.deleted.append(eventId)
        return _FakeRequest({})


class _FakeCalendarApiClient:
    def __init__(self, events: _FakeEvents, freebusy: _FakeFreeBusy | None = None) -> None:
        self._events = events
        self._freebusy = freebusy or _FakeFreeBusy()

    def freebusy(self) -> _FakeFreeBusy:
        return self._freebusy

    def events(self) -> _FakeEvents:
        return self._events


class _StubChatHandler:
    async def handle(self, message: IncomingMessage, context: RequestContext) -> AgentResponse:
        _ = (message, context)
        return AgentResponse(text="chat", provider="stub-chat")


def _build_stack(
    busy: list[dict[str, str]] | None = None,
) -> tuple[MessageRouterService, CallbackRouterService, _FakeEvents]:
    events = _FakeEvents()
    client = _FakeCalendarApiClient(events, freebusy=_FakeFreeBusy(busy))
    calendar_service = GoogleCalendarService(
        credentials_path="ignored.json",
        calendar_id=CALENDAR_ID,
        client_factory=lambda: client,
    )
    pending_events = PendingEventStore()
    pending_deletions = PendingDeletionStore()
    agenda_memory = LastAgendaStore()
    context_service = ContextService(timezone_name="Europe/Kyiv")

    calendar_handler = CalendarHandler(
        parser=AICalendarRequestParser(provider=_StubStructuredProvider()),
        calendar_service=calendar_service,
        pending_events=pending_events,
        pending_deletions=pending_deletions,
        agenda_memory=agenda_memory,
    )
    chat_handler = _StubChatHandler()
    handlers: dict[Intent, IntentHandler] = {
        Intent.CHAT: chat_handler,
        Intent.CREATE_EVENT: calendar_handler,
    }
    message_router = MessageRouterService(
        context_service=context_service,
        intent_detector=IntentDetector(),
        handler_registry=IntentHandlerRegistry(handlers=handlers, fallback_handler=chat_handler),
        # Whichever way a calendar message arrives — matched by the regex
        # shortcut or chosen as a tool by the brain — it must land on the same
        # handler with the same text.
        ai_service=build_ai_service(
            FakeToolProvider(tool=AgentToolName.MANAGE_CALENDAR),
            {AgentToolName.MANAGE_CALENDAR: HandlerExecutor(calendar_handler)},
        ),
    )

    callback_handler = CalendarCallbackHandler(
        calendar_service=calendar_service,
        pending_events=pending_events,
        pending_deletions=pending_deletions,
        agenda_memory=agenda_memory,
    )
    callback_router = CallbackRouterService(
        context_service=context_service,
        handler_registry=CallbackHandlerRegistry(
            handlers={
                CallbackAction.CALENDAR_APPROVE: callback_handler,
                CallbackAction.CALENDAR_APPROVE_OVERLAP: callback_handler,
                CallbackAction.CALENDAR_FIND_ALTERNATIVES: callback_handler,
                CallbackAction.CALENDAR_SELECT_ALT: callback_handler,
                CallbackAction.CALENDAR_DECLINE: callback_handler,
                CallbackAction.CALENDAR_DELETE_CONFIRM: callback_handler,
                CallbackAction.CALENDAR_DELETE_DECLINE: callback_handler,
                CallbackAction.CALENDAR_DELETE_SELECT: callback_handler,
                CallbackAction.CALENDAR_DELETE_ALL: callback_handler,
            }
        ),
    )
    return message_router, callback_router, events


def _callback_data_for(response: AgentResponse, action: CallbackAction) -> str:
    for button in response.buttons:
        callback = parse_callback_data(
            user_id=USER_ID,
            chat_id=CHAT_ID,
            data=button.callback_data,
        )
        if callback.action is action:
            return button.callback_data
    raise AssertionError(f"no button for {action.value}")


@pytest.mark.asyncio
async def test_booking_request_is_drafted_then_written_only_after_approval() -> None:
    message_router, callback_router, events = _build_stack()

    draft_response = await message_router.handle(
        IncomingMessage(user_id=USER_ID, chat_id=CHAT_ID, text=BOOKING_REQUEST)
    )

    assert "Meeting with John" in draft_response.text
    assert len(draft_response.buttons) == 2
    assert events.inserted == []

    approval = await callback_router.handle(
        user_id=USER_ID,
        chat_id=CHAT_ID,
        callback_data=_callback_data_for(draft_response, CallbackAction.CALENDAR_APPROVE),
    )

    assert approval.text == CALENDAR_EVENT_CREATED_MESSAGE
    assert events.inserted == [
        {
            "summary": "Meeting with John",
            "start": {"dateTime": "2026-07-31T15:00:00+03:00", "timeZone": "Europe/Kyiv"},
            "end": {"dateTime": "2026-07-31T16:00:00+03:00", "timeZone": "Europe/Kyiv"},
        }
    ]


@pytest.mark.asyncio
async def test_a_busy_slot_can_be_resolved_via_find_alternatives() -> None:
    message_router, callback_router, events = _build_stack(
        busy=[
            {
                "start": "2026-07-31T15:00:00+03:00",
                "end": "2026-07-31T16:00:00+03:00",
            }
        ]
    )

    draft_response = await message_router.handle(
        IncomingMessage(user_id=USER_ID, chat_id=CHAT_ID, text=BOOKING_REQUEST)
    )

    assert "overlaps" in draft_response.text
    assert len(draft_response.buttons) == 3
    assert events.inserted == []

    alternatives = await callback_router.handle(
        user_id=USER_ID,
        chat_id=CHAT_ID,
        callback_data=_callback_data_for(
            draft_response, CallbackAction.CALENDAR_FIND_ALTERNATIVES
        ),
    )

    assert "free slots" in alternatives.text.lower()
    assert len(alternatives.buttons) >= 2
    assert events.inserted == []

    booked = await callback_router.handle(
        user_id=USER_ID,
        chat_id=CHAT_ID,
        callback_data=_callback_data_for(alternatives, CallbackAction.CALENDAR_SELECT_ALT),
    )

    assert "Event successfully added for" in booked.text
    assert events.inserted == [
        {
            "summary": "Meeting with John",
            "start": {"dateTime": "2026-07-31T16:00:00+03:00", "timeZone": "Europe/Kyiv"},
            "end": {"dateTime": "2026-07-31T17:00:00+03:00", "timeZone": "Europe/Kyiv"},
        }
    ]


@pytest.mark.asyncio
async def test_declining_a_draft_leaves_the_calendar_untouched() -> None:
    message_router, callback_router, events = _build_stack()

    draft_response = await message_router.handle(
        IncomingMessage(user_id=USER_ID, chat_id=CHAT_ID, text=BOOKING_REQUEST)
    )
    decline = await callback_router.handle(
        user_id=USER_ID,
        chat_id=CHAT_ID,
        callback_data=_callback_data_for(draft_response, CallbackAction.CALENDAR_DECLINE),
    )

    assert decline.text == CALENDAR_EVENT_CANCELLED_MESSAGE
    assert events.inserted == []


@pytest.mark.asyncio
async def test_a_bystander_pressing_approve_cannot_write_to_the_calendar() -> None:
    message_router, callback_router, events = _build_stack()

    draft_response = await message_router.handle(
        IncomingMessage(user_id=USER_ID, chat_id=CHAT_ID, text=BOOKING_REQUEST)
    )
    response = await callback_router.handle(
        user_id=999,
        chat_id=CHAT_ID,
        callback_data=_callback_data_for(draft_response, CallbackAction.CALENDAR_APPROVE),
    )

    assert response.text != CALENDAR_EVENT_CREATED_MESSAGE
    assert events.inserted == []


@pytest.mark.asyncio
async def test_the_drafted_time_is_resolved_in_the_users_timezone() -> None:
    message_router, _, _ = _build_stack()

    response = await message_router.handle(
        IncomingMessage(user_id=USER_ID, chat_id=CHAT_ID, text=BOOKING_REQUEST)
    )

    assert "Fri 31 Jul 2026" in response.text
    assert "15:00-16:00" in response.text


def test_the_booking_phrase_is_detected_as_a_calendar_intent() -> None:
    intent = IntentDetector().detect(
        IncomingMessage(user_id=USER_ID, chat_id=CHAT_ID, text=BOOKING_REQUEST)
    )

    assert intent is Intent.CREATE_EVENT


def test_agenda_phrases_are_detected_as_a_calendar_intent() -> None:
    intent = IntentDetector().detect(
        IncomingMessage(user_id=USER_ID, chat_id=CHAT_ID, text="Do I have meetings tomorrow?")
    )

    assert intent is Intent.CREATE_EVENT
