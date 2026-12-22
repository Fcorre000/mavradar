"""CrossingTracker: each crossing's current state and its times, in memory (SD2 messages 13 and 14).

Built once by the lifespan. After a restart it knows nothing, so the next legal event sets the state.
The times are what the crossing document needs (S3); they use the event's occurredAt, when the
change happened.
"""

import logging
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import assert_never

from app.contract import CrossingEventIn, ReportedState
from app.domain.crossing_state import AlertKind, alert_for

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class FinishedBlockage:
    """A blockage that just ended, for the History screen (S3)."""

    start: datetime
    end: datetime
    stopped: bool  # the train stopped at some point during it


@dataclass(frozen=True)
class ApplyOutcome:
    applied: bool  # False: older than the current state, so it goes to history only
    alert: AlertKind | None
    age: timedelta  # server receive time minus occurredAt; the lateness rule (group 3) judges it
    finished: FinishedBlockage | None = None  # set when this change ended a blockage


S = ReportedState


@dataclass(frozen=True)
class CrossingReading:
    state: ReportedState
    since: datetime | None = None  # start of the current blockage
    stopped_at: datetime | None = None  # when the train stopped
    detected_at: datetime | None = None  # when an approaching train was seen
    clear_since: datetime | None = None  # when the crossing last cleared
    # Ticked when the train stops, and kept when it moves again (unlike stopped_at), so the
    # finished blockage can say whether it ever stopped. Reset when the blockage ends.
    had_stop: bool = False


def next_reading(old: CrossingReading | None, event: CrossingEventIn) -> CrossingReading:
    """The crossing after this change."""
    return _next(old, event.from_state, event.to_state, event.occurred_at)


def _next(
    old: CrossingReading | None, from_state: ReportedState, to_state: ReportedState, at: datetime
) -> CrossingReading:
    """One blockage runs from its start until the train leaves, however often the train stops and
    starts, so `since` carries through blocked and stopped and stopped_at only describes the train
    as it is now. Also used by reconcile(), where the change may skip states the node never sent."""
    old = old or CrossingReading(S.SENSOR_OFFLINE)
    # An outage doesn't end a blockage, so coming back from offline continues it.
    ongoing = old.since if from_state in (S.BLOCKED, S.STOPPED, S.SENSOR_OFFLINE) else None
    match to_state:
        case S.CLEAR:
            return CrossingReading(S.CLEAR, clear_since=at)
        case S.APPROACHING:
            return CrossingReading(S.APPROACHING, detected_at=at, clear_since=old.clear_since)
        case S.BLOCKED:
            # Moving again, or still moving: no longer stopped. A new blockage starts unticked.
            had_stop = old.had_stop if ongoing else False
            return replace(old, state=S.BLOCKED, since=ongoing or at, stopped_at=None, had_stop=had_stop)
        case S.STOPPED:
            stopped_at = old.stopped_at if from_state is S.SENSOR_OFFLINE else None
            return replace(
                old, state=S.STOPPED, since=ongoing or at, stopped_at=stopped_at or at, had_stop=True
            )
        case S.SENSOR_OFFLINE:
            return replace(old, state=S.SENSOR_OFFLINE)  # keep every time; the node's return decides
        case _:
            assert_never(to_state)


@dataclass(frozen=True)
class ReconcileOutcome:
    """A heartbeat changed the crossing (SD5). Never calls for a train alert."""

    before: ReportedState  # sensorOffline when the server knew nothing yet
    after: ReportedState
    ended_blockage: bool  # the train left, and no clear event told us

    @property
    def restored(self) -> bool:
        """Back from offline (UC2 3a), rather than a lost event (3b)."""
        return self.before is S.SENSOR_OFFLINE


@dataclass(frozen=True)
class _Current:
    reading: CrossingReading
    occurred_at: datetime  # of the last event applied


# Older than any event, so the first one after a restart always applies.
_RESTORED_AT = datetime.min.replace(tzinfo=UTC)


class CrossingTracker:
    def __init__(self) -> None:
        self._crossings: dict[str, _Current] = {}

    def state(self, crossing_id: str) -> ReportedState:
        current = self._crossings.get(crossing_id)
        return current.reading.state if current else ReportedState.SENSOR_OFFLINE

    def reading(self, crossing_id: str) -> CrossingReading | None:
        """None until an event for this crossing arrives."""
        current = self._crossings.get(crossing_id)
        return current.reading if current else None

    def restore(self, crossing_id: str, reading: CrossingReading) -> None:
        """Puts back a crossing saved before a restart (S5). Nothing is known about the node's clock
        then, so any later event or heartbeat may replace it."""
        if crossing_id not in self._crossings:
            self._crossings[crossing_id] = _Current(reading, _RESTORED_AT)

    def mark_offline(self, crossing_id: str) -> bool:
        """The node went silent (SD6 messages 4 and 5): sensorOffline, every time kept, so an open
        blockage stays open and the node's return decides what happens. True if it changed."""
        current = self._crossings.get(crossing_id)
        if current is None:
            self._crossings[crossing_id] = _Current(CrossingReading(S.SENSOR_OFFLINE), _RESTORED_AT)
            return True
        if current.reading.state is S.SENSOR_OFFLINE:
            return False
        # The node's clock is untouched: no event or heartbeat said this, the server did.
        self._crossings[crossing_id] = replace(
            current, reading=replace(current.reading, state=S.SENSOR_OFFLINE)
        )
        return True

    def apply(self, event: CrossingEventIn, received_at: datetime) -> ApplyOutcome:
        """Apply a legal change. The node is trusted: its to_state becomes the state, even when its
        from_state shows the server missed an event."""
        age = received_at - event.occurred_at
        current = self._crossings.get(event.crossing_id)

        # Both times come from the same node's clock, so their order holds even if it drifts.
        if current is not None and event.occurred_at < current.occurred_at:
            return ApplyOutcome(applied=False, alert=None, age=age)

        if current is not None and event.from_state != current.reading.state:
            logger.warning(
                "missed an event: server had %s, node reports %s to %s",
                current.reading.state,
                event.from_state,
                event.to_state,
                extra={
                    "event_id": str(event.event_id),
                    "node_id": event.node_id,
                    "crossing_id": event.crossing_id,
                },
            )

        old = current.reading if current else None
        reading = next_reading(old, event)
        self._crossings[event.crossing_id] = _Current(reading, event.occurred_at)
        return ApplyOutcome(
            applied=True,
            alert=alert_for(event.from_state, event.to_state),
            age=age,
            finished=_finished(old, event),
        )

    def reconcile(
        self, crossing_id: str, state: ReportedState, at: datetime, *, events_waiting: bool = False
    ) -> ReconcileOutcome | None:
        """Adopt the state a heartbeat reports (UC2 3a and 3b), or None when nothing changes. `at` is
        the heartbeat's sentAt: the node's clock, like an event's occurredAt, so an event the node
        saw after this heartbeat was built is never overwritten by it.

        `events_waiting`: the node still holds events a heartbeat overtook. Its state is adopted all
        the same, except the end of a blockage: that waits for the clear event, which has the real
        time for History and sends the cleared alert."""
        current = self._crossings.get(crossing_id)
        if current is not None:
            if at < current.occurred_at or state is current.reading.state:
                return None
        before = current.reading.state if current else S.SENSOR_OFFLINE
        old = current.reading if current else None
        # A blockage stays open through an outage, so check for one rather than the state before.
        ended = old is not None and old.since is not None and state in (S.CLEAR, S.APPROACHING)
        if ended and events_waiting:
            return None
        # Not dated `at`: only an event moves the event clock, so one still on its way applies.
        last_event_at = current.occurred_at if current else _RESTORED_AT
        self._crossings[crossing_id] = _Current(_next(old, before, state, at), last_event_at)
        return ReconcileOutcome(before=before, after=state, ended_blockage=ended)


def _finished(old: CrossingReading | None, event: CrossingEventIn) -> FinishedBlockage | None:
    """The blockage this change ended, read from the crossing as it was just before the clear."""
    if event.to_state is not S.CLEAR or event.from_state not in (S.BLOCKED, S.STOPPED):
        return None  # approaching to clear: no blockage happened
    if old is None or old.since is None or old.since > event.occurred_at:
        # After a restart whose reload failed, the server doesn't know when it began, or knows only
        # the heartbeat that said blocked, which can be later than the moment the train left.
        logger.warning(
            "blockage ended with no known start; not recorded",
            extra={"event_id": str(event.event_id), "crossing_id": event.crossing_id},
        )
        return None
    return FinishedBlockage(
        start=old.since, end=event.occurred_at, stopped=old.had_stop or event.from_state is S.STOPPED
    )
