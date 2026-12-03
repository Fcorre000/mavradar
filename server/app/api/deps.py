"""Providers that hand the objects the lifespan built to routes through Depends.

Tests swap any of them with app.dependency_overrides.
"""

import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Annotated, cast

from fastapi import Depends, Header, HTTPException, Request, status

from app.config import Settings
from app.controllers.ingest import IngestController
from app.repositories.base import Repositories
from app.services.alert_policy import AlertPolicy
from app.services.auth import Node, NodeAuthenticator
from app.services.blockage_checks import BlockageChecks
from app.services.crossing_tracker import CrossingTracker
from app.services.device_sync import DeviceSync
from app.services.event_log import EventLog
from app.services.node_monitor import NodeMonitor
from app.services.notifications import NotificationService
from app.services.scheduler_auth import TokenVerifier, is_scheduler
from app.services.subscriptions import SubscriptionMap
from app.services.task_queue import TaskQueue

logger = logging.getLogger(__name__)


def get_settings(request: Request) -> Settings:
    return cast(Settings, request.app.state.settings)


def get_repositories(request: Request) -> Repositories:
    return cast(Repositories, request.app.state.repositories)


def get_event_log(request: Request) -> EventLog:
    return cast(EventLog, request.app.state.event_log)


def get_crossing_tracker(request: Request) -> CrossingTracker:
    return cast(CrossingTracker, request.app.state.crossing_tracker)


def get_alert_policy(request: Request) -> AlertPolicy:
    return cast(AlertPolicy, request.app.state.alert_policy)


def get_notification_service(request: Request) -> NotificationService:
    return cast(NotificationService, request.app.state.notifications)


def get_subscriptions(request: Request) -> SubscriptionMap:
    return cast(SubscriptionMap, request.app.state.subscriptions)


def get_node_monitor(request: Request) -> NodeMonitor:
    return cast(NodeMonitor, request.app.state.node_monitor)


def get_device_sync(request: Request) -> DeviceSync:
    return cast(DeviceSync, request.app.state.device_sync)


def get_clock() -> Callable[[], datetime]:
    """The time the offline check uses. Tests move it forward instead of waiting."""
    return lambda: datetime.now(UTC)


def get_task_queue(request: Request) -> TaskQueue:
    return cast(TaskQueue, request.app.state.task_queue)


def get_token_verifier(request: Request) -> TokenVerifier:
    return cast(TokenVerifier, request.app.state.token_verifier)


def get_blockage_checks(
    request: Request,
    queue: Annotated[TaskQueue, Depends(get_task_queue)],
    tracker: Annotated[CrossingTracker, Depends(get_crossing_tracker)],
    policy: Annotated[AlertPolicy, Depends(get_alert_policy)],
    repositories: Annotated[Repositories, Depends(get_repositories)],
    notifications: Annotated[NotificationService, Depends(get_notification_service)],
) -> BlockageChecks:
    lock = cast(asyncio.Lock, request.app.state.blockage_lock)
    return BlockageChecks(queue, tracker, policy, repositories.alert_log, notifications, lock)


async def verify_scheduler(
    settings: Annotated[Settings, Depends(get_settings)],
    verifier: Annotated[TokenVerifier, Depends(get_token_verifier)],
    authorization: Annotated[str | None, Header()] = None,
) -> None:
    """401 or 403 unless the request carries a Google-signed identity token from the scheduler
    service account, addressed to this service (backend guide, section 6). Fails closed: with no
    service URL or account configured, every call is refused."""
    audience, account = settings.service_url, settings.scheduler_sa_email
    if not audience or not account:
        logger.error(
            "a /tasks call was refused: MAVRADAR_SERVICE_URL or MAVRADAR_SCHEDULER_SA_EMAIL isn't set"
        )
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "task calls aren't configured")
    scheme, _, token = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "missing identity token")
    try:
        claims = await verifier.verify(token, audience)
    except ValueError:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid identity token") from None
    if not is_scheduler(claims, account):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "not the scheduler")


def verify_node(
    settings: Annotated[Settings, Depends(get_settings)],
    x_node_key: Annotated[str | None, Header()] = None,
) -> Node:
    """The node behind the X-Node-Key header, or 401. Reads the node list through get_settings on
    every request, so a test that overrides the settings also sets which nodes exist. FastAPI runs
    this before it validates the body, so a bad key gets 401 even with a bad event."""
    node = NodeAuthenticator(settings.nodes).verify(x_node_key)
    if node is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "unknown node or wrong key")
    return node


def get_controller_factory(
    settings: Annotated[Settings, Depends(get_settings)],
    event_log: Annotated[EventLog, Depends(get_event_log)],
    tracker: Annotated[CrossingTracker, Depends(get_crossing_tracker)],
    policy: Annotated[AlertPolicy, Depends(get_alert_policy)],
    subscriptions: Annotated[SubscriptionMap, Depends(get_subscriptions)],
    repositories: Annotated[Repositories, Depends(get_repositories)],
    notifications: Annotated[NotificationService, Depends(get_notification_service)],
    monitor: Annotated[NodeMonitor, Depends(get_node_monitor)],
    checks: Annotated[BlockageChecks, Depends(get_blockage_checks)],
) -> Callable[[str], IngestController]:
    """A controller for one crossing. Task routes name the crossing in the body, not a node key."""

    def build(crossing_id: str) -> IngestController:
        return IngestController(
            event_log,
            tracker,
            policy,
            subscriptions,
            repositories,
            notifications,
            alert_mode=settings.alert_mode(crossing_id),
            node_ids=settings.node_ids(crossing_id),
            monitor=monitor,
            checks=checks,
        )

    return build


def get_ingest_controller(
    node: Annotated[Node, Depends(verify_node)],
    controllers: Annotated[Callable[[str], IngestController], Depends(get_controller_factory)],
) -> IngestController:
    # FastAPI runs verify_node once per request even though the route asks for it too.
    return controllers(node.crossing_id)
