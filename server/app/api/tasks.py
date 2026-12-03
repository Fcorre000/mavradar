"""POST /tasks/*: calls from Cloud Tasks and Cloud Scheduler, never from a node or the internet
(D5). verify_scheduler runs first on every route here, before the body is read."""

import logging
from collections.abc import Callable
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict
from pydantic.alias_generators import to_camel

from app.api.deps import (
    get_clock,
    get_controller_factory,
    get_device_sync,
    get_node_monitor,
    get_repositories,
    get_settings,
    verify_scheduler,
)
from app.config import Settings
from app.controllers.ingest import IngestController, check_nodes
from app.repositories.base import Repositories
from app.services.blockage_checks import BlockageCheckIn
from app.services.device_sync import DeviceSync
from app.services.node_monitor import NodeMonitor

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/tasks", dependencies=[Depends(verify_scheduler)])


class TaskAck(BaseModel):
    """Cloud Tasks only looks at the status code: 2xx is done, anything else is retried."""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, frozen=True)

    crossing_id: str


@router.post("/blockage-check")
async def post_blockage_check(
    check: BlockageCheckIn,
    controllers: Annotated[Callable[[str], IngestController], Depends(get_controller_factory)],
) -> TaskAck:
    await controllers(check.crossing_id).post_blockage_check(check)
    return TaskAck(crossing_id=check.crossing_id)


class CheckNodesAck(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, frozen=True)

    went_offline: list[str]
    notes: int


@router.post("/check-nodes")
async def post_check_nodes(
    clock: Annotated[Callable[[], datetime], Depends(get_clock)],
    settings: Annotated[Settings, Depends(get_settings)],
    monitor: Annotated[NodeMonitor, Depends(get_node_monitor)],
    controllers: Annotated[Callable[[str], IngestController], Depends(get_controller_factory)],
) -> CheckNodesAck:
    """Once a minute, from Cloud Scheduler (SD6)."""
    result = await check_nodes(clock(), settings, monitor, controllers)
    return CheckNodesAck(went_offline=list(result.went_offline), notes=len(result.notes))


class SyncAck(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, frozen=True)

    changed: int


@router.post("/sync-devices")
async def post_sync_devices(
    sync: Annotated[DeviceSync, Depends(get_device_sync)],
    repositories: Annotated[Repositories, Depends(get_repositories)],
) -> SyncAck:
    """Once a minute, from Cloud Scheduler (SD8). A failed read gets 503; the next run picks it up,
    since the last sync time only moves once a read has worked."""
    try:
        changed = await sync.sync(repositories.tokens)
    except Exception:
        logger.exception("syncing devices failed")
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "sync failed, retry") from None
    return SyncAck(changed=changed)
