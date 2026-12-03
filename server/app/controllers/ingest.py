"""IngestController: runs the hot path for one event, in the order SD2 sets, then saves it (SD3).
Also takes heartbeats (SD5), which record and save but never push, the blockage checks that send
the blocked alert (SD4), and the offline check's per-crossing work (SD6)."""

import asyncio
import logging
from collections.abc import Awaitable, Callable, Sequence
from contextlib import nullcontext
from datetime import UTC, datetime
from typing import assert_never
from uuid import NAMESPACE_URL, UUID, uuid5

from fastapi import HTTPException, status

from app.config import NodeConfig, Settings
from app.contract import AlertMode, BlockageEventDoc, CrossingDoc, CrossingEventIn, HeartbeatIn, ReportedState
from app.domain.crossing_state import AlertKind, is_legal
from app.domain.stats import Blockage, blockage_summary, window_start
from app.repositories.base import AlertRecord, EventRecord, MissingDocument, Repositories
from app.services.alert_policy import AlertPolicy, Recipients
from app.services.alert_rules import AlertContext
from app.services.auth import Node
from app.services.blockage_checks import BlockageCheckIn, BlockageChecks, CheckOutcome, task_name
from app.services.crossing_tracker import ApplyOutcome, CrossingTracker, FinishedBlockage
from app.services.event_log import EventLog, EventStatus, PendingRecords
from app.services.node_monitor import NodeCheck, NodeMonitor, NoteDue, Unsaved
from app.services.notifications import DeliveryReport, NotificationService, alert_push, status_unknown_push
from app.services.subscriptions import SubscriptionMap

logger = logging.getLogger(__name__)

# Quick retries for a failing save before the node gets a 503 (SD3). Seconds.
SAVE_RETRY_DELAYS = (0.1, 0.3)
# Changes whose alert depends on who was told blocked (ToldAlreadyRule).
TOLD_ALERTS = (ReportedState.STOPPED, ReportedState.CLEAR)


class IngestController:
    def __init__(
        self,
        event_log: EventLog,
        tracker: CrossingTracker,
        policy: AlertPolicy,
        subscriptions: SubscriptionMap,
        repositories: Repositories,
        notifications: NotificationService,
        alert_mode: AlertMode,
        node_ids: Sequence[str],
        *,
        monitor: NodeMonitor,
        checks: BlockageChecks,
        save_retry_delays: Sequence[float] = SAVE_RETRY_DELAYS,
    ) -> None:
        self._event_log = event_log
        self._tracker = tracker
        self._policy = policy
        self._subscriptions = subscriptions
        self._alert_log = repositories.alert_log
        self._crossings = repositories.crossings
        self._events = repositories.events
        self._alert_records = repositories.alert_records
        self._tokens = repositories.tokens
        self._nodes = repositories.nodes
        self._monitor = monitor
        self._checks = checks
        self._notifications = notifications
        # Both are for the authenticated node's crossing.
        self._alert_mode = alert_mode
        self._node_ids = list(node_ids)
        self._save_retry_delays = save_retry_delays

    async def post_event(self, event: CrossingEventIn, node: Node) -> None:
        """Returns once the event is handled and saved (200). Raises 422 or 503, or lets a failure
        before the push through (500)."""
        if event.node_id != node.node_id or event.crossing_id != node.crossing_id:
            # A node may only report as itself, about the crossing it watches.
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "event is not from this node")
        if not is_legal(event.from_state, event.to_state):
            # The node trusts its own eyes, but its from and to must be a change the state machine
            # allows. Checked before the event log, so a rejected event leaves no entry.
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "not a legal state change")

        seen = self._event_log.check_and_mark(event.event_id)
        match seen:
            case EventStatus.DONE:
                return  # a retry after a lost ack: acknowledge again, nothing else
            case EventStatus.IN_PROGRESS:
                # Another copy is mid-request and may still fail, so the node must keep this one.
                raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "event is being handled, retry")
            case EventStatus.PUSHED:
                # Pushed earlier but not saved: skip the push and save again. Every save is
                # idempotent, so all of them are simply redone from what memory holds now.
                pending = self._event_log.pending(event.event_id)
                history = pending.history if pending else EventRecord(event, datetime.now(UTC), applied=True)
                records = PendingRecords(
                    history=history,
                    alert=pending.alert if pending else None,
                    crossing_changed=True,
                    blockage_changed=True,
                    finished=pending.finished if pending else None,
                    dead_tokens=pending.dead_tokens if pending else (),
                    checks_since=pending.checks_since if pending else None,
                )
            case EventStatus.NEW:
                # Stopped and cleared go to the phones told about this blockage, so they wait for a
                # blockage check that is telling more of them right now (at most one push).
                told_lock = self._checks.lock if event.to_state in TOLD_ALERTS else nullcontext()
                async with told_lock:
                    try:
                        now = datetime.now(UTC)
                        outcome = self._tracker.apply(event, received_at=now)
                        recipients = self._recipients(event, outcome, now)
                        report = await self._send(event, outcome, recipients)
                    except Exception:
                        # Failed before the push (sending itself never raises), so nothing went out
                        # and the node's retry (it gets a 500) must start fresh.
                        self._event_log.forget(event.event_id)
                        raise

                    # Everything below is a record of what happened, so it comes after the push.
                    told_changed = False
                    if outcome.alert is not None and report is not None:
                        # Only phones FCM accepted were told; dead and failed tokens weren't.
                        self._alert_log.mark_told(event.crossing_id, report.delivered, outcome.alert)
                        told_changed = bool(report.delivered)
                    dead = tuple(report.dead) if report else ()
                    if dead:
                        # Stop sending to them now. Deleting devices/{token} comes with the saves; a
                        # restart would reload them from Firestore until that has worked.
                        self._subscriptions.drop(dead)
                    checks_since = self._open_blockage(event, outcome)
                    cleared = outcome.applied and event.to_state is ReportedState.CLEAR
                    if cleared:
                        # The blockage is over. Only now, after the cleared recipients were picked
                        # from it, forget who was told. An outage (sensorOffline) never ends one.
                        self._alert_log.close_blockage(event.crossing_id)
                    records = PendingRecords(
                        history=EventRecord(event, now, applied=outcome.applied),
                        alert=self._alert_record(event, outcome, recipients, report, now),
                        crossing_changed=outcome.applied,  # an out-of-order event goes to history only
                        blockage_changed=told_changed or cleared or checks_since is not None,
                        finished=outcome.finished,
                        dead_tokens=dead,
                        checks_since=checks_since,
                    )
                    self._event_log.mark_pushed(event.event_id, records)
            case _:
                assert_never(seen)

        await self._save(event.crossing_id, records)
        self._event_log.mark_done(event.event_id)

    def _open_blockage(self, event: CrossingEventIn, outcome: ApplyOutcome) -> datetime | None:
        """A new blockage: open its record (SD4 message 1) and return its start, so its checks get
        scheduled with the saves. A log-only one gets no checks, since they could never alert."""
        if not outcome.applied or outcome.alert is not AlertKind.BLOCKED:
            return None
        reading = self._tracker.reading(event.crossing_id)
        if reading is None or reading.since is None:
            return None
        self._alert_log.open_blockage(event.crossing_id, reading.since)
        if event.log_only or self._alert_mode is AlertMode.LOG_ONLY:
            return None
        return reading.since

    @staticmethod
    def _alert_record(
        event: CrossingEventIn,
        outcome: ApplyOutcome,
        recipients: Recipients | None,
        report: DeliveryReport | None,
        now: datetime,
    ) -> AlertRecord | None:
        if outcome.alert is None or recipients is None or report is None:
            return None  # nothing was sent
        return AlertRecord(
            crossing_id=event.crossing_id,
            kind=outcome.alert,
            channel=recipients.channel.value,
            delivered=len(report.delivered),
            dead=len(report.dead),
            failed=len(report.failed),
            sent_at=now,
        )

    def _recipients(self, event: CrossingEventIn, outcome: ApplyOutcome, now: datetime) -> Recipients | None:
        """Who gets the alert, or None when the change calls for none or the event was out of order."""
        if outcome.alert is None:
            return None
        ctx = AlertContext(
            crossing_id=event.crossing_id,
            kind=outcome.alert,
            log_only=event.log_only,
            alert_mode=self._alert_mode,
            age=outcome.age,
            now=now,
            told=self._alert_log.who_was_told(event.crossing_id),
        )
        return self._policy.recipients(ctx)

    async def _send(
        self, event: CrossingEventIn, outcome: ApplyOutcome, recipients: Recipients | None
    ) -> DeliveryReport | None:
        """Sends the push, or None when there is nothing to send. Dead tokens stay in the report
        for S3 to delete."""
        if outcome.alert is None or recipients is None or not recipients.tokens:
            return None
        push = alert_push(outcome.alert, event.crossing_id, event.occurred_at, recipients.channel)
        return await self._notifications.send(push, recipients.tokens)

    async def _save(self, crossing_id: str, records: PendingRecords) -> None:
        """Saves everything the event changed (SD3), with a few quick retries. If a save still
        fails the node gets a 503 and the event stays "pushed, not written", so the resend saves
        again without pushing. Each write is idempotent, so a retry just redoes them all."""
        writes: list[Callable[[], Awaitable[None]]] = []
        since = records.checks_since
        if since is not None:
            # First, since the blocked alert depends on it. Task names make a redo harmless.
            received_at = records.history.received_at
            writes.append(lambda: self._checks.schedule(crossing_id, since, received_at))
        doc = self._crossing_doc(crossing_id)
        if records.crossing_changed and doc is not None:
            writes.append(lambda: self._crossings.save_state(crossing_id, doc))
        writes.append(lambda: self._events.append(records.history))
        alert = records.alert
        if alert is not None:
            writes.append(lambda: self._alert_records.record_alert(records.history.event.event_id, alert))
        if records.blockage_changed:
            writes.append(lambda: self._sync_blockage(crossing_id))
        finished = records.finished
        if finished is not None:
            # Keyed by the clearing event's eventId, so a resend rewrites the same History entry.
            blockage_id = records.history.event.event_id
            writes.append(lambda: self._add_blockage(crossing_id, blockage_id, finished))
            writes.append(lambda: self._refresh_summaries(crossing_id))
        dead = records.dead_tokens
        if dead:
            writes.append(lambda: self._remove_tokens(dead))
        await self._run(crossing_id, writes)

    async def _run(self, crossing_id: str, writes: Sequence[Callable[[], Awaitable[None]]]) -> None:
        """Runs the writes in order, with a few quick retries, then gives the node a 503."""
        for delay in (*self._save_retry_delays, None):
            try:
                for write in writes:
                    await write()
                return
            except Exception:
                if delay is None:
                    logger.exception("saving %s's records failed; giving up on this request", crossing_id)
                    raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "not saved yet, retry") from None
                logger.warning("saving %s's records failed; retrying", crossing_id)
                await asyncio.sleep(delay)

    async def post_heartbeat(self, heartbeat: HeartbeatIn, node: Node, config: NodeConfig) -> None:
        """SD5. Returns once everything is saved (200), or raises 422 or 503. Sends nothing: no
        path through here reaches the NotificationService, so a heartbeat can never alert."""
        if heartbeat.node_id != node.node_id:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "heartbeat is not from this node")
        crossing_id = node.crossing_id
        received_at = datetime.now(UTC)  # the server's clock decides freshness, not the node's
        result = self._monitor.record(heartbeat, config, received_at)
        if result.reconciled is not None and result.reconciled.ended_blockage:
            # The train left without a clear event: no cleared alert (UC2 3b), and the next train
            # starts fresh. Not added to History, since nobody knows when it really cleared.
            self._alert_log.close_blockage(crossing_id)
            logger.warning(
                "blockage ended with no clear event; not added to History", extra={"crossing_id": crossing_id}
            )
        # The raw stream, for Cloud Logging (OQ7). Not written to Firestore.
        logger.info(
            "heartbeat",
            extra={
                "node_id": node.node_id,
                "crossing_id": crossing_id,
                "heartbeat": heartbeat.model_dump(mode="json", by_alias=True),
            },
        )

        owed = self._monitor.take_unsaved(crossing_id)
        snapshot = self._monitor.take_snapshot(node.node_id, received_at)
        writes: list[Callable[[], Awaitable[None]]] = []
        if Unsaved.CROSSING in owed:
            writes.append(lambda: self._save_crossing(crossing_id))
        else:
            writes.append(lambda: self._refresh_crossing(crossing_id, received_at))
        if Unsaved.BLOCKAGE in owed:
            writes.append(lambda: self._sync_blockage(crossing_id))
        if snapshot is not None:
            writes.append(lambda: self._nodes.save_health(node.node_id, snapshot))
        try:
            await self._run(crossing_id, writes)
        except HTTPException:
            # The node won't resend this heartbeat, so the next one carries these writes.
            self._monitor.return_unsaved(crossing_id, owed)
            if snapshot is not None:
                self._monitor.snapshot_failed(node.node_id)
            raise

    async def post_check_nodes(self, crossing_id: str, notes: Sequence[NoteDue]) -> None:
        """SD6 for one crossing: send its "status unknown" note if one is due, then save what the
        offline check changed. The note goes on service-status only, never train-alerts. Raises
        503 if a save fails; the writes stay owed, so the next check or heartbeat redoes them."""
        dead: tuple[str, ...] = ()
        for note in notes:
            recipients = self._policy.status_note_recipients(crossing_id, self._alert_mode)
            if not recipients.tokens:
                continue
            report = await self._notifications.send(
                status_unknown_push(crossing_id, note.last_seen), recipients.tokens
            )
            logger.info(
                "status unknown note: %d delivered",
                len(report.delivered),
                extra={"node_id": note.node_id, "crossing_id": crossing_id},
            )
            dead += tuple(report.dead)
        if dead:
            self._subscriptions.drop(dead)

        owed = self._monitor.take_unsaved(crossing_id)
        writes: list[Callable[[], Awaitable[None]]] = []
        if Unsaved.CROSSING in owed:
            writes.append(lambda: self._save_crossing(crossing_id))
        if Unsaved.NODES in owed:
            for node_id in self._monitor.offline_nodes(crossing_id):
                writes.append(lambda node_id=node_id: self._mark_node_offline(node_id))
        if Unsaved.BLOCKAGE in owed:
            writes.append(lambda: self._sync_blockage(crossing_id))
        if dead:
            writes.append(lambda: self._remove_tokens(dead))
        try:
            await self._run(crossing_id, writes)
        except HTTPException:
            self._monitor.return_unsaved(crossing_id, owed)
            raise

    async def _mark_node_offline(self, node_id: str) -> None:
        try:
            await self._nodes.mark_offline(node_id, self._monitor.last_seen(node_id))
        except MissingDocument:
            # Never heard from, so there is no document to flag. The crossing shows it anyway.
            logger.warning("no nodes/%s to mark offline", node_id)

    async def _save_crossing(self, crossing_id: str) -> None:
        doc = self._crossing_doc(crossing_id)
        if doc is not None:
            await self._crossings.save_state(crossing_id, doc)

    async def _refresh_crossing(self, crossing_id: str, at: datetime) -> None:
        try:
            await self._crossings.refresh_last_reading(crossing_id, at)
        except MissingDocument:
            # No document yet, or it was deleted: write the whole thing instead.
            await self._save_crossing(crossing_id)

    def _crossing_doc(self, crossing_id: str) -> CrossingDoc | None:
        reading = self._tracker.reading(crossing_id)
        if reading is None:
            return None
        now = datetime.now(UTC)
        last_reading = now  # the server's clock, not the node's (backend guide, section 6)
        if reading.state is ReportedState.SENSOR_OFFLINE:
            # So the app can say "No sensor data since" the right time.
            last_reading = self._monitor.crossing_last_seen(crossing_id) or now
        return CrossingDoc(
            state=reading.state,
            since=reading.since,
            stopped_at=reading.stopped_at,
            detected_at=reading.detected_at,
            clear_since=reading.clear_since,
            last_reading_at=last_reading,
            sensor=self._monitor.sensor(crossing_id),
            node_ids=self._node_ids,
            alert_mode=self._alert_mode,
            updated_at=now,
        )

    async def _sync_blockage(self, crossing_id: str) -> None:
        """Makes the Firestore copy of the open blockage match memory: saved while it's open,
        deleted once it has ended. Matching memory, rather than replaying a change, keeps a late
        resend from bringing back a blockage that has since cleared."""
        blockage = self._alert_log.current(crossing_id)
        if blockage is None:
            await self._alert_records.delete_blockage(crossing_id)
            return
        since = blockage.since
        if since is None:
            reading = self._tracker.reading(crossing_id)
            since = reading.since if reading else None
        await self._alert_records.save_blockage(crossing_id, since, blockage.told)

    async def post_blockage_check(self, check: BlockageCheckIn) -> None:
        """SD4 messages 5 to 15. Returns once the alert is out and saved (200), or raises 503 so
        Cloud Tasks retries. A retry sends nothing twice: who was told is already in memory."""
        outcome = await self._checks.run_check(check, self._alert_mode)
        if not outcome.still_open:
            return
        dead = tuple(outcome.report.dead) if outcome.report else ()
        if dead:
            self._subscriptions.drop(dead)
        writes: list[Callable[[], Awaitable[None]]] = [lambda: self._sync_blockage(check.crossing_id)]
        record = self._check_record(check, outcome)
        if record is not None:
            # One alert record per check, keyed like its task, so a retry rewrites the same one.
            record_id = uuid5(NAMESPACE_URL, task_name(check.crossing_id, check.since, check.minimum))
            writes.append(lambda: self._alert_records.record_alert(record_id, record))
        if dead:
            writes.append(lambda: self._remove_tokens(dead))
        await self._run(check.crossing_id, writes)

    @staticmethod
    def _check_record(check: BlockageCheckIn, outcome: CheckOutcome) -> AlertRecord | None:
        if outcome.recipients is None or outcome.report is None:
            return None
        return AlertRecord(
            crossing_id=check.crossing_id,
            kind=AlertKind.BLOCKED,
            channel=outcome.recipients.channel.value,
            delivered=len(outcome.report.delivered),
            dead=len(outcome.report.dead),
            failed=len(outcome.report.failed),
            sent_at=datetime.now(UTC),
        )

    async def _add_blockage(self, crossing_id: str, blockage_id: UUID, finished: FinishedBlockage) -> None:
        doc = BlockageEventDoc(
            start=finished.start,
            end=finished.end,
            duration_min=(finished.end - finished.start).total_seconds() / 60,
            stopped=finished.stopped,
        )
        await self._crossings.add_blockage(crossing_id, blockage_id, doc)

    async def _refresh_summaries(self, crossing_id: str) -> None:
        """Recomputes both History summaries from the saved blockages, not from memory, so a restart
        can't reset them. One read covers both windows. Recomputing is idempotent."""
        now = datetime.now(UTC)
        saved = await self._crossings.recent_blockages(crossing_id, window_start(now, 30))
        blockages = [Blockage(doc.start, doc.duration_min, doc.stopped) for doc in saved]
        await self._crossings.save_summary(crossing_id, "7d", blockage_summary(blockages, now, 7))
        await self._crossings.save_summary(crossing_id, "30d", blockage_summary(blockages, now, 30))

    async def _remove_tokens(self, tokens: tuple[str, ...]) -> None:
        await self._tokens.remove(tokens)
        # Never log a whole push token (backend guide, section 6).
        logger.warning(
            "deleted %d dead push tokens: %s", len(tokens), ", ".join(f"...{t[-6:]}" for t in tokens)
        )


async def check_nodes(
    now: datetime, settings: Settings, monitor: NodeMonitor, controllers: Callable[[str], IngestController]
) -> NodeCheck:
    """POST /tasks/check-nodes (SD6). The check itself is one step in memory; then each crossing
    sends its note and saves. Every crossing gets its turn even if one fails, then a failure is a 503."""
    result = monitor.check(now, settings.nodes)
    failed = False
    for crossing_id in sorted({node.crossing_id for node in settings.nodes.values()}):
        try:
            await controllers(crossing_id).post_check_nodes(crossing_id, result.notes_for(crossing_id))
        except HTTPException:
            failed = True
    if failed:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "not saved yet, retry")
    return result
