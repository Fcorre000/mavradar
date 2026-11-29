"""NodeMonitor: what the server knows about each field node, from its heartbeats (SD5).

Built once by the lifespan and kept in memory. Each heartbeat refreshes the node's last-seen time
(server clock), hands its state to the CrossingTracker, and checks its readings against the health
limits. Nothing here sends a push: a heartbeat never alerts (UC2 3b).

The monitor also remembers which Firestore writes are still owed, so a failed save is redone by the
next heartbeat instead of being lost when the node drops the one that failed (SD5: heartbeats are
never resent).
"""

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import assert_never

from app.config import HealthLimits, NodeConfig
from app.contract import HeartbeatIn, NodeDoc, NodeHealthDoc, NodeOnline, NodeStatus, ReportedState, SensorDoc
from app.domain.node_health import HealthFlag, health_flags
from app.services.crossing_tracker import CrossingTracker, ReconcileOutcome

logger = logging.getLogger(__name__)

# The full health snapshot goes to nodes/{nodeId} this often (OQ7); the raw stream goes to logs.
SNAPSHOT_EVERY = timedelta(minutes=5)
SENSOR_NAME = "Crossing node"


class Unsaved(StrEnum):
    """A Firestore write a heartbeat made necessary that hasn't landed yet."""

    CROSSING = "crossing"  # the whole crossings/{id} document: its state or sensor changed
    BLOCKAGE = "blockage"  # blockages/{id}: a blockage ended, so its told record must go


@dataclass(frozen=True)
class HeartbeatResult:
    reconciled: ReconcileOutcome | None  # None: the crossing's state didn't change
    new_flags: tuple[HealthFlag, ...]  # flags this heartbeat raised that the last one didn't


@dataclass
class _Node:
    crossing_id: str
    config: NodeConfig
    last_seen: datetime  # when the server received the last heartbeat
    status: NodeOnline
    flags: tuple[HealthFlag, ...]
    heartbeat: HeartbeatIn
    snapshot_at: datetime | None = None  # last snapshot handed out for saving
    snapshot_stale: bool = True  # status or flags changed since then


def _crossing_state(heartbeat: HeartbeatIn) -> ReportedState:
    """The state the crossing should show. A calibrating or faulted node has no working sensor, so
    phones see Unknown and nothing alerts (UC2 4a)."""
    match heartbeat.status:
        case NodeStatus.DETECTING:
            return heartbeat.state
        case NodeStatus.CALIBRATING | NodeStatus.FAULTED:
            return ReportedState.SENSOR_OFFLINE
        case _:
            assert_never(heartbeat.status)


def _online(heartbeat: HeartbeatIn) -> NodeOnline:
    # A faulted node is still talking to us; its flag says what's wrong.
    match heartbeat.status:
        case NodeStatus.CALIBRATING:
            return NodeOnline.CALIBRATING
        case NodeStatus.DETECTING | NodeStatus.FAULTED:
            return NodeOnline.ONLINE
        case _:
            assert_never(heartbeat.status)


class NodeMonitor:
    def __init__(self, tracker: CrossingTracker, limits: HealthLimits) -> None:
        self._tracker = tracker
        self._limits = limits
        self._nodes: dict[str, _Node] = {}
        self._unsaved: dict[str, set[Unsaved]] = {}

    def record(self, heartbeat: HeartbeatIn, config: NodeConfig, received_at: datetime) -> HeartbeatResult:
        """SD5 messages 11 to 17. No await anywhere in here, so two heartbeats can't interleave."""
        crossing_id = config.crossing_id
        battery_ok = self.sensor(crossing_id).battery_ok
        previous = self._nodes.get(heartbeat.node_id)
        flags = health_flags(heartbeat, self._limits)
        status = _online(heartbeat)

        node = previous or _Node(crossing_id, config, received_at, status, flags, heartbeat)
        node.snapshot_stale |= previous is not None and (status, flags) != (previous.status, previous.flags)
        node.last_seen, node.status, node.flags, node.heartbeat = received_at, status, flags, heartbeat
        node.crossing_id, node.config = crossing_id, config
        self._nodes[heartbeat.node_id] = node

        reconciled = self._tracker.reconcile(crossing_id, _crossing_state(heartbeat), heartbeat.sent_at)
        if reconciled is not None:
            self._log_reconcile(heartbeat, crossing_id, reconciled)
            self._owe(crossing_id, Unsaved.CROSSING)
            if reconciled.ended_blockage:
                self._owe(crossing_id, Unsaved.BLOCKAGE)
        if self.sensor(crossing_id).battery_ok != battery_ok:
            self._owe(crossing_id, Unsaved.CROSSING)  # the app shows the battery warning

        new_flags = tuple(flag for flag in flags if previous is None or flag not in previous.flags)
        if new_flags:
            logger.warning(
                "node health out of range: %s",
                ", ".join(new_flags),
                extra={"node_id": heartbeat.node_id, "crossing_id": crossing_id},
            )
        return HeartbeatResult(reconciled, new_flags)

    @staticmethod
    def _log_reconcile(heartbeat: HeartbeatIn, crossing_id: str, outcome: ReconcileOutcome) -> None:
        extra = {"node_id": heartbeat.node_id, "crossing_id": crossing_id}
        if outcome.restored:
            # Back from offline, or the first heartbeat since a restart (UC2 3a). No "back online"
            # note goes out; the app just shows live status again.
            logger.info("crossing restored from heartbeat: %s", outcome.after, extra=extra)
        else:
            # UC2 3b: an event went missing. The node's state wins, with no train alert.
            logger.warning(
                "state mismatch: server had %s, node reports %s; adopted",
                outcome.before,
                outcome.after,
                extra=extra,
            )

    def sensor(self, crossing_id: str) -> SensorDoc:
        """The crossing document's sensor summary (OQ12, D2): the battery is fine unless one of the
        crossing's nodes reports it low. With no heartbeat yet, there is nothing to warn about."""
        low = any(
            HealthFlag.BATTERY_LOW in node.flags
            for node in self._nodes.values()
            if node.crossing_id == crossing_id
        )
        return SensorDoc(name=SENSOR_NAME, battery_ok=not low)

    def last_seen(self, node_id: str) -> datetime | None:
        node = self._nodes.get(node_id)
        return node.last_seen if node else None

    def _owe(self, crossing_id: str, write: Unsaved) -> None:
        self._unsaved.setdefault(crossing_id, set()).add(write)

    def take_unsaved(self, crossing_id: str) -> frozenset[Unsaved]:
        """The writes owed for this crossing, now handed to the caller. If they fail, give them back
        with return_unsaved, so a later heartbeat redoes them."""
        return frozenset(self._unsaved.pop(crossing_id, set()))

    def return_unsaved(self, crossing_id: str, writes: frozenset[Unsaved]) -> None:
        self._unsaved.setdefault(crossing_id, set()).update(writes)

    def take_snapshot(self, node_id: str, now: datetime) -> NodeDoc | None:
        """nodes/{nodeId} when a snapshot is due (every 5 minutes, or sooner when the node's status
        or flags change, so the maintainer sees it), else None. Hands it out once; if the write
        fails, call snapshot_failed so the next heartbeat tries again."""
        node = self._nodes.get(node_id)
        if node is None:
            return None
        due = node.snapshot_stale or node.snapshot_at is None or now - node.snapshot_at >= SNAPSHOT_EVERY
        if not due:
            return None
        node.snapshot_at, node.snapshot_stale = now, False
        hb = node.heartbeat
        return NodeDoc(
            crossing_id=node.crossing_id,
            side=node.config.side,
            last_seen_at=node.last_seen,
            status=node.status,
            health=NodeHealthDoc(
                battery_voltage=hb.battery_voltage,
                enclosure_temp_c=hb.enclosure_temp_c,
                uptime_sec=hb.uptime_sec,
                signal_dbm=hb.signal_dbm,
                buffered_events=hb.buffered_events,
            ),
            flags=[flag.value for flag in node.flags],
            software_version=hb.software_version,
            map_version=hb.map_version,
        )

    def snapshot_failed(self, node_id: str) -> None:
        node = self._nodes.get(node_id)
        if node is not None:
            node.snapshot_stale = True
