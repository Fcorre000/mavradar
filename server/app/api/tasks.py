"""POST /tasks/*: calls from Cloud Tasks and Cloud Scheduler, never from a node or the internet
(D5). verify_scheduler runs first on every route here, before the body is read."""

from collections.abc import Callable
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict
from pydantic.alias_generators import to_camel

from app.api.deps import get_controller_factory, verify_scheduler
from app.controllers.ingest import IngestController
from app.services.blockage_checks import BlockageCheckIn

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
