from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from googleapiclient.errors import HttpError  # type: ignore[import-untyped]

from nova_agent.core.exceptions import ConfigurationError
from nova_agent.services.tasks.google_tasks import GoogleTasksService

KYIV = ZoneInfo("Europe/Kyiv")
DUE = datetime(2027, 1, 31, tzinfo=KYIV)


class _FakeRequest:
    def __init__(self, result: dict[str, Any] | None = None, error: Exception | None = None) -> None:
        self._result = result or {"id": "task-1"}
        self._error = error

    def execute(self) -> dict[str, Any]:
        if self._error is not None:
            raise self._error
        return self._result


class _FakeTasksResource:
    def __init__(self) -> None:
        self.inserts: list[dict[str, Any]] = []
        self.error: Exception | None = None

    def insert(self, *, tasklist: str, body: dict[str, Any]) -> _FakeRequest:
        self.inserts.append({"tasklist": tasklist, "body": body})
        return _FakeRequest(error=self.error)


class _FakeTasksClient:
    def __init__(self) -> None:
        self.tasks_resource = _FakeTasksResource()

    def tasks(self) -> _FakeTasksResource:
        return self.tasks_resource


def _build_service(client: _FakeTasksClient | None = None) -> tuple[GoogleTasksService, _FakeTasksClient]:
    fake = client or _FakeTasksClient()
    service = GoogleTasksService(
        credentials_path="ignored.json",
        delegated_user="maliyov533@gmail.com",
        client_factory=lambda: fake,
    )
    return service, fake


@pytest.mark.asyncio
async def test_create_task_posts_title_and_rfc3339_due() -> None:
    service, client = _build_service()

    assert await service.create_task(title="Buy milk", due_date=DUE) is True
    assert client.tasks_resource.inserts == [
        {
            "tasklist": "@default",
            "body": {"title": "Buy milk", "due": DUE.isoformat()},
        }
    ]


@pytest.mark.asyncio
async def test_create_task_omits_due_when_absent() -> None:
    service, client = _build_service()

    assert await service.create_task(title="Buy milk") is True
    assert client.tasks_resource.inserts[0]["body"] == {"title": "Buy milk"}


@pytest.mark.asyncio
async def test_create_task_rejects_empty_title() -> None:
    service, client = _build_service()

    assert await service.create_task(title="  ") is False
    assert client.tasks_resource.inserts == []


@pytest.mark.asyncio
async def test_create_task_rejects_naive_due_date() -> None:
    service, client = _build_service()

    assert await service.create_task(title="Buy milk", due_date=datetime(2027, 1, 31)) is False
    assert client.tasks_resource.inserts == []


def _http_error(status: int) -> HttpError:
    class _Response:
        def __init__(self) -> None:
            self.status = status
            self.reason = "denied"

    return HttpError(resp=_Response(), content=b"{}")  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_create_task_returns_false_on_http_error() -> None:
    client = _FakeTasksClient()
    client.tasks_resource.error = _http_error(403)
    service, _ = _build_service(client)

    assert await service.create_task(title="Buy milk") is False


def test_service_rejects_blank_delegated_user() -> None:
    with pytest.raises(ConfigurationError):
        GoogleTasksService(credentials_path="ignored.json", delegated_user="  ")
