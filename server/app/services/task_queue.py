"""TaskQueue: delayed calls back to this service, through Cloud Tasks (D5, SD4 messages 3 and 4).

The server has no CPU between requests, so a timer can't be a sleep or a thread: it is an HTTP task
that Cloud Tasks sends at its time, signed with the scheduler service account's identity token.
A thin wrapper, so tests use FakeTaskQueue instead.
"""

import json
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from google.api_core.exceptions import AlreadyExists
from google.cloud import tasks_v2

logger = logging.getLogger(__name__)

CREATE_TIMEOUT_S = 5


class TaskQueue(Protocol):
    async def schedule(self, name: str, path: str, body: Mapping[str, object], at: datetime) -> None:
        """Calls POST `path` on this service at `at`. A task with the same name is only created
        once, so scheduling again after a failed request is safe. Raises if the task can't be made."""
        ...


class CloudTasksQueue:
    def __init__(
        self, client: tasks_v2.CloudTasksAsyncClient, queue: str, service_url: str, service_account: str
    ) -> None:
        self._client = client
        self._queue = queue  # projects/{project}/locations/{location}/queues/{queue}
        self._service_url = service_url.rstrip("/")
        self._service_account = service_account

    async def schedule(self, name: str, path: str, body: Mapping[str, object], at: datetime) -> None:
        task = tasks_v2.Task(
            name=f"{self._queue}/tasks/{name}",
            schedule_time=at,
            http_request=tasks_v2.HttpRequest(
                http_method=tasks_v2.HttpMethod.POST,
                url=self._service_url + path,
                headers={"Content-Type": "application/json"},
                body=json.dumps(body).encode(),
                # verify_scheduler checks this token: its audience is the service URL, its email
                # the scheduler service account.
                oidc_token=tasks_v2.OidcToken(
                    service_account_email=self._service_account, audience=self._service_url
                ),
            ),
        )
        try:
            await self._client.create_task(parent=self._queue, task=task, timeout=CREATE_TIMEOUT_S)  # pyright: ignore[reportUnknownMemberType]  (untyped retry arg)
        except AlreadyExists:
            pass  # made by an earlier try of the same request


class DisabledTaskQueue:
    """For a server with no Cloud Tasks settings (local runs). Blocked alerts never go out, so it
    says so loudly every time."""

    async def schedule(self, name: str, path: str, body: Mapping[str, object], at: datetime) -> None:
        logger.error(
            "Cloud Tasks isn't configured (MAVRADAR_SERVICE_URL, MAVRADAR_SCHEDULER_SA_EMAIL); "
            "task %s dropped, so no blocked alert will follow",
            name,
        )


@dataclass(frozen=True)
class ScheduledTask:
    name: str
    path: str
    body: Mapping[str, object]
    at: datetime


class FakeTaskQueue:
    """Records tasks for tests, which then post them to the route themselves."""

    def __init__(self) -> None:
        self.tasks: list[ScheduledTask] = []
        self.fail_next = 0

    async def schedule(self, name: str, path: str, body: Mapping[str, object], at: datetime) -> None:
        if self.fail_next:
            self.fail_next -= 1
            raise ConnectionError("Cloud Tasks unavailable")
        if all(task.name != name for task in self.tasks):
            self.tasks.append(ScheduledTask(name, path, dict(body), at))
