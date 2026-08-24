"""Executors that turn a validated tool call into a typed Notion page.

Each subclass does one thing: build the page its database expects. Writing,
error handling and the user-facing confirmation are shared, so adding a
database means adding a model, a tool schema and a ``build_page`` — not another
copy of the try/except around ``create_page``.
"""

import logging
from collections.abc import Iterable
from typing import ClassVar, TypeVar

from nova_agent.config.constants import (
    AGENT_ROUTER_NAME,
    AGENT_SAVE_SCHEMA_FAILED_MESSAGE,
    CAPTURE_NOTE_FAILED_MESSAGE,
    CAPTURE_NOTE_SAVED_MESSAGE,
    CAPTURE_SUMMARY_MAX_LENGTH,
)
from nova_agent.core.exceptions import NotionSchemaMismatchError
from nova_agent.models.context import RequestContext
from nova_agent.models.message import IncomingMessage
from nova_agent.models.notion import (
    BookmarkLog,
    BookmarksPage,
    FitnessLog,
    FitnessPage,
    IdeasPage,
    KnowledgeLog,
    KnowledgePage,
    NoteSource,
    NotionDatabaseKey,
    NotionDateValue,
    NotionPage,
    QuickNotesPage,
    SpendCurrency,
    SpendsPage,
    TravelLog,
    TravelPage,
)
from nova_agent.models.response import AgentResponse
from nova_agent.models.tools import (
    SaveBookmarkArgs,
    SaveFitnessLogArgs,
    SaveIdeaArgs,
    SaveKnowledgeEntryArgs,
    SaveQuickNoteArgs,
    SaveSpendArgs,
    SaveTravelLogArgs,
    ToolArgs,
)
from nova_agent.services.notes.base import BaseNotesService

logger = logging.getLogger(__name__)

CAPTURE_CHANNEL = "Telegram Bot"

_TagT = TypeVar("_TagT", bound=str)


class NotionSaveExecutor:
    """Shared write path for every ``save_*`` tool."""

    database_key: ClassVar[NotionDatabaseKey]

    def __init__(self, notes_service: BaseNotesService) -> None:
        self._notes_service = notes_service

    def build_page(self, args: ToolArgs, context: RequestContext) -> NotionPage:
        raise NotImplementedError

    def summarize(self, args: ToolArgs) -> str:
        raise NotImplementedError

    async def execute(
        self,
        args: ToolArgs,
        message: IncomingMessage,
        context: RequestContext,
    ) -> AgentResponse:
        _ = message
        page = self.build_page(args, context)
        label = self.database_key.label
        try:
            saved = await self._write(page)
        except NotionSchemaMismatchError:
            logger.warning("agent_tool_schema_mismatch database=%s", self.database_key.value)
            return _reply(AGENT_SAVE_SCHEMA_FAILED_MESSAGE.format(category_label=label))

        if not saved:
            logger.warning("agent_tool_save_failed database=%s", self.database_key.value)
            return _reply(CAPTURE_NOTE_FAILED_MESSAGE)

        summary = self.summarize(args)[:CAPTURE_SUMMARY_MAX_LENGTH]
        logger.debug("agent_tool_saved database=%s", self.database_key.value)
        return _reply(
            CAPTURE_NOTE_SAVED_MESSAGE.format(summary=summary, category_label=label)
        )

    async def _write(self, page: NotionPage) -> bool:
        return await self._notes_service.create_page(page)

    def _source(self, context: RequestContext) -> NoteSource:
        return NoteSource(channel=CAPTURE_CHANNEL, captured_at=context.current_datetime)


class SaveSpendExecutor(NotionSaveExecutor):
    database_key = NotionDatabaseKey.SPENDS

    def build_page(self, args: SaveSpendArgs, context: RequestContext) -> SpendsPage:
        spend_day = args.spend_date or context.current_datetime.date()
        return SpendsPage(
            place=args.place,
            spend_type=args.spend_type,
            amount=args.amount,
            spend_date=NotionDateValue(start=spend_day),
            note=args.note,
        )

    def summarize(self, args: SaveSpendArgs) -> str:
        return f"{args.amount:g} {SpendCurrency.EUR.value} @ {args.place}"

    async def _write(self, page: SpendsPage) -> bool:
        return await self._notes_service.create_spend(page)


class SaveIdeaExecutor(NotionSaveExecutor):
    database_key = NotionDatabaseKey.IDEAS

    def build_page(self, args: SaveIdeaArgs, context: RequestContext) -> IdeasPage:
        return IdeasPage(
            note=args.note,
            tags=_unique(args.tags),
            source=self._source(context),
        )

    def summarize(self, args: SaveIdeaArgs) -> str:
        return args.note


class SaveQuickNoteExecutor(NotionSaveExecutor):
    database_key = NotionDatabaseKey.DEFAULT

    def build_page(self, args: SaveQuickNoteArgs, context: RequestContext) -> QuickNotesPage:
        tags = _unique(tag for tag in args.tags if tag.strip())
        return QuickNotesPage(
            note=args.note,
            # Every row carries at least the routing tag, so Quick Notes stays
            # filterable in the workspace even when the model offers none.
            tags=tags or (NotionDatabaseKey.DEFAULT.value,),
            source=self._source(context),
        )

    def summarize(self, args: SaveQuickNoteArgs) -> str:
        return args.note


class SaveBookmarkExecutor(NotionSaveExecutor):
    database_key = NotionDatabaseKey.BOOKMARKS

    def build_page(self, args: SaveBookmarkArgs, context: RequestContext) -> BookmarksPage:
        return BookmarksPage(
            occurred_at=context.current_datetime,
            log=BookmarkLog(
                url=args.url,
                title=args.title,
                source=args.source,
                tags=_unique(args.tags),
                notes=args.notes,
            ),
        )

    def summarize(self, args: SaveBookmarkArgs) -> str:
        return args.title


class SaveFitnessLogExecutor(NotionSaveExecutor):
    database_key = NotionDatabaseKey.FITNESS

    def build_page(self, args: SaveFitnessLogArgs, context: RequestContext) -> FitnessPage:
        return FitnessPage(
            occurred_at=context.current_datetime,
            log=FitnessLog(
                workout=args.workout,
                exercises=args.exercises,
                cardio=args.cardio,
                metrics=args.metrics,
                notes=args.notes,
            ),
        )

    def summarize(self, args: SaveFitnessLogArgs) -> str:
        return args.workout


class SaveTravelLogExecutor(NotionSaveExecutor):
    database_key = NotionDatabaseKey.TRAVEL

    def build_page(self, args: SaveTravelLogArgs, context: RequestContext) -> TravelPage:
        dates = (
            NotionDateValue(start=args.start_date, end=args.end_date)
            if args.start_date is not None
            else None
        )
        return TravelPage(
            occurred_at=context.current_datetime,
            log=TravelLog(
                trip=args.trip,
                location=args.location,
                dates=dates,
                plan=args.plan,
                bookings=args.bookings,
                budget=args.budget,
                notes=args.notes,
            ),
        )

    def summarize(self, args: SaveTravelLogArgs) -> str:
        return args.trip


class SaveKnowledgeEntryExecutor(NotionSaveExecutor):
    database_key = NotionDatabaseKey.KNOWLEDGE

    def build_page(self, args: SaveKnowledgeEntryArgs, context: RequestContext) -> KnowledgePage:
        return KnowledgePage(
            occurred_at=context.current_datetime,
            log=KnowledgeLog(
                topic=args.topic,
                summary=args.summary,
                key_points=args.key_points,
                sources=args.sources,
                terms=args.terms,
                next_actions=args.next_actions,
            ),
        )

    def summarize(self, args: SaveKnowledgeEntryArgs) -> str:
        return args.topic


def _unique(values: Iterable[_TagT]) -> tuple[_TagT, ...]:
    """Drop repeats, keeping order — the page models refuse duplicate tags."""
    seen: set[_TagT] = set()
    ordered: list[_TagT] = []
    for value in values:
        if value in seen:
            continue
        seen.add(value)
        ordered.append(value)
    return tuple(ordered)


def _reply(text: str) -> AgentResponse:
    return AgentResponse(text=text, provider=AGENT_ROUTER_NAME)
