"""NodeMonitor: what the server knows about each field node, from its heartbeats (SD5) and the
once-a-minute offline check (SD6).

Built once by the lifespan and kept in memory. Each heartbeat refreshes the node's last-seen time
(server clock), hands its state to the CrossingTracker, and checks its readings against the health
limits. Nothing here sends a push: a heartbeat never alerts (UC2 3b), and the offline check only
says which crossings are due a "status unknown" note.

The monitor also remembers which Firestore writes are still owed, so a failed save is redone by the
next heartbeat instead of being lost when the node drops the one that failed (SD5: heartbeats are
never resent).
"""

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import assert_never

from app.config import HealthLimits, NodeConfig
from app.contract import (
    NODE_OFFLINE_AFTER_S,
    HeartbeatIn,
    NodeDoc,
    NodeHealthDoc,
    NodeOnline,
    NodeStatus,
    ReportedState,
    SensorDoc,
)
from app.domain.node_health import HealthFlag, health_flags
from app.services.crossing_tracker import CrossingTracker, ReconcileOutcome

logger = logging.getLogger(__name__)

# The full health snapshot goes to nodes/{nodeId} this often (OQ7); the raw stream goes to logs.
SNAPSHOT_EVERY = timedelta(minutes=5)
SENSOR_NAME = "Crossing node"
# Three missed heartbeats (contract/timing.json), matching the app's Unknown.
OFFLINE_AFTER = timedelta(seconds=NODE_OFFLINE_AFTER_S)
# The app's SENSOR_OFFLINE_NOTICE_MIN: followers hear "status unknown" once a node is this quiet.
NOTE_AFTER = timedelta(minutes=10)


class Unsaved(StrEnum):
    """A Firestore write a heartbeat made necessary that hasn't landed yet."""

    CROSSING = "crossing"  # the whole crossings/{id} document: its state or sensor changed
    BLOCKAGE = "blockage"  # blockages/{id}: a blockage ended, so its told record must go
    NODES = "nodes"  # nodes/{id} status offline, for each of the crossing's silent nodes (UC3 step 5)


@dataclass(frozen=True)
class HeartbeatResult:
    reconciled: ReconcileOutcome | None  # None: the crossing's state didn't change
    new_flags: tuple[HealthFlag, ...]  # flags this heartbeat raised that the last one didn't


@dataclass(frozen=True)
class NoteDue:
    """A crossing without a working sensor long enough for the "status unknown" note (SD6): its node
    went quiet, or keeps saying its radar is broken."""

    node_id: str
    crossing_id: str
    last_seen: datetime | None  # last heard from with a working radar; None: not in this run


@dataclass(frozen=True)
class NodeCheck:
    went_offline: tuple[str, ...]  # node IDs this check marked offline
    notes: tuple[NoteDue, ...]

    def notes_for(self, crossing_id: str) -> list[NoteDue]:
        return [note for note in self.notes if note.crossing_id == crossing_id]


@dataclass
class _Node:
    crossing_id: str
    config: NodeConfig
    last_seen: datetime | None  # when the server received the last heartbeat; None: never, this run
    status: NodeOnline
    flags: tuple[HealthFlag, ...]
    heartbeat: HeartbeatIn | None  # None for a node reloaded at startup and not heard from since
    snapshot_at: datetime | None = None  # last snapshot handed out for saving
    snapshot_stale: bool = True  # status or flags changed since then
    noted: bool = False  # this outage's "status unknown" note has gone out (UC3 4b)
    working_at: datetime | None = None  # last heard from with a working radar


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
    def __init__(
        self, tracker: CrossingTracker, limits: HealthLimits, started_at: datetime | None = None
    ) -> None:
        self._tracker = tracker
        self._limits = limits
        # Nothing is declared offline until one threshold after this (UC3 2a), so a restart
        # never looks like an outage.
        self._started_at = started_at or datetime.now(UTC)
        self._nodes: dict[str, _Node] = {}
        self._unsaved: dict[str, set[Unsaved]] = {}

    def record(self, heartbeat: HeartbeatIn, config: NodeConfig, received_at: datetime) -> HeartbeatResult:
        """SD5 messages 11 to 17. No await anywhere in here, so two heartbeats can't interleave."""
        crossing_id = config.crossing_id
        battery_ok = self.sensor(crossing_id).battery_ok
        previous = self._nodes.get(heartbeat.node_id)
        first = previous is None or previous.heartbeat is None  # in this run of the server
        flags = health_flags(heartbeat, self._limits)
        status = _online(heartbeat)

        if previous is not None and previous.status is NodeOnline.OFFLINE:
            # No "back online" note goes out (UC2 3a); the app just shows live status again.
            logger.info("node back online", extra={"node_id": heartbeat.node_id, "crossing_id": crossing_id})
        node = previous or _Node(crossing_id, config, received_at, status, flags, heartbeat)
        node.snapshot_stale |= previous is not None and (status, flags) != (previous.status, previous.flags)
        node.last_seen, node.status, node.flags, node.heartbeat = received_at, status, flags, heartbeat
        if heartbeat.status is not NodeStatus.FAULTED:
            node.working_at = received_at
            node.noted = False  # the outage, if there was one, is over
        node.crossing_id, node.config = crossing_id, config
        self._nodes[heartbeat.node_id] = node

        reconciled = self._tracker.reconcile(
            crossing_id,
            _crossing_state(heartbeat),
            heartbeat.sent_at,
            events_waiting=bool(heartbeat.buffered_events),
        )
        if reconciled is not None:
            self._log_reconcile(heartbeat, crossing_id, reconciled)
            self._owe(crossing_id, Unsaved.CROSSING)
            if reconciled.ended_blockage:
                self._owe(crossing_id, Unsaved.BLOCKAGE)
        if first or self.sensor(crossing_id).battery_ok != battery_ok:
            # The app shows the battery warning, and a deploy may have changed the alert mode.
            self._owe(crossing_id, Unsaved.CROSSING)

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

    def crossing_last_seen(self, crossing_id: str) -> datetime | None:
        """The latest heartbeat from any of the crossing's nodes."""
        seen = [n.last_seen for n in self._nodes.values() if n.crossing_id == crossing_id and n.last_seen]
        return max(seen, default=None)

    def offline_nodes(self, crossing_id: str) -> list[str]:
        return sorted(
            node_id
            for node_id, node in self._nodes.items()
            if node.crossing_id == crossing_id and node.status is NodeOnline.OFFLINE
        )

    def restore(self, node_id: str, config: NodeConfig, doc: NodeDoc, now: datetime) -> None:
        """Puts back what nodes/{nodeId} saved before a restart (UC3 2a). An outage that had lasted
        past the note before the restart already had its note, so it doesn't get a second."""
        if node_id in self._nodes:
            return
        offline = doc.status is NodeOnline.OFFLINE
        self._nodes[node_id] = _Node(
            crossing_id=config.crossing_id,
            config=config,
            last_seen=doc.last_seen_at,
            status=doc.status,
            flags=tuple(HealthFlag(f) for f in doc.flags if f in HealthFlag._value2member_map_),
            heartbeat=None,
            snapshot_at=None,
            snapshot_stale=False,  # nodes/{nodeId} already says this
            noted=offline and now - doc.last_seen_at >= NOTE_AFTER,
            # shortcut: when a radar broke isn't saved, so a server restart while it's still broken
            # sends the note again. Save the time in nodes/{nodeId} if restarts become common.
            working_at=doc.last_seen_at,
        )

    def check(self, now: datetime, configs: Mapping[str, NodeConfig]) -> NodeCheck:
        """SD6 messages 2 to 5, for every configured node. Marks newly silent nodes offline, sets
        their crossings to sensorOffline, and says which crossings are due their one note. No
        await in here, so two overlapping checks can't both send a note."""
        went_offline: list[str] = []
        notes: list[NoteDue] = []
        for node_id, config in sorted(configs.items()):
            node = self._nodes.get(node_id)
            last_seen = node.last_seen if node else None
            if now - self._since_start(last_seen) > OFFLINE_AFTER:
                if node is None:
                    node = _Node(config.crossing_id, config, None, NodeOnline.ONLINE, (), None)
                    self._nodes[node_id] = node
                if node.status is not NodeOnline.OFFLINE:
                    node.status = NodeOnline.OFFLINE
                    went_offline.append(node_id)
                    # Any open blockage stays open: silence says nothing about the train (UC3 3a).
                    if self._tracker.mark_offline(node.crossing_id):
                        self._owe(node.crossing_id, Unsaved.CROSSING)
                    self._owe(node.crossing_id, Unsaved.NODES)
                    logger.warning(
                        "node offline: no heartbeat since %s",
                        last_seen.isoformat() if last_seen else "before the server started",
                        extra={"node_id": node_id, "crossing_id": node.crossing_id},
                    )
            if node is None or node.noted:
                continue
            # Counts from the last working radar, not the last heartbeat: a node that keeps saying
            # its radar is broken leaves followers just as much in the dark (UC1 5e).
            if now - self._since_start(node.working_at) >= NOTE_AFTER:
                node.noted = True  # before anything is sent, so the note can only go once
                notes.append(NoteDue(node_id, node.crossing_id, node.working_at))
        return NodeCheck(tuple(went_offline), tuple(notes))

    def _since_start(self, at: datetime | None) -> datetime:
        """When to count from: before the first heartbeat of this run it's the start, not never."""
        return max(at, self._started_at) if at else self._started_at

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
        if node is None or node.heartbeat is None or node.last_seen is None:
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
