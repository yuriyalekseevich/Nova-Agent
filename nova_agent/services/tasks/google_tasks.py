import asyncio
import logging
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol, cast, runtime_checkable

from google.auth.exceptions import GoogleAuthError
from google.oauth2 import service_account
from googleapiclient.discovery import build  # type: ignore[import-untyped]
from googleapiclient.errors import HttpError  # type: ignore[import-untyped]

from nova_agent.config.constants import DEFAULT_TIMEOUT_SECONDS, EVENT_SUMMARY_MAX_LENGTH, REMINDERS_FETCH_MAX
from nova_agent.core.exceptions import ConfigurationError
from nova_agent.services.tasks.base import BaseTasksService

logger = logging.getLogger(__name__)

TASKS_SCOPES = ("https://www.googleapis.com/auth/tasks",)
DEFAULT_TASK_LIST_ID = "@default"
_TASK_STATUS_COMPLETED = "completed"
_TASK_STATUS_NEEDS_ACTION = "needsAction"


class TasksApiRequest(Protocol):
    def execute(self) -> dict[str, Any]:
        ...


class TasksInsertResource(Protocol):
    def insert(self, *, tasklist: str, body: dict[str, Any]) -> TasksApiRequest:
        ...


class TasksListResource(Protocol):
    def list(
        self,
        *,
        tasklist: str,
        showCompleted: bool = False,  # noqa: N803
        maxResults: int = 100,  # noqa: N803
    ) -> TasksApiRequest:
        ...


class TasksUpdateResource(Protocol):
    def update(
        self,
        *,
        tasklist: str,
        task: str,
        body: dict[str, Any],
    ) -> TasksApiRequest:
        ...


class TasksDeleteResource(Protocol):
    def delete(self, *, tasklist: str, task: str) -> TasksApiRequest:
        ...


class TasksResource(Protocol):
    def insert(self, *, tasklist: str, body: dict[str, Any]) -> TasksApiRequest:
        ...

    def list(
        self,
        *,
        tasklist: str,
        showCompleted: bool = False,  # noqa: N803
        maxResults: int = 100,  # noqa: N803
    ) -> TasksApiRequest:
        ...

    def update(
        self,
        *,
        tasklist: str,
        task: str,
        body: dict[str, Any],
    ) -> TasksApiRequest:
        ...

    def delete(self, *, tasklist: str, task: str) -> TasksApiRequest:
        ...


class TasksApiClient(Protocol):
    """Slice of the Google Tasks v1 resource this service actually uses."""

    def tasks(self) -> TasksResource:
        ...


class GoogleTasksService:
    """Creates and manages tasks on a Google account via the Tasks API.

    Uses the same service-account JSON as Google Calendar. When
    ``delegated_user`` is set, credentials impersonate that user (domain-wide
    delegation). Personal Gmail Task lists cannot be shared with a service
    account the way calendars can, so delegation is the supported path for a
    real user's default list (``@default``).

    Implements :class:`BaseTasksService` for capture flows and the full
    reminders management surface (``create_reminder``, ``list_reminders``, etc.)
    so the bot can run without macOS AppleScript.
    """

    def __init__(
        self,
        credentials_path: str | Path,
        delegated_user: str,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        tasklist_id: str = DEFAULT_TASK_LIST_ID,
        client_factory: Callable[[], TasksApiClient] | None = None,
    ) -> None:
        if not delegated_user.strip():
            raise ConfigurationError("GOOGLE_TASKS_USER_EMAIL must not be empty")
        if not tasklist_id.strip():
            raise ConfigurationError("Google Tasks task list id must not be empty")

        self._credentials_path = Path(credentials_path)
        self._delegated_user = delegated_user.strip()
        self._timeout_seconds = timeout_seconds
        self._tasklist_id = tasklist_id.strip()
        self._client_factory = client_factory or self._build_client
        self._client: TasksApiClient | None = None
        self._client_lock = asyncio.Lock()

    @property
    def credentials_path(self) -> Path:
        return self._credentials_path

    @property
    def delegated_user(self) -> str:
        return self._delegated_user

    async def create_task(self, title: str, due_date: datetime | None = None) -> bool:
        normalized_title = title.strip()
        if not normalized_title:
            logger.warning("google_tasks_create_rejected empty_title")
            return False
        if len(normalized_title) > EVENT_SUMMARY_MAX_LENGTH:
            logger.warning("google_tasks_create_rejected title_too_long")
            return False
        if due_date is not None and due_date.utcoffset() is None:
            logger.warning("google_tasks_create_rejected naive_due_date")
            return False

        body: dict[str, Any] = {"title": normalized_title}
        if due_date is not None:
            body["due"] = _format_task_due(due_date)

        logger.info(
            "google_tasks_create_started has_due=%s tasklist=%s",
            due_date is not None,
            self._tasklist_id,
        )
        try:
            client = await self._get_client()
            await self._execute(
                lambda: client.tasks().insert(tasklist=self._tasklist_id, body=body).execute()
            )
        except Exception:
            logger.exception("google_tasks_create_failed")
            return False

        logger.info("google_tasks_create_finished")
        return True

    async def create_reminder(self, title: str, due_date: datetime | None = None) -> bool:
        """Alias for :meth:`create_task` — satisfies the reminders handler surface."""
        return await self.create_task(title=title, due_date=due_date)

    async def list_reminders(
        self,
        query: str | None = None,
        *,
        due_before: datetime | None = None,
    ) -> list[dict[str, str]]:
        normalized_query = query.strip() if query is not None else None
        if normalized_query is not None and not normalized_query:
            logger.warning("google_tasks_list_rejected empty_query")
            return []
        if due_before is not None and due_before.utcoffset() is None:
            logger.warning("google_tasks_list_rejected naive_due_before")
            return []

        logger.info(
            "google_tasks_list_started has_query=%s has_due_before=%s",
            normalized_query is not None,
            due_before is not None,
        )
        try:
            client = await self._get_client()
            response = await self._execute(
                lambda: client.tasks()
                .list(
                    tasklist=self._tasklist_id,
                    showCompleted=False,
                    maxResults=REMINDERS_FETCH_MAX,
                )
                .execute()
            )
        except Exception:
            logger.exception("google_tasks_list_failed")
            return []

        raw_items = response.get("items") or []
        matches: list[dict[str, str]] = []
        needle = normalized_query.casefold() if normalized_query is not None else None
        for item in raw_items:
            if not isinstance(item, dict):
                continue
            if item.get("status") == _TASK_STATUS_COMPLETED:
                continue
            task_id = str(item.get("id") or "").strip()
            name = str(item.get("title") or "").strip() or "Untitled"
            due_raw = str(item.get("due") or "").strip()
            if not task_id:
                continue
            if needle is not None and needle not in name.casefold():
                continue
            if due_before is not None and not _is_due_before(due_raw, due_before):
                continue
            matches.append(
                {
                    "id": task_id,
                    "name": name[:EVENT_SUMMARY_MAX_LENGTH],
                    "due": _normalize_due_stamp(due_raw),
                }
            )

        logger.info("google_tasks_list_finished count=%s", len(matches))
        return matches[:REMINDERS_FETCH_MAX]

    async def complete_reminder(self, reminder_id: str) -> bool:
        normalized_id = reminder_id.strip()
        if not normalized_id:
            logger.warning("google_tasks_complete_rejected empty_id")
            return False

        logger.info("google_tasks_complete_started")
        try:
            client = await self._get_client()
            await self._execute(
                lambda: client.tasks()
                .update(
                    tasklist=self._tasklist_id,
                    task=normalized_id,
                    body={"id": normalized_id, "status": _TASK_STATUS_COMPLETED},
                )
                .execute()
            )
        except Exception:
            logger.exception("google_tasks_complete_failed")
            return False

        logger.info("google_tasks_complete_finished")
        return True

    async def delete_reminder(self, reminder_id: str) -> bool:
        normalized_id = reminder_id.strip()
        if not normalized_id:
            logger.warning("google_tasks_delete_rejected empty_id")
            return False

        logger.info("google_tasks_delete_started")
        try:
            client = await self._get_client()
            await self._execute(
                lambda: client.tasks()
                .delete(tasklist=self._tasklist_id, task=normalized_id)
                .execute()
            )
        except Exception:
            logger.exception("google_tasks_delete_failed")
            return False

        logger.info("google_tasks_delete_finished")
        return True

    async def update_reminder(self, reminder_id: str, new_title: str) -> bool:
        normalized_id = reminder_id.strip()
        normalized_title = new_title.strip()
        if not normalized_id:
            logger.warning("google_tasks_update_rejected empty_id")
            return False
        if not normalized_title:
            logger.warning("google_tasks_update_rejected empty_title")
            return False

        logger.info("google_tasks_update_started")
        try:
            client = await self._get_client()
            await self._execute(
                lambda: client.tasks()
                .update(
                    tasklist=self._tasklist_id,
                    task=normalized_id,
                    body={"id": normalized_id, "title": normalized_title},
                )
                .execute()
            )
        except Exception:
            logger.exception("google_tasks_update_failed")
            return False

        logger.info("google_tasks_update_finished")
        return True

    async def update_reminder_due(self, reminder_id: str, due_date: datetime) -> bool:
        normalized_id = reminder_id.strip()
        if not normalized_id:
            logger.warning("google_tasks_due_rejected empty_id")
            return False
        if due_date.utcoffset() is None:
            logger.warning("google_tasks_due_rejected naive_due_date")
            return False

        due_value = _format_task_due(due_date)
        logger.info("google_tasks_due_started")
        try:
            client = await self._get_client()
            await self._execute(
                lambda: client.tasks()
                .update(
                    tasklist=self._tasklist_id,
                    task=normalized_id,
                    body={"id": normalized_id, "due": due_value},
                )
                .execute()
            )
        except Exception:
            logger.exception("google_tasks_due_failed")
            return False

        logger.info("google_tasks_due_finished")
        return True

    async def _get_client(self) -> TasksApiClient:
        if self._client is not None:
            return self._client

        async with self._client_lock:
            if self._client is None:
                self._client = await asyncio.to_thread(self._client_factory)
            return self._client

    def _build_client(self) -> TasksApiClient:
        if not self._credentials_path.is_file():
            raise ConfigurationError(
                f"Google credentials file not found: {self._credentials_path}. "
                "Set GOOGLE_CREDENTIALS_PATH to a service account JSON key."
            )

        try:
            credentials = service_account.Credentials.from_service_account_file(
                str(self._credentials_path),
                scopes=list(TASKS_SCOPES),
            )
            credentials = credentials.with_subject(self._delegated_user)
        except (GoogleAuthError, ValueError, KeyError) as exc:
            raise ConfigurationError(
                f"Invalid Google service account file: {self._credentials_path}"
            ) from exc

        logger.info("google_tasks_client_built delegated_user=%s", self._delegated_user)
        return cast(
            TasksApiClient,
            build("tasks", "v1", credentials=credentials, cache_discovery=False),
        )

    async def _execute(self, call: Callable[[], dict[str, Any]]) -> dict[str, Any]:
        try:
            return await asyncio.wait_for(
                asyncio.to_thread(call),
                timeout=self._timeout_seconds,
            )
        except asyncio.TimeoutError as exc:
            raise ConfigurationError(
                f"Google Tasks did not answer within {self._timeout_seconds}s"
            ) from exc
        except HttpError as exc:
            status = getattr(exc, "status_code", None) or getattr(exc.resp, "status", None)
            raise ConfigurationError(f"Google Tasks API error (status={status})") from exc
        except GoogleAuthError as exc:
            raise ConfigurationError("Google Tasks authentication failed") from exc
        except Exception as exc:
            logger.exception("google_tasks_call_failed error=%s", str(exc))
            raise ConfigurationError("Google Tasks request failed") from exc


def _format_task_due(due_date: datetime) -> str:
    """Format a due datetime as RFC 3339 for the Google Tasks API."""
    return due_date.isoformat()


def _parse_task_due(value: str) -> datetime | None:
    text = value.strip()
    if not text:
        return None
    normalized = text[:-1] + "+00:00" if text.endswith("Z") else text
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        return None
    return parsed


def _normalize_due_stamp(value: str) -> str:
    """Convert a Google Tasks RFC 3339 due into the stamp format used by handlers."""
    parsed = _parse_task_due(value)
    if parsed is None:
        return value.strip()
    local = parsed
    return (
        f"{local.year}-{local.month}-{local.day}T{local.hour}:{local.minute}:"
        f"{local.second:02d}"
    )


def _is_due_before(due_raw: str, due_before: datetime) -> bool:
    parsed = _parse_task_due(due_raw)
    if parsed is None:
        return False
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=due_before.tzinfo)
    return parsed < due_before

