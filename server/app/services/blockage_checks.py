"""BlockageChecks: the blocked alert, sent 1, 3 or 5 minutes into a blockage (SD4, UC1 5b).

When a crossing becomes blocked, three Cloud Tasks are created. Each one calls
/tasks/blockage-check at its time; if the same blockage is still going, the check sends "blocked"
to the devices whose minimum blockage time has now passed and who haven't had it yet. Checks are
never cancelled: once the crossing clears, the rest arrive and do nothing.
"""

import asyncio
import logging
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Literal

from pydantic import AwareDatetime

from app.contract import (
    BLOCKAGE_CHECKS_MIN,
    AlertMode,
    ContractModel,
    CrossingDoc,
    CrossingId,
    ReportedState,
)
from app.domain.crossing_state import AlertKind
from app.repositories.base import AlertLog, AlertRecordStore, CrossingRepository
from app.services.alert_policy import AlertPolicy, Recipients
from app.services.alert_rules import AlertContext
from app.services.crossing_tracker import CrossingReading, CrossingTracker
from app.services.notifications import DeliveryReport, NotificationService, alert_push
from app.services.task_queue import TaskQueue

logger = logging.getLogger(__name__)

CHECK_PATH = "/tasks/blockage-check"
BLOCKING = (ReportedState.BLOCKED, ReportedState.STOPPED)


class BlockageCheckIn(ContractModel):
    """The body of one check task. Server to itself, so not in contract/."""

    crossing_id: CrossingId
    minimum: Literal[1, 3, 5]
    # When the blockage started, so a check left over from an earlier train can tell it's stale.
    since: AwareDatetime


def task_name(crossing_id: str, since: datetime, minimum: int) -> str:
    """The same for every try at scheduling one blockage's check, so Cloud Tasks makes it once."""
    return f"blockage-{crossing_id}-{round(since.timestamp() * 1000)}-{minimum}m"


@dataclass(frozen=True)
class CheckOutcome:
    still_open: bool  # False: the blockage is over or was replaced; the check did nothing
    recipients: Recipients | None = None
    report: DeliveryReport | None = None  # None when nothing was sent


class BlockageChecks:
    def __init__(
        self,
        queue: TaskQueue,
        tracker: CrossingTracker,
        policy: AlertPolicy,
        alert_log: AlertLog,
        notifications: NotificationService,
        lock: asyncio.Lock,
    ) -> None:
        self._queue = queue
        self._tracker = tracker
        self._policy = policy
        self._alert_log = alert_log
        self._notifications = notifications
        # Shared by every request (the lifespan makes it), so two checks that overlap, like a
        # Cloud Tasks retry and the next check, can't both pick the same phone. Stopped and cleared
        # events take it too (IngestController), so they see who a check is telling right now.
        self._lock = lock

    @property
    def lock(self) -> asyncio.Lock:
        return self._lock

    async def schedule(self, crossing_id: str, since: datetime, received_at: datetime) -> None:
        """SD4 messages 2 to 4. Timed from the blockage's start, but never from the future: a node
        clock running ahead mustn't hold the alert back."""
        start = min(since, received_at)
        body = BlockageCheckIn(crossing_id=crossing_id, minimum=1, since=since)
        for minimum in BLOCKAGE_CHECKS_MIN:
            check = body.model_copy(update={"minimum": minimum})
            await self._queue.schedule(
                task_name(crossing_id, since, minimum),
                CHECK_PATH,
                check.model_dump(mode="json", by_alias=True),
                start + timedelta(minutes=minimum),
            )

    async def run_check(self, check: BlockageCheckIn, alert_mode: AlertMode) -> CheckOutcome:
        """SD4 messages 6 to 13: send "blocked" to whoever is due, and remember who got it."""
        async with self._lock:
            reading = self._tracker.reading(check.crossing_id)
            if not _same_blockage(reading, check.since):
                # Cleared, gone offline, or a newer train: nothing to say (SD4 notes).
                logger.info(
                    "blockage check %dm: not blocking any more",
                    check.minimum,
                    extra={"crossing_id": check.crossing_id},
                )
                return CheckOutcome(still_open=False)
            ctx = AlertContext(
                crossing_id=check.crossing_id,
                kind=AlertKind.BLOCKED,
                log_only=False,  # log-only blockages get no checks at all
                alert_mode=alert_mode,
                age=timedelta(0),
                now=datetime.now(UTC),
                told=self._alert_log.who_was_told(check.crossing_id),
                minimum=check.minimum,
            )
            recipients = self._policy.recipients(ctx)
            if not recipients.tokens:
                return CheckOutcome(still_open=True, recipients=recipients)
            push = alert_push(AlertKind.BLOCKED, check.crossing_id, check.since, recipients.channel)
            report = await self._notifications.send(push, recipients.tokens)
            # A heartbeat can end the blockage while the push is out (UC2 3b); then there's nothing
            # left to remember it in, and marking would bring the closed record back.
            current = self._alert_log.current(check.crossing_id)
            if current is not None and current.since == check.since:
                # Only phones FCM accepted were told; a failed one can still get it from a later check.
                self._alert_log.mark_told(check.crossing_id, report.delivered, AlertKind.BLOCKED)
            return CheckOutcome(still_open=True, recipients=recipients, report=report)


def _same_blockage(reading: CrossingReading | None, since: datetime) -> bool:
    # sensorOffline isn't blocking: while the node is dark nobody knows (SD4 notes).
    return reading is not None and reading.state in BLOCKING and reading.since == since


async def reload_open_blockages(
    records: AlertRecordStore, crossings: CrossingRepository, alert_log: AlertLog, tracker: CrossingTracker
) -> int:
    """At startup: put open blockages back in the AlertLog, and their crossings back in the
    CrossingTracker, so the checks still due find the blockage they belong to. Returns how many."""
    restored = 0
    for blockage in await records.open_blockages():
        doc = await crossings.load_state(blockage.crossing_id)
        if doc is None or doc.state not in (*BLOCKING, ReportedState.SENSOR_OFFLINE):
            # The crossing cleared, but deleting this record failed. Treat it as over.
            logger.warning(
                "not reloading a blockage the crossing shows as over",
                extra={"crossing_id": blockage.crossing_id},
            )
            continue
        since = blockage.since or doc.since
        alert_log.restore(replace(blockage, since=since))
        tracker.restore(blockage.crossing_id, replace(_saved_reading(doc), since=since))
        restored += 1
    return restored


async def reload_crossings(
    crossing_ids: Iterable[str], crossings: CrossingRepository, tracker: CrossingTracker
) -> None:
    """At startup, after the open blockages: put every other crossing back too, so "Clear since"
    doesn't restart with the server."""
    for crossing_id in crossing_ids:
        doc = await crossings.load_state(crossing_id)
        if doc is not None:
            tracker.restore(crossing_id, _saved_reading(doc))


def _saved_reading(doc: CrossingDoc) -> CrossingReading:
    return CrossingReading(
        state=doc.state,
        since=doc.since,
        stopped_at=doc.stopped_at,
        detected_at=doc.detected_at,
        clear_since=doc.clear_since,
        had_stop=doc.stopped_at is not None,
    )
