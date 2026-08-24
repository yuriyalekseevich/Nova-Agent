"""Persist application errors to a Notion Logs database."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Any

from notion_client import AsyncClient
from notion_client.errors import APIResponseError, RequestTimeoutError

logger = logging.getLogger(__name__)

NOTION_LOG_RICH_TEXT_LIMIT = 2000
_LOGS_DATE_PROPERTY = "Date"
_LOGS_BODY_PROPERTY = "Log"


class NotionErrorLogWriter:
    """Writes one error row to the Notion Logs table (Date + Log columns)."""

    def __init__(
        self,
        api_key: str,
        database_id: str,
        *,
        timeout_seconds: float = 20.0,
    ) -> None:
        self._api_key = api_key.strip()
        self._database_id = _normalize_notion_id(database_id.strip())
        self._timeout_seconds = timeout_seconds
        self._client: AsyncClient | None = None

    async def write(self, message: str, *, occurred_at: datetime | None = None) -> None:
        if not self._api_key or not self._database_id:
            return

        when = occurred_at or datetime.now(timezone.utc)
        date_title = when.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
        body = message.strip()
        if not body:
            body = "(empty error log)"

        payload: dict[str, Any] = {
            "parent": {"database_id": self._database_id},
            "properties": {
                _LOGS_DATE_PROPERTY: {
                    "title": [{"text": {"content": date_title[:NOTION_LOG_RICH_TEXT_LIMIT]}}],
                },
                _LOGS_BODY_PROPERTY: {
                    "rich_text": [{"text": {"content": body[:NOTION_LOG_RICH_TEXT_LIMIT]}}],
                },
            },
        }

        client = self._client or AsyncClient(auth=self._api_key)
        self._client = client
        try:
            await asyncio.wait_for(client.pages.create(**payload), timeout=self._timeout_seconds)
        except (APIResponseError, RequestTimeoutError, asyncio.TimeoutError) as exc:
            logger.debug("notion_error_log_write_failed error=%s", exc)
        except Exception as exc:  # pragma: no cover - must never break the app
            logger.debug("notion_error_log_write_unexpected error=%s", exc)


def _normalize_notion_id(raw: str) -> str:
    """Accept dashed or compact 32-char Notion ids."""
    cleaned = raw.replace("-", "").strip()
    if len(cleaned) != 32:
        return raw
    return f"{cleaned[:8]}-{cleaned[8:12]}-{cleaned[12:16]}-{cleaned[16:20]}-{cleaned[20:]}"
