import asyncio
import logging
import re
from datetime import datetime, timezone
from typing import Any

from notion_client import AsyncClient
from notion_client.errors import APIResponseError, RequestTimeoutError

from nova_agent.config.constants import CAPTURE_SUMMARY_MAX_LENGTH, NOTES_SEARCH_MAX_RESULTS
from nova_agent.core.exceptions import ConfigurationError, NotionSchemaMismatchError
from nova_agent.models.notes import NoteMatch

logger = logging.getLogger(__name__)

NOTION_RICH_TEXT_LIMIT = 2000
QUICK_NOTES_TITLE_PROPERTY = "Note"
QUICK_NOTES_SOURCE_VALUE = "Telegram Bot"

_CATEGORY_DATABASE_KEYS: dict[str, str] = {
    "default": "default",
    "idea": "ideas",
    "bookmark": "bookmarks",
    "fitness": "fitness",
    "travel": "travel",
    "knowledge": "knowledge",
    "spends": "spends",
}

NOTION_CATEGORY_LABELS: dict[str, str] = {
    "default": "Default",
    "idea": "Ideas Hub",
    "bookmark": "Bookmarks",
    "fitness": "Fitness",
    "travel": "Travel",
    "knowledge": "Knowledge Base",
    "spends": "Spends",
}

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
    normalized = category.strip().casefold()
    return NOTION_CATEGORY_LABELS.get(normalized, NOTION_CATEGORY_LABELS["default"])


class NotionService:
    """Creates and manages notes across multiple Notion databases.

    Each capture category routes to a database id configured in settings
    (``NOTION_DATABASES``). Page titles go into the database title property;
    optional body text is appended as a paragraph block on the page.
    """

    def __init__(
        self,
        api_key: str,
        databases: dict[str, str],
        timeout_seconds: float = 20.0,
    ) -> None:
        if not api_key.strip():
            raise ConfigurationError("NOTION_API_KEY must not be empty")
        if not databases:
            raise ConfigurationError("NOTION_DATABASES must include at least one database id")

        self._api_key = api_key.strip()
        self._databases = {
            key.strip().casefold(): value.strip()
            for key, value in databases.items()
            if _is_usable_database_id(value)
        }
        if not self._databases:
            raise ConfigurationError("NOTION_DATABASES must include at least one non-empty database id")
        self._timeout_seconds = timeout_seconds
        self._client: AsyncClient | None = None
        self._client_lock = asyncio.Lock()
        self._title_property_cache: dict[str, str] = {}
        self._spends_note_column_cache: dict[str, bool] = {}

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

            await asyncio.wait_for(
                client.pages.create(**payload),
                timeout=self._timeout_seconds,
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
                await asyncio.wait_for(
                    client.pages.create(**retry_payload),
                    timeout=self._timeout_seconds,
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
                response = await asyncio.wait_for(
                    client.databases.query(
                        database_id=database_id,
                        filter={
                            "property": title_property,
                            "title": {"contains": normalized},
                        },
                        page_size=min(limit, 100),
                    ),
                    timeout=self._timeout_seconds,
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
            await asyncio.wait_for(
                client.pages.update(page_id=normalized_id, archived=True),
                timeout=self._timeout_seconds,
            )
        except (APIResponseError, RequestTimeoutError, asyncio.TimeoutError):
            logger.exception("notion_delete_failed")
            return False
        except Exception:
            logger.exception("notion_delete_failed")
            return False

        logger.debug("notion_delete_finished page_id=%s", normalized_id)
        return True

    def _resolve_database_id(self, category: str) -> str | None:
        normalized = category.strip().casefold()
        db_key = _CATEGORY_DATABASE_KEYS.get(normalized, "default")
        database_id = self._databases.get(db_key)
        if database_id:
            return database_id
        fallback = self._databases.get("default")
        if fallback and db_key != "default":
            logger.info(
                "notion_database_fallback category=%s missing_key=%s using=default",
                normalized,
                db_key,
            )
        return fallback

    def _uses_quick_notes_schema(self, database_id: str) -> bool:
        default_id = self._databases.get("default")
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

        response = await asyncio.wait_for(
            client.databases.retrieve(database_id=database_id),
            timeout=self._timeout_seconds,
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

        response = await asyncio.wait_for(
            client.databases.retrieve(database_id=database_id),
            timeout=self._timeout_seconds,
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
