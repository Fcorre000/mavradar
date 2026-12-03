"""POST /heartbeats: a field node saying it's alive, every 30 seconds (SD5)."""

from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict
from pydantic.alias_generators import to_camel

from app.api.deps import get_ingest_controller, get_settings, verify_node
from app.config import Settings
from app.contract import HeartbeatIn
from app.controllers.ingest import IngestController
from app.services.auth import Node

router = APIRouter()


class HeartbeatAck(BaseModel):
    """The node acts only on the status code (SD5). Not in contract/."""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, frozen=True)

    node_id: str


@router.post("/heartbeats")
async def post_heartbeat(
    heartbeat: HeartbeatIn,
    node: Annotated[Node, Depends(verify_node)],
    settings: Annotated[Settings, Depends(get_settings)],
    controller: Annotated[IngestController, Depends(get_ingest_controller)],
) -> HeartbeatAck:
    # HeartbeatIn is the contract's heartbeat.schema.json; a body that doesn't match gets 422.
    await controller.post_heartbeat(heartbeat, node, settings.nodes[node.node_id])
    return HeartbeatAck(node_id=heartbeat.node_id)
