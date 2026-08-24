import asyncio
import logging
import re
import time
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from typing import Any

from notion_client import AsyncClient
from notion_client.errors import APIErrorCode, APIResponseError, HTTPResponseError, RequestTimeoutError
from tenacity import (
    RetryCallState,
    retry,
    retry_if_exception,
    stop_after_attempt,
    wait_exponential_jitter,
)

from nova_agent.config.constants import (
    CAPTURE_SUMMARY_MAX_LENGTH,
    NOTES_SEARCH_MAX_RESULTS,
    NOTION_LOG_DATE_FORMAT,
    NOTION_MAX_ATTEMPTS,
    NOTION_MIN_REQUEST_INTERVAL_SECONDS,
    NOTION_RETRY_INITIAL_SECONDS,
    NOTION_RETRY_MAX_SECONDS,
    NOTION_RICH_TEXT_LIMIT,
)
from nova_agent.core.exceptions import ConfigurationError, NotionSchemaMismatchError
from nova_agent.models.notes import NoteMatch
from nova_agent.models.notion import NotionDatabaseKey, NotionPage, SpendsPage

logger = logging.getLogger(__name__)

QUICK_NOTES_TITLE_PROPERTY = "Note"
QUICK_NOTES_SOURCE_VALUE = "Telegram Bot"
LOGS_DATE_PROPERTY = "Date"
LOGS_BODY_PROPERTY = "Log"
DEFAULT_NOTION_TIMEOUT_SECONDS = 20.0

_PLACEHOLDER_DATABASE_ID = re.compile(
    r"^<[^>]+>$|^your[-_ ]?db[-_ ]?id$|^db[-_ ]?id$|^placeholder$",
    re.IGNORECASE,
)


def _is_usable_database_id(value: str) -> bool:
    normalized = value.strip()
    if not normalized:
        return False
    if _PLACEHOLDER_DATABASE_ID.match(normalized):
        return False
    return True


def notion_category_label(category: str) -> str:
    """Human-readable label for a Notion routing category."""
    return NotionDatabaseKey.resolve(category).label


def _normalize_notion_id(raw: str) -> str:
    """Accept dashed or compact 32-char Notion ids."""
    cleaned = raw.replace("-", "").strip()
    if len(cleaned) != 32:
        return raw
    return f"{cleaned[:8]}-{cleaned[8:12]}-{cleaned[12:16]}-{cleaned[16:20]}-{cleaned[20:]}"


def _is_retryable_notion_error(exc: BaseException) -> bool:
    """Retry only what a second attempt can fix: rate limits and server faults.

    A local timeout is deliberately not retryable - the caller is a chat reply
    already 20 seconds late, and three attempts would make it a minute.
    """
    if isinstance(exc, RequestTimeoutError):
        return True
    if isinstance(exc, HTTPResponseError):
        if getattr(exc, "code", None) == APIErrorCode.RateLimited:
            return True
        status = getattr(exc, "status", None)
        return isinstance(status, int) and (status == 429 or status >= 500)
    return False


def _log_notion_retry(retry_state: RetryCallState) -> None:
    description = retry_state.kwargs.get("description", "notion_call")
    outcome = retry_state.outcome
    reason = outcome.exception() if outcome is not None else None
    logger.warning(
        "notion_call_retrying operation=%s attempt=%s error=%s",
        description,
        retry_state.attempt_number,
        reason,
    )


@retry(
    retry=retry_if_exception(_is_retryable_notion_error),
    wait=wait_exponential_jitter(
        initial=NOTION_RETRY_INITIAL_SECONDS,
        max=NOTION_RETRY_MAX_SECONDS,
    ),
    stop=stop_after_attempt(NOTION_MAX_ATTEMPTS),
    before_sleep=_log_notion_retry,
    reraise=True,
)
async def _call_notion(
    operation: Callable[[], Awaitable[Any]],
    *,
    throttle: Callable[[], Awaitable[None]],
    timeout_seconds: float,
    description: str,
) -> Any:
    """Pace, then run one Notion API call under a timeout.

    ``operation`` is a factory rather than a coroutine because a coroutine cannot
    be awaited twice: each attempt needs a fresh one. Pacing happens outside the
    timeout so waiting for our own rate limiter cannot look like a Notion stall.
    ``reraise`` keeps the original ``APIResponseError`` visible to callers that
    branch on its code.
    """
    await throttle()
    return await asyncio.wait_for(operation(), timeout=timeout_seconds)


class NotionService:
    """The one Notion client: notes, spends and the error log.

    Each capture category routes to a database id configured in settings
    (``NOTION_DATABASES``). Page titles go into the database title property;
    optional body text is appended as a paragraph block on the page.

    Error rows go to the Logs database through ``write_error_log``. Sharing this
    object rather than standing up a second client is what keeps every Notion
    call on one connection pool, one event loop and - importantly - one rate
    limiter, since Notion's ~3 req/s budget is per integration, not per client.
    """

    def __init__(
        self,
        api_key: str,
        databases: dict[str, str],
        timeout_seconds: float = DEFAULT_NOTION_TIMEOUT_SECONDS,
        *,
        logs_database_id: str = "",
        min_request_interval_seconds: float = NOTION_MIN_REQUEST_INTERVAL_SECONDS,
    ) -> None:
        if not api_key.strip():
            raise ConfigurationError("NOTION_API_KEY must not be empty")
        if not databases:
            raise ConfigurationError("NOTION_DATABASES must include at least one database id")

        normalized = {
            key.strip().casefold(): str(value).strip() for key, value in databases.items()
        }
        logs_id = logs_database_id.strip() or normalized.get(NotionDatabaseKey.LOGS.value, "")

        self._api_key = api_key.strip()
        # The Logs table is not a note destination: keeping it out of this map
        # stops ``find_notes`` from searching it and ``create_note`` from routing
        # a capture into it.
        self._databases = {
            key: value
            for key, value in normalized.items()
            if _is_usable_database_id(value) and key != NotionDatabaseKey.LOGS.value
        }
        if not self._databases:
            raise ConfigurationError("NOTION_DATABASES must include at least one non-empty database id")
        self._logs_database_id = (
            _normalize_notion_id(logs_id) if _is_usable_database_id(logs_id) else ""
        )
        self._timeout_seconds = timeout_seconds
        self._min_request_interval = max(0.0, min_request_interval_seconds)
        self._client: AsyncClient | None = None
        self._client_lock = asyncio.Lock()
        self._rate_lock = asyncio.Lock()
        self._next_request_at = 0.0
        self._title_property_cache: dict[str, str] = {}
        self._spends_note_column_cache: dict[str, bool] = {}

    @property
    def logs_database_id(self) -> str:
        return self._logs_database_id

    async def create_note(
        self,
        title: str,
        body: str = "",
        category: str = "default",
        *,
        amount: float | None = None,
        currency: str | None = None,
        place: str | None = None,
        expense_type: str | None = None,
        spend_date: datetime | None = None,
        note: str | None = None,
    ) -> bool:
        normalized_title = title.strip()
        if not normalized_title:
            logger.warning("notion_create_rejected empty_title")
            return False

        normalized_category = category.strip().casefold() or "default"
        database_id = self._resolve_database_id(normalized_category)
        if database_id is None:
            logger.warning("notion_create_rejected unknown_category category=%s", category)
            return False

        save_label = notion_category_label(normalized_category)
        logger.info("📝 [Notion API] Saving to %s: %s", save_label, normalized_title)
        logger.debug(
            "notion_create_started category=%s database=%s title=%r",
            normalized_category,
            database_id,
            normalized_title,
        )
        payload: dict[str, Any] | None = None
        try:
            client = await self._get_client()
            if normalized_category == "spends":
                spend_note = (note or "").strip() or None
                include_note = spend_note is not None and await self._spends_database_has_note_column(
                    client,
                    database_id,
                )
                if spend_note and not include_note:
                    logger.debug("notion_spends_note_column_missing skipping_optional_note")
                properties = _build_spends_properties(
                    place=(place or normalized_title).strip(),
                    expense_type=expense_type,
                    amount=amount,
                    currency=currency,
                    spend_date=spend_date,
                    note=spend_note if include_note else None,
                )
            elif self._uses_quick_notes_schema(database_id):
                properties = _build_quick_notes_properties(
                    title=normalized_title,
                    category=normalized_category,
                )
            else:
                title_property = await self._resolve_title_property(client, database_id)
                properties = {
                    title_property: {
                        "title": [
                            {
                                "text": {
                                    "content": normalized_title[:NOTION_RICH_TEXT_LIMIT],
                                }
                            }
                        ]
                    }
                }
            children: list[dict[str, Any]] = []
            normalized_body = body.strip()
            if normalized_body:
                children.append(_paragraph_block(normalized_body))

            payload: dict[str, Any] = {
                "parent": {"database_id": database_id},
                "properties": properties,
            }
            if children:
                payload["children"] = children

            await self._call(
                lambda: client.pages.create(**payload),
                description="pages.create",
            )
        except NotionSchemaMismatchError:
            raise
        except APIResponseError as exc:
            if (
                normalized_category == "spends"
                and (note or "").strip()
                and _is_missing_optional_note_error(exc)
            ):
                logger.warning("notion_spends_note_column_missing retrying_without_note")
                retry_properties = _build_spends_properties(
                    place=(place or normalized_title).strip(),
                    expense_type=expense_type,
                    amount=amount,
                    currency=currency,
                    spend_date=spend_date,
                    note=None,
                )
                retry_payload: dict[str, Any] = {
                    "parent": {"database_id": database_id},
                    "properties": retry_properties,
                }
                if children:
                    retry_payload["children"] = children
                self._spends_note_column_cache[database_id] = False
                await self._call(
                    lambda: client.pages.create(**retry_payload),
                    description="pages.create.retry_without_note",
                )
            elif _is_notion_property_error(exc):
                logger.exception(
                    "❌ [Notion API] Schema mismatch. category=%s payload=%s code=%s",
                    normalized_category,
                    payload,
                    getattr(exc, "code", None),
                )
                raise NotionSchemaMismatchError(
                    "Notion database properties do not match the expected schema"
                ) from exc
            logger.exception(
                "❌ [Notion API] Create failed. category=%s title=%r payload=%s",
                normalized_category,
                normalized_title,
                payload,
            )
            return False
        except (RequestTimeoutError, asyncio.TimeoutError, ConfigurationError):
            logger.exception(
                "❌ [Notion API] Create timed out or misconfigured. category=%s title=%r payload=%s",
                normalized_category,
                normalized_title,
                payload,
            )
            return False
        except Exception:
            logger.exception(
                "❌ [Notion API] Create failed unexpectedly. category=%s title=%r payload=%s",
                normalized_category,
                normalized_title,
                payload,
            )
            return False

        logger.info(
            "✅ [Success] Saved to Notion (%s): %s.",
            save_label,
            normalized_title,
        )
        logger.debug("notion_create_finished category=%s", normalized_category)
        return True

    async def create_page(self, page: NotionPage) -> bool:
        """Write one typed row to the database its model is bound to.

        The model owns both the destination and the property payload, so an
        agent tool cannot post a fitness log into Spends, and a workspace schema
        change surfaces as a validation error at construction time rather than
        as a 400 halfway through a conversation.
        """
        database_key = type(page).database_key
        database_id = self._resolve_database_id(database_key.value)
        if database_id is None:
            logger.warning("notion_create_rejected unknown_database key=%s", database_key.value)
            return False

        properties = page.to_notion_properties()
        title = _first_title_text(properties)
        logger.info("📝 [Notion API] Saving to %s: %s", database_key.label, title)
        logger.debug(
            "notion_create_page_started key=%s database=%s",
            database_key.value,
            database_id,
        )

        try:
            client = await self._get_client()
            await self._call(
                lambda: client.pages.create(
                    parent={"database_id": database_id},
                    properties=properties,
                ),
                description="pages.create.typed",
            )
        except APIResponseError as exc:
            if _is_notion_property_error(exc):
                logger.exception(
                    "❌ [Notion API] Schema mismatch. key=%s properties=%s code=%s",
                    database_key.value,
                    properties,
                    getattr(exc, "code", None),
                )
                raise NotionSchemaMismatchError(
                    f"Notion database '{database_key.label}' does not match the expected schema"
                ) from exc
            logger.exception(
                "❌ [Notion API] Create failed. key=%s properties=%s",
                database_key.value,
                properties,
            )
            return False
        except Exception:
            logger.exception(
                "❌ [Notion API] Create failed unexpectedly. key=%s properties=%s",
                database_key.value,
                properties,
            )
            return False

        logger.info("✅ [Success] Saved to Notion (%s): %s.", database_key.label, title)
        logger.debug("notion_create_page_finished key=%s", database_key.value)
        return True

    async def create_spend(self, page: SpendsPage) -> bool:
        """Write a spend row, dropping the optional note when the column is absent.

        Older Spends databases have no ``Note`` column. Checking once (and
        caching the answer) costs less than a guaranteed failed write plus a
        retry on every spend the user logs.
        """
        if page.note:
            database_id = self._resolve_database_id(NotionDatabaseKey.SPENDS.value)
            if database_id is not None:
                client = await self._get_client()
                if not await self._spends_database_has_note_column(client, database_id):
                    logger.debug("notion_spends_note_column_missing skipping_optional_note")
                    page = page.model_copy(update={"note": None})
        return await self.create_page(page)

    async def find_notes(
        self,
        query: str,
        *,
        limit: int = NOTES_SEARCH_MAX_RESULTS,
    ) -> list[NoteMatch]:
        normalized = query.strip()
        if not normalized:
            logger.warning("notion_find_rejected empty_query")
            return []
        if limit <= 0:
            return []

        logger.debug("notion_find_started query=%r", normalized)
        matches: list[NoteMatch] = []
        try:
            client = await self._get_client()
            seen_ids: set[str] = set()
            for database_id in self._unique_database_ids():
                if len(matches) >= limit:
                    break
                if self._uses_quick_notes_schema(database_id):
                    title_property = QUICK_NOTES_TITLE_PROPERTY
                else:
                    title_property = await self._resolve_title_property(client, database_id)
                response = await self._call(
                    lambda: client.databases.query(
                        database_id=database_id,
                        filter={
                            "property": title_property,
                            "title": {"contains": normalized},
                        },
                        page_size=min(limit, 100),
                    ),
                    description="databases.query",
                )
                for page in response.get("results") or []:
                    if not isinstance(page, dict):
                        continue
                    page_id = str(page.get("id") or "").strip()
                    if not page_id or page_id in seen_ids:
                        continue
                    page_title = _extract_page_title(page, title_property)
                    seen_ids.add(page_id)
                    matches.append(
                        NoteMatch(
                            note_id=page_id,
                            title=page_title[:CAPTURE_SUMMARY_MAX_LENGTH],
                        )
                    )
                    if len(matches) >= limit:
                        break
        except (APIResponseError, RequestTimeoutError, asyncio.TimeoutError, ConfigurationError):
            logger.exception("notion_find_failed")
            return []
        except Exception:
            logger.exception("notion_find_failed")
            return []

        logger.debug("notion_find_finished count=%s", len(matches))
        return matches

    async def delete_note(self, note_id: str) -> bool:
        normalized_id = note_id.strip()
        if not normalized_id:
            logger.warning("notion_delete_rejected empty_id")
            return False

        logger.debug("notion_delete_started page_id=%s", normalized_id)
        try:
            client = await self._get_client()
            await self._call(
                lambda: client.pages.update(page_id=normalized_id, archived=True),
                description="pages.update.archive",
            )
        except (APIResponseError, RequestTimeoutError, asyncio.TimeoutError):
            logger.exception("notion_delete_failed")
            return False
        except Exception:
            logger.exception("notion_delete_failed")
            return False

        logger.debug("notion_delete_finished page_id=%s", normalized_id)
        return True

    async def write_error_log(
        self,
        message: str,
        *,
        occurred_at: datetime | None = None,
    ) -> bool:
        """Append one row to the Logs database (``Date`` title + ``Log`` text).

        Deliberately quiet: this runs on behalf of the logging handler, so a
        failure here is reported at debug level only. Logging it as an error
        would generate another record to write, and another, forever.
        """
        if not self._logs_database_id:
            return False

        when = occurred_at or datetime.now(timezone.utc)
        body = message.strip() or "(empty error log)"
        payload = {
            "parent": {"database_id": self._logs_database_id},
            "properties": {
                LOGS_DATE_PROPERTY: {
                    "title": [
                        {
                            "text": {
                                "content": when.astimezone(timezone.utc).strftime(
                                    NOTION_LOG_DATE_FORMAT
                                )
                            }
                        }
                    ]
                },
                LOGS_BODY_PROPERTY: {
                    "rich_text": [{"text": {"content": body[:NOTION_RICH_TEXT_LIMIT]}}],
                },
            },
        }

        try:
            client = await self._get_client()
            await self._call(
                lambda: client.pages.create(**payload),
                description="pages.create.error_log",
            )
        except Exception as exc:
            logger.debug("notion_error_log_write_failed error=%s", exc)
            return False

        logger.debug("notion_error_log_write_finished")
        return True

    async def _call(
        self,
        operation: Callable[[], Awaitable[Any]],
        *,
        description: str,
    ) -> Any:
        return await _call_notion(
            operation,
            throttle=self._throttle,
            timeout_seconds=self._timeout_seconds,
            description=description,
        )

    async def _throttle(self) -> None:
        """Hold each request until the integration's rate budget allows it.

        Serialising on a lock keeps the gap between two requests honest when
        several handlers write at once, which is the case that earns a 429.
        """
        if self._min_request_interval <= 0:
            return

        async with self._rate_lock:
            now = time.monotonic()
            delay = self._next_request_at - now
            if delay > 0:
                await asyncio.sleep(delay)
            self._next_request_at = max(now, self._next_request_at) + self._min_request_interval

    def _resolve_database_id(self, category: str) -> str | None:
        db_key = NotionDatabaseKey.resolve(category)
        database_id = self._databases.get(db_key.value)
        if database_id:
            return database_id
        fallback = self._databases.get(NotionDatabaseKey.DEFAULT.value)
        if fallback and db_key is not NotionDatabaseKey.DEFAULT:
            logger.info(
                "notion_database_fallback category=%s missing_key=%s using=default",
                category.strip().casefold(),
                db_key.value,
            )
        return fallback

    def _uses_quick_notes_schema(self, database_id: str) -> bool:
        default_id = self._databases.get(NotionDatabaseKey.DEFAULT.value)
        return default_id is not None and database_id == default_id

    def _unique_database_ids(self) -> list[str]:
        seen: set[str] = set()
        ordered: list[str] = []
        for database_id in self._databases.values():
            if database_id not in seen:
                seen.add(database_id)
                ordered.append(database_id)
        return ordered

    async def _get_client(self) -> AsyncClient:
        if self._client is not None:
            return self._client

        async with self._client_lock:
            if self._client is None:
                self._client = AsyncClient(auth=self._api_key)
            return self._client

    async def _resolve_title_property(self, client: AsyncClient, database_id: str) -> str:
        if self._uses_quick_notes_schema(database_id):
            self._title_property_cache[database_id] = QUICK_NOTES_TITLE_PROPERTY
            return QUICK_NOTES_TITLE_PROPERTY

        cached = self._title_property_cache.get(database_id)
        if cached is not None:
            return cached

        response = await self._call(
            lambda: client.databases.retrieve(database_id=database_id),
            description="databases.retrieve.title_property",
        )
        properties = response.get("properties") or {}
        if not isinstance(properties, dict):
            raise ConfigurationError(f"Notion database {database_id} has no properties")

        for name, schema in properties.items():
            if isinstance(schema, dict) and schema.get("type") == "title":
                self._title_property_cache[database_id] = name
                return name

        raise ConfigurationError(
            f"Notion database {database_id} has no title property (Name/Title)"
        )

    async def _spends_database_has_note_column(
        self,
        client: AsyncClient,
        database_id: str,
    ) -> bool:
        cached = self._spends_note_column_cache.get(database_id)
        if cached is not None:
            return cached

        response = await self._call(
            lambda: client.databases.retrieve(database_id=database_id),
            description="databases.retrieve.spends_note_column",
        )
        properties = response.get("properties") or {}
        if not isinstance(properties, dict):
            self._spends_note_column_cache[database_id] = False
            return False

        note_property = properties.get("Note")
        has_note = isinstance(note_property, dict) and note_property.get("type") == "rich_text"
        self._spends_note_column_cache[database_id] = has_note
        return has_note


def _build_quick_notes_properties(*, title: str, category: str) -> dict[str, Any]:
    """Build property payload for the Quick Notes database schema."""
    return {
        "Note": {"title": [{"text": {"content": title[:NOTION_RICH_TEXT_LIMIT]}}]},
        "Tags": {"multi_select": [{"name": category}]},
        "Source": {"rich_text": [{"text": {"content": QUICK_NOTES_SOURCE_VALUE}}]},
        "Created": {"date": {"start": datetime.now(timezone.utc).isoformat()}},
    }


def _paragraph_block(body: str) -> dict[str, Any]:
    chunks = _chunk_text(body, NOTION_RICH_TEXT_LIMIT)
    return {
        "object": "block",
        "type": "paragraph",
        "paragraph": {
            "rich_text": [{"type": "text", "text": {"content": chunk}} for chunk in chunks[:1]],
        },
    }


def _chunk_text(value: str, limit: int) -> list[str]:
    if len(value) <= limit:
        return [value]
    return [value[:limit]]


def _first_title_text(properties: dict[str, Any]) -> str:
    """Best-effort label for logging a typed page we are about to create."""
    for value in properties.values():
        if not isinstance(value, dict):
            continue
        items = value.get("title")
        if not isinstance(items, list) or not items:
            continue
        content = items[0].get("text", {}).get("content")
        if isinstance(content, str) and content:
            return content
    return "Untitled"


def _extract_page_title(page: dict[str, Any], title_property: str) -> str:
    properties = page.get("properties") or {}
    if not isinstance(properties, dict):
        return "Untitled"
    prop = properties.get(title_property) or {}
    if not isinstance(prop, dict):
        return "Untitled"
    title_items = prop.get("title") or []
    if not isinstance(title_items, list):
        return "Untitled"
    parts: list[str] = []
    for item in title_items:
        if not isinstance(item, dict):
            continue
        plain = item.get("plain_text")
        if isinstance(plain, str) and plain:
            parts.append(plain)
    return "".join(parts).strip() or "Untitled"


def _is_missing_optional_note_error(exc: APIResponseError) -> bool:
    message = str(exc).casefold()
    return "note is not a property" in message


def _is_notion_property_error(exc: APIResponseError) -> bool:
    code = getattr(exc, "code", None)
    if code == "validation_error":
        return True
    message = str(exc).casefold()
    return "property" in message or "validation" in message


def _build_spends_properties(
    *,
    place: str,
    expense_type: str | None,
    amount: float | None,
    currency: str | None,
    spend_date: datetime | None,
    note: str | None,
) -> dict[str, Any]:
    """Build property payload for the Spends database schema."""
    when = spend_date or datetime.now(timezone.utc)
    properties: dict[str, Any] = {
        "Place": {
            "title": [{"text": {"content": (place or "Unknown")[:NOTION_RICH_TEXT_LIMIT]}}],
        },
        "Type": {"select": {"name": (expense_type or "Other").capitalize()}},
        "Amount": {"number": amount if amount is not None else 0.0},
        "Currency": {"select": {"name": (currency or "EUR").upper()}},
        "Date": {"date": {"start": when.date().isoformat()}},
    }
    normalized_note = (note or "").strip()
    if normalized_note:
        properties["Note"] = {
            "rich_text": [{"text": {"content": normalized_note[:NOTION_RICH_TEXT_LIMIT]}}],
        }
    return properties


def _find_title_property_name(schema: dict[str, Any]) -> str | None:
    for preferred in ("Name", "Title"):
        prop = schema.get(preferred)
        if isinstance(prop, dict) and prop.get("type") == "title":
            return preferred
    for name, prop in schema.items():
        if isinstance(prop, dict) and prop.get("type") == "title":
            return name
    return None
