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

from nova_agent.config.constants import DEFAULT_TIMEOUT_SECONDS, EVENT_SUMMARY_MAX_LENGTH
from nova_agent.core.exceptions import ConfigurationError

logger = logging.getLogger(__name__)

TASKS_SCOPES = ("https://www.googleapis.com/auth/tasks",)
DEFAULT_TASK_LIST_ID = "@default"


@runtime_checkable
class TasksService(Protocol):
    """Capability for persisting a captured task."""

    async def create_task(self, title: str, due_date: datetime | None = None) -> bool:
        """Create a task. Returns ``True`` on success, ``False`` on failure."""
        ...


class TasksApiRequest(Protocol):
    def execute(self) -> dict[str, Any]:
        ...


class TasksResource(Protocol):
    def insert(self, *, tasklist: str, body: dict[str, Any]) -> TasksApiRequest:
        ...


class TasksApiClient(Protocol):
    """Slice of the Google Tasks v1 resource this service actually uses."""

    def tasks(self) -> TasksResource:
        ...


class GoogleTasksService:
    """Creates tasks on a Google account via the Tasks API and a service account.

    Uses the same service-account JSON as Google Calendar. When
    ``delegated_user`` is set, credentials impersonate that user (domain-wide
    delegation). Personal Gmail Task lists cannot be shared with a service
    account the way calendars can, so delegation is the supported path for a
    real user's default list (``@default``).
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
            body["due"] = due_date.isoformat()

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
