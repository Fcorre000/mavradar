"""The blocked alert and the checks that send it (SD4, UC1 5b to 5d): scheduling at 1, 3 and 5
minutes, each device told once at its own minimum, stopped and cleared only after blocked, checks
after a clear doing nothing, the reload after a restart, and the scheduler-only /tasks routes.

FakeTaskQueue records the tasks; the tests post them to the route themselves, as Cloud Tasks would.
"""

import asyncio
import threading
from collections.abc import Generator, Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import cast
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from google.api_core.exceptions import AlreadyExists
from google.cloud import tasks_v2

from app.api.deps import (
    get_notification_service,
    get_repositories,
    get_settings,
    get_task_queue,
    get_token_verifier,
)
from app.config import NodeConfig, Settings
from app.contract import AlertMode, CrossingDoc, ReportedState, SensorDoc
from app.domain.crossing_state import AlertKind
from app.main import app
from app.repositories.base import Repositories
from app.repositories.memory import (
    MemoryAlertLog,
    MemoryAlertRecords,
    MemoryCrossingRepository,
    MemoryTokenRegistry,
    memory_repositories,
)
from app.services import scheduler_auth
from app.services.auth import hash_key
from app.services.blockage_checks import CHECK_PATH, reload_open_blockages, task_name
from app.services.crossing_tracker import CrossingReading, CrossingTracker
from app.services.event_log import EventLog, EventStatus
from app.services.notifications import Channel, NotificationService, Push, SendResult
from app.services.scheduler_auth import GoogleTokenVerifier
from app.services.subscriptions import SubscriptionMap
from app.services.task_queue import CloudTasksQueue, FakeTaskQueue, ScheduledTask
from tests.helpers import FakeFcmClient, device
from tests.test_events import CROSSING, GOOD, TEST_KEY, at
from tests.test_heartbeats import heartbeat

SERVICE_URL = "https://mavradar.example.run.app"
SCHEDULER = "scheduler@mavradar-4a74a.iam.gserviceaccount.com"
TASK_AUTH = {"Authorization": "Bearer good-token"}
FOLLOWERS = {"one": 1, "three": 3, "five": 5, "default": None}  # token -> minBlockMin


class FakeVerifier:
    """Stands in for Google's token check: "good-token" is the scheduler, anything else is bad."""

    def __init__(self, claims: Mapping[str, object] | None = None) -> None:
        self.claims = claims or {"email": SCHEDULER, "email_verified": True}
        self.audiences: list[str] = []

    async def verify(self, token: str, audience: str) -> Mapping[str, object]:
        self.audiences.append(audience)
        if token != "good-token":
            raise ValueError("bad token")
        return self.claims


def settings(**change: object) -> Settings:
    node = NodeConfig(key_hash=hash_key(TEST_KEY), crossing_id=CROSSING)
    base: dict[str, object] = {
        "nodes": {"node-a": node},
        "alert_modes": {CROSSING: AlertMode.BLOCKED_AND_CLEARED},
        "service_url": SERVICE_URL,
        "scheduler_sa_email": SCHEDULER,
    }
    return Settings.model_validate({**base, **change})


class Server:
    """One run of the app. A second Server on the same stores is a restart."""

    def __init__(self, stores: Repositories, fcm: FakeFcmClient, queue: FakeTaskQueue) -> None:
        self.stores, self.fcm, self.queue = stores, fcm, queue
        self.verifier = FakeVerifier()
        self.client: TestClient

    def blocked(self, minute: int = 20) -> None:
        response = self.client.post(
            "/events", headers=GOOD, json=at(minute, {"fromState": "approaching", "toState": "blocked"})
        )
        assert response.status_code == 200

    def event(self, minute: int, from_state: str, to_state: str) -> None:
        response = self.client.post(
            "/events", headers=GOOD, json=at(minute, {"fromState": from_state, "toState": to_state})
        )
        assert response.status_code == 200

    def fire(self, minimum: int) -> int:
        """Posts the latest scheduled check for this minimum, as Cloud Tasks would at its time."""
        task = [t for t in self.queue.tasks if t.body["minimum"] == minimum][-1]
        return self.client.post(task.path, headers=TASK_AUTH, json=dict(task.body)).status_code

    def pushed(self) -> list[list[str]]:
        """The tokens of each push so far."""
        return [tokens for _, tokens in self.fcm.calls]

    def follow(self) -> None:
        subscriptions = cast(SubscriptionMap, app.state.subscriptions)
        for token, minimum in FOLLOWERS.items():
            prefs = {} if minimum is None else {"min_block_min": minimum}
            subscriptions.upsert(token, device(token, **prefs).doc)


@contextmanager
def running(
    stores: Repositories | None = None,
    fcm: FakeFcmClient | None = None,
    queue: FakeTaskQueue | None = None,
    config: Settings | None = None,
    follow: bool = True,
    firestore: bool = False,
) -> Generator[Server]:
    """firestore=True keeps the lifespan's own Firestore storage (the emulator) instead of memory."""
    server = Server(stores or memory_repositories(), fcm or FakeFcmClient(), queue or FakeTaskQueue())
    configured = config or settings()
    app.dependency_overrides[get_settings] = lambda: configured
    service = NotificationService(server.fcm, retry_delay_s=0)
    app.dependency_overrides[get_notification_service] = lambda: service
    if not firestore:
        app.dependency_overrides[get_repositories] = lambda: server.stores
    app.dependency_overrides[get_task_queue] = lambda: server.queue
    app.dependency_overrides[get_token_verifier] = lambda: server.verifier
    with TestClient(app, raise_server_exceptions=False) as c:
        server.client = c
        if firestore:
            server.stores = cast(Repositories, app.state.repositories)
        if follow:
            server.follow()  # straight into the map, skipping the follower sync (tested in S6)
        yield server
    app.dependency_overrides.clear()


@pytest.fixture
def server() -> Iterator[Server]:
    with running() as s:
        yield s


def records(s: Server) -> MemoryAlertRecords:
    return cast(MemoryAlertRecords, s.stores.alert_records)


# Scheduling


def test_a_blockage_schedules_checks_at_1_3_and_5_minutes(server: Server) -> None:
    server.blocked(minute=20)

    since = cast(CrossingTracker, app.state.crossing_tracker).reading(CROSSING)
    assert since is not None and since.since is not None
    start = since.since
    assert [(t.path, t.body["minimum"], t.at) for t in server.queue.tasks] == [
        (CHECK_PATH, 1, start + timedelta(minutes=1)),
        (CHECK_PATH, 3, start + timedelta(minutes=3)),
        (CHECK_PATH, 5, start + timedelta(minutes=5)),
    ]
    assert server.queue.tasks[0].name == task_name(CROSSING, start, 1)


def test_nothing_is_sent_by_the_blocked_event_itself(server: Server) -> None:
    server.blocked()

    assert server.fcm.calls == []


def test_a_node_clock_ahead_of_the_server_doesnt_delay_the_checks(server: Server) -> None:
    ahead = datetime.now(UTC).replace(microsecond=0) + timedelta(minutes=10)
    body = at(0, {"fromState": "approaching", "toState": "blocked"})
    body["occurredAt"] = f"{ahead:%Y-%m-%dT%H:%M:%S}.000Z"

    server.client.post("/events", headers=GOOD, json=body)

    assert server.queue.tasks[0].at <= datetime.now(UTC) + timedelta(minutes=1)


def test_failed_scheduling_gets_503_and_the_resend_schedules_each_check_once(server: Server) -> None:
    server.queue.fail_next = 3
    body = at(20, {"fromState": "approaching", "toState": "blocked"})

    assert server.client.post("/events", headers=GOOD, json=body).status_code == 503
    server.queue.fail_next = 0
    assert server.client.post("/events", headers=GOOD, json=body).status_code == 200
    assert server.client.post("/events", headers=GOOD, json=body).status_code == 200

    assert len(server.queue.tasks) == 3


def test_a_log_only_event_gets_no_checks(server: Server) -> None:
    body = at(20, {"fromState": "approaching", "toState": "blocked", "logOnly": True})

    server.client.post("/events", headers=GOOD, json=body)

    assert server.queue.tasks == []


def test_a_log_only_crossing_gets_no_checks() -> None:
    with running(config=settings(alert_modes={})) as s:
        s.blocked()

        assert s.queue.tasks == []


def test_stopping_and_moving_again_is_the_same_blockage(server: Server) -> None:
    server.blocked(20)
    server.event(21, "blocked", "stopped")
    server.event(22, "stopped", "blocked")

    assert len(server.queue.tasks) == 3


# Each device gets blocked once, at its own minimum


def test_each_device_gets_blocked_once_at_its_own_minimum(server: Server) -> None:
    server.blocked()

    assert server.fire(1) == 200
    assert server.pushed() == [["default", "one"]]  # no minBlockMin means the app's default, 1
    assert server.fire(3) == 200
    assert server.pushed()[1:] == [["three"]]
    assert server.fire(5) == 200
    assert server.pushed()[2:] == [["five"]]

    push, _ = server.fcm.calls[0]
    assert push.channel is Channel.TRAIN_ALERTS
    assert push.data == {"crossingId": CROSSING, "kind": "blocked"}


def test_a_check_that_runs_again_sends_nothing_new(server: Server) -> None:
    server.blocked()
    server.fire(1)

    assert server.fire(1) == 200  # Cloud Tasks retried it

    assert len(server.fcm.calls) == 1


def test_a_missed_check_is_made_up_by_the_next(server: Server) -> None:
    server.blocked()

    server.fire(3)  # the 1-minute task never ran

    assert server.pushed() == [["default", "one", "three"]]


def test_a_phone_fcm_didnt_reach_gets_it_from_the_next_check() -> None:
    fcm = FakeFcmClient(answers={"one": [SendResult.FAILED, SendResult.FAILED]})
    with running(fcm=fcm) as s:
        s.blocked()
        s.fire(1)
        s.fire(3)

        assert s.pushed() == [["default", "one"], ["one", "three"]]


def test_who_was_told_is_saved_for_a_restart(server: Server) -> None:
    server.blocked()
    server.fire(1)

    since, told = records(server).blockages[CROSSING]
    assert since is not None
    assert told == {"default": frozenset({AlertKind.BLOCKED}), "one": frozenset({AlertKind.BLOCKED})}


def test_the_open_blockage_is_saved_before_anyone_is_told(server: Server) -> None:
    server.blocked()

    since, told = records(server).blockages[CROSSING]
    assert since is not None and told == {}


def test_each_check_that_sends_is_logged_with_counts(server: Server) -> None:
    server.blocked()
    server.fire(1)
    server.fire(3)

    logged = [(r.kind, r.delivered) for r in records(server).alerts.values()]
    assert logged == [(AlertKind.BLOCKED, 2), (AlertKind.BLOCKED, 1)]


def test_a_dead_token_is_dropped_and_deleted() -> None:
    fcm = FakeFcmClient(answers={"one": [SendResult.DEAD]})
    with running(fcm=fcm) as s:
        s.blocked()
        s.fire(1)

        following = [d.token for d in cast(SubscriptionMap, app.state.subscriptions).followers(CROSSING)]
        assert "one" not in following
        assert "one" in cast(MemoryTokenRegistry, s.stores.tokens).removed


def test_a_save_that_keeps_failing_gets_503_and_the_retry_sends_nothing_twice(server: Server) -> None:
    server.blocked()
    records(server).fail_next = 3

    assert server.fire(1) == 503
    assert server.fire(1) == 200

    assert len(server.fcm.calls) == 1
    assert set(records(server).blockages[CROSSING][1]) == {"default", "one"}


# Stopped and cleared follow blocked; checks after a clear do nothing


def test_stopped_and_cleared_only_reach_phones_told_blocked(server: Server) -> None:
    server.blocked(20)
    server.fire(1)  # "one" and "default" are told; "three" and "five" aren't yet

    server.event(21, "blocked", "stopped")
    server.event(22, "stopped", "clear")

    stopped, cleared = server.fcm.calls[1:]
    assert (stopped[0].data["kind"], stopped[1]) == ("stopped", ["default", "one"])
    assert (cleared[0].data["kind"], cleared[1]) == ("cleared", ["default", "one"])


def test_stopped_goes_once_per_blockage(server: Server) -> None:
    server.blocked(20)
    server.fire(1)
    server.event(21, "blocked", "stopped")
    server.event(22, "stopped", "blocked")
    server.event(23, "blocked", "stopped")

    kinds = [push.data["kind"] for push, _ in server.fcm.calls]
    assert kinds == ["blocked", "stopped"]


def test_a_blockage_nobody_was_told_about_ends_silently(server: Server) -> None:
    server.blocked(20)

    server.event(21, "blocked", "clear")

    assert server.fcm.calls == []
    assert CROSSING not in records(server).blockages


def test_checks_after_a_clear_do_nothing(server: Server) -> None:
    server.blocked(20)
    server.fire(1)
    server.event(22, "blocked", "clear")
    pushes = len(server.fcm.calls)

    assert server.fire(3) == 200
    assert server.fire(5) == 200

    assert len(server.fcm.calls) == pushes
    assert CROSSING not in records(server).blockages  # nothing brought it back


def test_a_check_left_over_from_an_earlier_train_does_nothing(server: Server) -> None:
    server.blocked(20)
    old: ScheduledTask = [t for t in server.queue.tasks if t.body["minimum"] == 5][0]
    server.event(21, "blocked", "clear")
    server.blocked(23)  # a new train, two minutes later

    server.client.post(old.path, headers=TASK_AUTH, json=dict(old.body))  # the first train's 5-minute check

    assert server.fcm.calls == []  # the new train is only one minute old for "five"


def test_no_check_sends_while_the_node_is_offline(server: Server) -> None:
    server.blocked(20)
    server.event(21, "blocked", "sensorOffline")

    server.fire(1)

    assert server.fcm.calls == []


def test_the_blockage_carries_on_when_the_node_comes_back(server: Server) -> None:
    server.blocked(20)
    server.event(21, "blocked", "sensorOffline")
    server.fire(1)  # offline: nothing
    server.event(22, "sensorOffline", "blocked")

    server.fire(3)

    assert server.pushed() == [["default", "one", "three"]]


# Requests that arrive while a check's push is out


class HeldFcm(FakeFcmClient):
    """Holds each "blocked" push until the test releases it, so other requests run meanwhile."""

    def __init__(self) -> None:
        super().__init__()
        self.sending = threading.Event()
        self.release = threading.Event()

    def multicast(self, push: Push, tokens: Sequence[str]) -> list[SendResult]:
        if push.data["kind"] == AlertKind.BLOCKED:
            self.sending.set()
            assert self.release.wait(5)
        return super().multicast(push, tokens)


@pytest.mark.parametrize(
    ("to_state", "kind", "still_open"), [("clear", "cleared", False), ("stopped", "stopped", True)]
)
def test_an_event_during_a_checks_push_waits_for_it(
    to_state: str, kind: str, still_open: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Otherwise the phones being told "blocked" right then never hear stopped or cleared, and the
    check brings back the record a clear just deleted."""
    fcm = HeldFcm()
    codes: list[int] = []
    with running(fcm=fcm) as server:
        server.blocked(20)
        arrived = threading.Event()
        log = cast(EventLog, app.state.event_log)
        check_and_mark = log.check_and_mark

        def spy(event_id: UUID) -> EventStatus:
            arrived.set()
            return check_and_mark(event_id)

        def post_event() -> None:
            body = at(22, {"fromState": "blocked", "toState": to_state})
            codes.append(server.client.post("/events", headers=GOOD, json=body).status_code)

        monkeypatch.setattr(log, "check_and_mark", spy)
        check = threading.Thread(target=lambda: codes.append(server.fire(1)))
        check.start()
        assert fcm.sending.wait(5)
        event = threading.Thread(target=post_event)
        event.start()
        # From the event log to the lock the event never awaits, so the held push can't finish
        # before the event is in line behind it.
        assert arrived.wait(5)
        fcm.release.set()
        check.join(5)
        event.join(5)

    assert codes == [200, 200]
    assert [(push.data["kind"], tokens) for push, tokens in fcm.calls] == [
        ("blocked", ["default", "one"]),
        (kind, ["default", "one"]),
    ]
    assert (CROSSING in records(server).blockages) is still_open


def test_a_heartbeat_that_ends_the_blockage_during_a_checks_push_leaves_no_record() -> None:
    fcm = HeldFcm()
    with running(fcm=fcm) as server:
        server.blocked(20)
        check = threading.Thread(target=server.fire, args=(1,))
        check.start()
        assert fcm.sending.wait(5)
        # The clear event was lost; the heartbeat says clear and closes the blockage (UC2 3b).
        assert server.client.post("/heartbeats", headers=GOOD, json=heartbeat()).status_code == 200
        fcm.release.set()
        check.join(5)

    assert server.stores.alert_log.current(CROSSING) is None
    assert CROSSING not in records(server).blockages


# A heartbeat that arrives before an event still waiting on the node (events back off up to a minute)


def test_a_blocked_event_that_a_heartbeat_overtook_still_alerts(server: Server) -> None:
    server.event(10, "blocked", "clear")
    beat = heartbeat(state="blocked", bufferedEvents=1)
    assert server.client.post("/heartbeats", headers=GOOD, json=beat).status_code == 200
    tracker = cast(CrossingTracker, app.state.crossing_tracker)
    assert tracker.state(CROSSING) is ReportedState.BLOCKED  # the app shows it at once

    server.blocked(20)

    reading = tracker.reading(CROSSING)
    assert reading is not None and reading.since == datetime.fromisoformat(str(at(20, {})["occurredAt"]))
    assert server.fire(1) == 200
    assert server.pushed() == [["default", "one"]]


def test_a_clear_event_that_a_heartbeat_overtook_still_alerts_and_is_recorded(server: Server) -> None:
    server.blocked(20)
    server.fire(1)

    beat = heartbeat(state="clear", bufferedEvents=1)
    assert server.client.post("/heartbeats", headers=GOOD, json=beat).status_code == 200
    body = at(26, {"fromState": "blocked", "toState": "clear"})
    body["occurredAt"] = f"{datetime.now(UTC) - timedelta(seconds=40):%Y-%m-%dT%H:%M:%S}.000Z"
    assert server.client.post("/events", headers=GOOD, json=body).status_code == 200

    assert [push.data["kind"] for push, _ in server.fcm.calls] == ["blocked", "cleared"]
    crossings = cast(MemoryCrossingRepository, server.stores.crossings)
    assert len(crossings.blockages[CROSSING]) == 1


# A restart


def test_open_blockages_reload_after_a_restart() -> None:
    stores = memory_repositories()
    fcm, queue = FakeFcmClient(), FakeTaskQueue()
    with running(stores, fcm, queue) as first:
        first.blocked(20)
        first.fire(1)

    # Memory is gone; Firestore (the stores) and the queued tasks are not.
    restarted = Repositories(
        alert_log=MemoryAlertLog(),
        crossings=stores.crossings,
        events=stores.events,
        alert_records=stores.alert_records,
        tokens=stores.tokens,
        nodes=stores.nodes,
    )
    with running(restarted, fcm, queue) as second:
        assert second.fire(3) == 200
        assert second.pushed() == [["default", "one"], ["three"]]  # "one" isn't told twice

        second.event(25, "blocked", "clear")

        assert second.pushed()[2] == ["default", "one", "three"]


def test_a_restart_with_nothing_open_reloads_nothing() -> None:
    with running() as s:
        assert cast(CrossingTracker, app.state.crossing_tracker).reading(CROSSING) is None
        assert s.stores.alert_log.current(CROSSING) is None


T = datetime(2026, 11, 3, 14, 0, tzinfo=UTC)


def crossing(state: ReportedState) -> CrossingDoc:
    return CrossingDoc(
        state=state,
        since=T if state in (ReportedState.BLOCKED, ReportedState.STOPPED) else None,
        stopped_at=T if state is ReportedState.STOPPED else None,
        detected_at=None,
        clear_since=T if state is ReportedState.CLEAR else None,
        last_reading_at=T,
        sensor=SensorDoc(name="Crossing node", battery_ok=True),
        node_ids=["node-a"],
        alert_mode=AlertMode.BLOCKED_AND_CLEARED,
        updated_at=T,
    )


@pytest.mark.parametrize(
    ("state", "reloaded"),
    [
        (ReportedState.BLOCKED, True),
        (ReportedState.STOPPED, True),
        (ReportedState.SENSOR_OFFLINE, True),  # an outage doesn't end a blockage
        (ReportedState.CLEAR, False),  # cleared, but deleting the record failed
        (None, False),  # no crossing document at all
    ],
)
def test_the_reload_trusts_the_crossing_document(state: ReportedState | None, reloaded: bool) -> None:
    records = MemoryAlertRecords()
    records.blockages[CROSSING] = (T, {"one": frozenset({AlertKind.BLOCKED})})
    crossings = MemoryCrossingRepository()
    if state is not None:
        crossings.docs[CROSSING] = crossing(state)
    log, tracker = MemoryAlertLog(), CrossingTracker()

    count = asyncio.run(reload_open_blockages(records, crossings, log, tracker))

    assert count == (1 if reloaded else 0)
    assert (log.current(CROSSING) is not None) is reloaded
    reading = tracker.reading(CROSSING)
    assert (reading is not None and reading.since == T) is reloaded


def test_a_restored_crossing_gives_way_to_the_next_heartbeat() -> None:
    # Nothing is known about the node's clock after a restart, so even an "old" time applies.
    tracker = CrossingTracker()
    tracker.restore(CROSSING, CrossingReading(ReportedState.BLOCKED, since=T))

    outcome = tracker.reconcile(CROSSING, ReportedState.CLEAR, datetime(2000, 1, 1, tzinfo=UTC))

    assert outcome is not None and outcome.ended_blockage


def test_a_restart_keeps_clear_since_and_still_saves_the_new_settings() -> None:
    stores = memory_repositories()
    docs = cast(MemoryCrossingRepository, stores.crossings).docs
    docs[CROSSING] = crossing(ReportedState.CLEAR).model_copy(update={"alert_mode": AlertMode.LOG_ONLY})

    with running(stores) as s:  # deployed with alerts on
        assert s.client.post("/heartbeats", headers=GOOD, json=heartbeat()).status_code == 200

    assert docs[CROSSING].state is ReportedState.CLEAR
    assert docs[CROSSING].clear_since == T
    assert docs[CROSSING].alert_mode is AlertMode.BLOCKED_AND_CLEARED


def test_a_restart_keeps_the_start_of_a_log_only_blockage() -> None:
    # It has no saved record of who was told, so only the crossing document knows about it.
    stores = memory_repositories()
    crossings = cast(MemoryCrossingRepository, stores.crossings)
    crossings.docs[CROSSING] = crossing(ReportedState.BLOCKED)

    with running(stores) as s:
        s.client.post("/heartbeats", headers=GOOD, json=heartbeat(state="blocked"))

    assert crossings.docs[CROSSING].since == T


def test_restore_never_overwrites_a_live_crossing() -> None:
    tracker = CrossingTracker()
    tracker.reconcile(CROSSING, ReportedState.CLEAR, T)

    tracker.restore(CROSSING, CrossingReading(ReportedState.BLOCKED, since=T))

    assert tracker.state(CROSSING) is ReportedState.CLEAR


# Only the scheduler may call /tasks


def check_body() -> dict[str, object]:
    return {"crossingId": CROSSING, "minimum": 1, "since": "2026-11-03T14:00:00.000Z"}


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "good-token"},
        {"Authorization": "Basic good-token"},
        {"Authorization": "Bearer bad"},
    ],
    ids=["none", "no scheme", "wrong scheme", "bad token"],
)
def test_a_call_without_a_good_token_gets_401(server: Server, headers: dict[str, str]) -> None:
    assert server.client.post(CHECK_PATH, headers=headers, json=check_body()).status_code == 401


def test_a_node_key_is_not_enough(server: Server) -> None:
    assert server.client.post(CHECK_PATH, headers=GOOD, json=check_body()).status_code == 401


def test_the_token_check_comes_before_the_body(server: Server) -> None:
    assert server.client.post(CHECK_PATH, json={"nonsense": True}).status_code == 401


@pytest.mark.parametrize(
    "claims",
    [
        {"email": "someone-else@example.com", "email_verified": True},
        {"email": SCHEDULER, "email_verified": False},
        {"email": SCHEDULER},
    ],
    ids=["other account", "unverified", "no verified claim"],
)
def test_a_good_token_from_anyone_else_gets_403(server: Server, claims: Mapping[str, object]) -> None:
    server.verifier.claims = claims

    assert server.client.post(CHECK_PATH, headers=TASK_AUTH, json=check_body()).status_code == 403


def test_the_token_must_be_addressed_to_this_service(server: Server) -> None:
    server.client.post(CHECK_PATH, headers=TASK_AUTH, json=check_body())

    assert server.verifier.audiences == [SERVICE_URL]


@pytest.mark.parametrize("missing", ["service_url", "scheduler_sa_email"])
def test_with_tasks_unconfigured_every_call_is_refused(missing: str) -> None:
    with running(config=settings(**{missing: None})) as s:
        assert s.client.post(CHECK_PATH, headers=TASK_AUTH, json=check_body()).status_code == 401


def test_the_scheduler_gets_in(server: Server) -> None:
    response = server.client.post(CHECK_PATH, headers=TASK_AUTH, json=check_body())

    assert response.status_code == 200
    assert response.json() == {"crossingId": CROSSING}


def test_a_bad_check_body_gets_422(server: Server) -> None:
    body = {**check_body(), "minimum": 2}

    assert server.client.post(CHECK_PATH, headers=TASK_AUTH, json=body).status_code == 422


def test_googles_verifier_checks_the_audience(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[object] = []

    def verify(token: str, request: object, audience: str) -> dict[str, object]:
        seen.append((token, audience))
        return {"email": SCHEDULER, "email_verified": True}

    monkeypatch.setattr(scheduler_auth.id_token, "verify_oauth2_token", verify)

    claims = asyncio.run(GoogleTokenVerifier().verify("tok", SERVICE_URL))

    assert seen == [("tok", SERVICE_URL)]
    assert scheduler_auth.is_scheduler(claims, SCHEDULER)


# CloudTasksQueue


class FakeTasksClient:
    def __init__(self, error: Exception | None = None) -> None:
        self.created: list[tuple[str, tasks_v2.Task]] = []
        self._error = error

    async def create_task(self, *, parent: str, task: tasks_v2.Task, timeout: float) -> tasks_v2.Task:
        self.created.append((parent, task))
        if self._error:
            raise self._error
        return task


QUEUE = "projects/mavradar-4a74a/locations/us-central1/queues/blockage-checks"


def cloud_queue(client: FakeTasksClient) -> CloudTasksQueue:
    return CloudTasksQueue(cast(tasks_v2.CloudTasksAsyncClient, client), QUEUE, SERVICE_URL + "/", SCHEDULER)


def test_a_cloud_task_calls_back_signed_by_the_scheduler() -> None:
    client = FakeTasksClient()
    when = T + timedelta(minutes=3)

    asyncio.run(cloud_queue(client).schedule("blockage-x-3m", CHECK_PATH, {"minimum": 3}, when))

    parent, task = client.created[0]
    assert parent == QUEUE
    assert task.name == f"{QUEUE}/tasks/blockage-x-3m"
    assert task.http_request.url == SERVICE_URL + CHECK_PATH
    assert task.http_request.http_method == tasks_v2.HttpMethod.POST
    assert task.http_request.body == b'{"minimum": 3}'
    assert task.http_request.oidc_token.service_account_email == SCHEDULER
    assert task.http_request.oidc_token.audience == SERVICE_URL
    assert task.schedule_time == when  # pyright: ignore[reportUnknownMemberType]


def test_a_task_that_already_exists_is_fine() -> None:
    queue = cloud_queue(FakeTasksClient(AlreadyExists("made before")))

    asyncio.run(queue.schedule("blockage-x-1m", CHECK_PATH, {}, T))  # doesn't raise


def test_settings_name_the_queue() -> None:
    assert settings().tasks_queue_path == QUEUE
    assert settings().tasks_configured
    assert not Settings().tasks_configured
