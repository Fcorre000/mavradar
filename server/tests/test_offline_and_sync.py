"""The two Cloud Scheduler jobs (S6): /tasks/check-nodes marks a silent node offline and sends one
"status unknown" note (SD6, UC3), and /tasks/sync-devices keeps the SubscriptionMap in step with
devices/{token} (SD8, UC4 step 8). Time is moved with the get_clock override, never waited for.
"""

import asyncio
import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast

import pytest

from app.api.deps import get_clock
from app.contract import (
    AlertMode,
    AlertTypesDoc,
    HeartbeatIn,
    NodeDoc,
    NodeHealthDoc,
    NodeOnline,
    NodeSide,
    QuietHoursDoc,
    ReportedState,
)
from app.main import app
from app.repositories.base import Repositories
from app.repositories.memory import (
    MemoryCrossingRepository,
    MemoryNodeRepository,
    MemoryTokenRegistry,
    memory_repositories,
)
from app.services.crossing_tracker import CrossingTracker
from app.services.device_sync import DeviceSync
from app.services.node_monitor import NodeMonitor
from app.services.notifications import Channel, status_unknown_push
from app.services.subscriptions import SubscriptionMap
from tests.helpers import device
from tests.test_blockage_checks import TASK_AUTH, Server, running, settings
from tests.test_events import CROSSING, GOOD

S = ReportedState
NODE = "node-a"
EXAMPLE = Path(__file__).parents[2] / "contract/examples/heartbeat/valid/detecting.json"


class Clock:
    def __init__(self) -> None:
        self.now = datetime.now(UTC)

    def at(self, **delta: float) -> datetime:
        return self.now + timedelta(**delta)


@pytest.fixture
def clock() -> Clock:
    return Clock()


def use(clock: Clock, at: datetime) -> None:
    app.dependency_overrides[get_clock] = lambda: lambda: at


def check(s: Server, clock: Clock, **delta: float) -> dict[str, object]:
    use(clock, clock.at(**delta))
    response = s.client.post("/tasks/check-nodes", headers=TASK_AUTH)
    assert response.status_code == 200, response.text
    return cast(dict[str, object], response.json())


def heartbeat(s: Server, **change: object) -> None:
    body = cast(dict[str, object], json.loads(EXAMPLE.read_text()))
    sent = datetime.now(UTC)
    body = {**body, "state": "clear", "sentAt": f"{sent:%Y-%m-%dT%H:%M:%S.%f}"[:-3] + "Z", **change}
    assert s.client.post("/heartbeats", headers=GOOD, json=body).status_code == 200


def crossings(s: Server) -> MemoryCrossingRepository:
    return cast(MemoryCrossingRepository, s.stores.crossings)


def notes(s: Server) -> list[tuple[str, list[str]]]:
    return [
        (push.channel.value, tokens) for push, tokens in s.fcm.calls if push.data["kind"] == "sensorOffline"
    ]


@pytest.fixture
def server() -> Iterator[Server]:
    with running() as s:
        yield s


# A node goes offline


def test_a_node_heard_from_recently_stays_online(server: Server, clock: Clock) -> None:
    heartbeat(server)

    assert check(server, clock, seconds=89)["wentOffline"] == []


def test_a_node_silent_past_90_seconds_sets_its_crossing_offline(server: Server, clock: Clock) -> None:
    heartbeat(server, state="blocked")
    seen = cast(NodeMonitor, app.state.node_monitor).last_seen(NODE)  # when the heartbeat arrived

    assert check(server, clock, seconds=95)["wentOffline"] == [NODE]

    doc = crossings(server).docs[CROSSING]
    assert doc.state is S.SENSOR_OFFLINE
    assert doc.last_reading_at == seen  # "No sensor data since" the last heartbeat, not now
    assert cast(MemoryNodeRepository, server.stores.nodes).docs[NODE].status is NodeOnline.OFFLINE
    assert server.fcm.calls == []  # no note until 10 minutes


def test_a_node_is_marked_offline_once(server: Server, clock: Clock) -> None:
    heartbeat(server)
    check(server, clock, seconds=95)

    assert check(server, clock, seconds=155)["wentOffline"] == []


def test_going_silent_mid_blockage_keeps_it_open(server: Server, clock: Clock) -> None:
    server.blocked(minute=29)
    server.fire(1)  # followers told "blocked"
    heartbeat(server, state="blocked")

    check(server, clock, minutes=3)

    assert server.stores.alert_log.current(CROSSING) is not None
    assert [push.data["kind"] for push, _ in server.fcm.calls] == ["blocked"]  # no "cleared"
    reading = cast(CrossingTracker, app.state.crossing_tracker).reading(CROSSING)
    assert reading is not None and reading.state is S.SENSOR_OFFLINE and reading.since is not None


def test_a_node_back_from_offline_restores_its_crossing(server: Server, clock: Clock) -> None:
    heartbeat(server)
    check(server, clock, seconds=95)

    heartbeat(server, state="clear")

    assert crossings(server).docs[CROSSING].state is S.CLEAR
    assert cast(MemoryNodeRepository, server.stores.nodes).docs[NODE].status is NodeOnline.ONLINE


def test_a_calibrating_node_that_keeps_talking_is_not_offline(server: Server, clock: Clock) -> None:
    heartbeat(server, status="calibrating")

    assert check(server, clock, seconds=30)["wentOffline"] == []


# The "status unknown" note


def test_exactly_one_note_goes_out_after_10_minutes(server: Server, clock: Clock) -> None:
    heartbeat(server)
    clock.now = datetime.now(UTC)  # count from the heartbeat itself

    sent_by_minute = [
        (minute, len(notes(server))) for minute in range(2, 16) if check(server, clock, minutes=minute)
    ]

    assert dict(sent_by_minute)[9] == 0
    assert dict(sent_by_minute)[10] == 1
    assert dict(sent_by_minute)[15] == 1


def test_the_note_goes_on_service_status_to_every_follower(server: Server, clock: Clock) -> None:
    subscriptions = cast(SubscriptionMap, app.state.subscriptions)
    # Alert types off, quiet hours all day and muted: the note still reaches them (the app's shouldDeliver).
    muted = AlertTypesDoc(approaching=False, blocked=False, stopped=False, cleared=False)
    quiet = QuietHoursDoc(start="00:00", end="23:59")
    subscriptions.upsert(
        "muted", device("muted", alert_types=muted, quiet_hours=quiet, muted_until=clock.at(days=1)).doc
    )
    heartbeat(server)

    check(server, clock, minutes=11)

    ((channel, tokens),) = notes(server)
    assert channel == Channel.SERVICE_STATUS.value
    assert tokens == ["default", "five", "muted", "one", "three"]
    push, _ = server.fcm.calls[0]
    assert push.title == "Cooper St status unknown"
    assert push.body.startswith("No sensor data since ") and push.body.endswith("Don't assume it's clear.")


def test_no_note_ever_goes_on_train_alerts(server: Server, clock: Clock) -> None:
    heartbeat(server)
    for minute in range(2, 30, 3):
        check(server, clock, minutes=minute)

    assert all(push.channel is Channel.SERVICE_STATUS for push, _ in server.fcm.calls)


def test_a_node_back_within_10_minutes_sends_no_note(server: Server, clock: Clock) -> None:
    heartbeat(server)
    check(server, clock, minutes=5)
    heartbeat(server)  # back, at the real time, well before the clock's 15 minutes

    check(server, clock, minutes=6)

    assert notes(server) == []


def test_a_new_outage_gets_its_own_note(server: Server, clock: Clock) -> None:
    heartbeat(server)
    check(server, clock, minutes=11)
    heartbeat(server)  # back online

    # Silent again: the clock jumps past the next 10 minutes from that heartbeat.
    check(server, clock, minutes=13)
    check(server, clock, minutes=22)

    assert len(notes(server)) == 2


def beat_every_minute(s: Server, clock: Clock, minutes: range, **change: object) -> None:
    """The node keeps talking: a heartbeat, then the scheduler's check, each minute."""
    monitor = cast(NodeMonitor, app.state.node_monitor)
    for minute in minutes:
        body = {**json.loads(EXAMPLE.read_text()), "sentAt": clock.at(minutes=minute).isoformat(), **change}
        monitor.record(HeartbeatIn.model_validate(body), settings().nodes[NODE], clock.at(minutes=minute))
        check(s, clock, minutes=minute)


def test_a_dead_radar_gets_one_note_while_the_node_keeps_talking(server: Server, clock: Clock) -> None:
    """UC1 5e: a node that says its radar is broken follows the same rule as a silent one."""
    beat_every_minute(server, clock, range(1))  # the radar works at minute 0
    beat_every_minute(server, clock, range(1, 10), status="faulted", state="sensorOffline")
    assert notes(server) == []

    beat_every_minute(server, clock, range(10, 30), status="faulted", state="sensorOffline")

    assert len(notes(server)) == 1
    push, _ = server.fcm.calls[0]
    assert push.body == status_unknown_push(CROSSING, clock.now).body  # since it last worked


def test_a_radar_back_within_10_minutes_sends_no_note(server: Server, clock: Clock) -> None:
    beat_every_minute(server, clock, range(1, 9), status="faulted", state="sensorOffline")
    beat_every_minute(server, clock, range(9, 11))
    beat_every_minute(server, clock, range(11, 19), status="faulted", state="sensorOffline")

    assert notes(server) == []


def test_a_calibrating_node_gets_no_note(server: Server, clock: Clock) -> None:
    beat_every_minute(server, clock, range(30), status="calibrating", state="sensorOffline")

    assert notes(server) == []


def test_a_log_only_crossing_gets_no_note(clock: Clock) -> None:
    with running(config=settings(alert_modes={})) as s:
        heartbeat(s)

        check(s, clock, minutes=11)

        assert s.fcm.calls == []
        assert crossings(s).docs[CROSSING].state is S.SENSOR_OFFLINE


def test_a_failed_save_gets_503_and_the_next_check_saves_it(server: Server, clock: Clock) -> None:
    heartbeat(server)
    saved = crossings(server)
    saved.fail_next = 3
    use(clock, clock.at(seconds=95))

    assert server.client.post("/tasks/check-nodes", headers=TASK_AUTH).status_code == 503
    assert saved.docs[CROSSING].state is S.CLEAR

    check(server, clock, seconds=155)

    assert saved.docs[CROSSING].state is S.SENSOR_OFFLINE


# After a restart


def test_nothing_is_declared_offline_in_the_first_90_seconds(clock: Clock) -> None:
    # Never heard from in this run, and nothing saved either.
    with running() as s:
        assert check(s, clock, seconds=85)["wentOffline"] == []
        assert check(s, clock, seconds=95)["wentOffline"] == [NODE]


def saved_node(status: NodeOnline, last_seen: datetime) -> NodeDoc:
    return NodeDoc(
        crossing_id=CROSSING,
        side=NodeSide.AT_CROSSING,
        last_seen_at=last_seen,
        status=status,
        health=NodeHealthDoc(battery_voltage=11.0, enclosure_temp_c=30, uptime_sec=100),
        flags=["batteryLow"],
        software_version="0.1.0",
        map_version="794980D-1",
    )


def with_node(doc: NodeDoc) -> Repositories:
    stores = memory_repositories()
    cast(MemoryNodeRepository, stores.nodes).docs[NODE] = doc
    return stores


def test_a_node_seen_just_before_a_restart_gets_the_full_threshold(clock: Clock) -> None:
    stores = with_node(saved_node(NodeOnline.ONLINE, clock.at(seconds=-80)))
    with running(stores) as s:
        assert check(s, clock, seconds=60)["wentOffline"] == []  # 140 s since it was seen, 60 since start
        assert check(s, clock, seconds=95)["wentOffline"] == [NODE]


def test_an_outage_noted_before_a_restart_isnt_noted_again(clock: Clock) -> None:
    stores = with_node(saved_node(NodeOnline.OFFLINE, clock.at(minutes=-30)))
    with running(stores) as s:
        for minute in range(2, 20, 2):
            check(s, clock, minutes=minute)

        assert notes(s) == []


def test_a_restart_before_the_note_is_due_still_sends_it(clock: Clock) -> None:
    stores = memory_repositories()
    nodes = cast(MemoryNodeRepository, stores.nodes)
    with running(stores) as s:
        heartbeat(s)
        seen = cast(NodeMonitor, app.state.node_monitor).last_seen(NODE)
        # The snapshot is written every 5 minutes, so its lastSeenAt can lag the last heartbeat.
        # Here it lags far enough that, if kept, the restart would take the note as already sent.
        nodes.docs[NODE] = nodes.docs[NODE].model_copy(update={"last_seen_at": clock.at(minutes=-11)})
        check(s, clock, seconds=95)

    assert nodes.docs[NODE].last_seen_at == seen  # marking it offline saved the last heartbeat
    with running(stores) as s:  # the outage is only seconds old
        check(s, clock, minutes=11)

        assert len(notes(s)) == 1


def test_saved_health_flags_survive_a_restart(clock: Clock) -> None:
    stores = with_node(saved_node(NodeOnline.ONLINE, clock.at(seconds=-10)))
    with running(stores) as s:
        heartbeat(s, batteryVoltage=11.0)

        assert not crossings(s).docs[CROSSING].sensor.battery_ok


# Follower sync


T0 = datetime(2026, 11, 3, 14, 0, tzinfo=UTC)


def registry(s: Server) -> MemoryTokenRegistry:
    return cast(MemoryTokenRegistry, s.stores.tokens)


def write_device(s: Server, token: str, at: datetime, **change: object) -> None:
    """What the app's registerDevice() does: the whole document, updatedAt the write time."""
    registry(s).docs[token] = device(token).doc.model_copy(update={"updated_at": at, **change})


def followers(s: Server) -> list[str]:
    return [d.token for d in cast(SubscriptionMap, app.state.subscriptions).followers(CROSSING)]


def sync(s: Server) -> int:
    response = s.client.post("/tasks/sync-devices", headers=TASK_AUTH)
    assert response.status_code == 200, response.text
    return cast(int, response.json()["changed"])


def test_every_device_is_loaded_at_startup() -> None:
    stores = memory_repositories()
    cast(MemoryTokenRegistry, stores.tokens).docs["phone"] = device("phone").doc
    with running(stores, follow=False) as s:
        assert followers(s) == ["phone"]


@pytest.fixture
def empty() -> Iterator[Server]:
    with running(follow=False) as s:
        yield s


def test_a_follow_reaches_the_map_on_the_next_sync(empty: Server) -> None:
    write_device(empty, "phone", T0)
    assert followers(empty) == []

    assert sync(empty) == 1

    assert followers(empty) == ["phone"]


def test_an_unfollow_reaches_the_map_on_the_next_sync(empty: Server) -> None:
    write_device(empty, "phone", T0)
    sync(empty)

    write_device(empty, "phone", T0 + timedelta(minutes=1), subscriptions=[])
    sync(empty)

    assert followers(empty) == []


def test_a_preference_change_reaches_the_map_on_the_next_sync(empty: Server) -> None:
    write_device(empty, "phone", T0)
    sync(empty)

    write_device(empty, "phone", T0 + timedelta(minutes=1), min_block_min=5)
    sync(empty)

    (phone,) = cast(SubscriptionMap, app.state.subscriptions).followers(CROSSING)
    assert phone.doc.min_block_min == 5


def test_a_follow_moves_between_crossings(empty: Server) -> None:
    write_device(empty, "phone", T0)
    sync(empty)

    write_device(empty, "phone", T0 + timedelta(minutes=1), subscriptions=["123456A"])
    sync(empty)

    assert followers(empty) == []
    subscriptions = cast(SubscriptionMap, app.state.subscriptions)
    assert [d.token for d in subscriptions.followers("123456A")] == ["phone"]


def test_a_sync_reads_only_what_changed(empty: Server) -> None:
    write_device(empty, "a", T0)
    write_device(empty, "b", T0 + timedelta(minutes=1))
    sync(empty)

    write_device(empty, "c", T0 + timedelta(minutes=2))

    assert sync(empty) == 2  # "c", and "b" again at the boundary; never "a"


def test_a_failed_sync_gets_503_and_the_next_catches_up(empty: Server) -> None:
    sync(empty)
    write_device(empty, "phone", T0)
    registry(empty).fail_next = 1

    assert empty.client.post("/tasks/sync-devices", headers=TASK_AUTH).status_code == 503
    sync(empty)

    assert followers(empty) == ["phone"]


def test_a_failed_startup_load_is_redone_by_the_first_sync() -> None:
    stores = memory_repositories()
    tokens = cast(MemoryTokenRegistry, stores.tokens)
    tokens.docs["phone"] = device("phone").doc
    tokens.fail_next = 1  # the load at startup
    with running(stores, follow=False) as s:
        assert followers(s) == []

        sync(s)

        assert followers(s) == ["phone"]


def test_device_sync_on_its_own() -> None:
    tokens = MemoryTokenRegistry()
    subscriptions = SubscriptionMap()
    syncer = DeviceSync(subscriptions)

    assert asyncio.run(syncer.load_all(tokens)) == 0
    assert syncer.last_sync is None
    tokens.docs["phone"] = device("phone").doc.model_copy(update={"updated_at": T0})

    assert asyncio.run(syncer.sync(tokens)) == 1  # no devices before, so a full read
    assert syncer.last_sync == T0


# Only the scheduler


@pytest.mark.parametrize("path", ["/tasks/check-nodes", "/tasks/sync-devices"])
@pytest.mark.parametrize(
    "headers", [{}, GOOD, {"Authorization": "Bearer bad"}], ids=["none", "node key", "bad"]
)
def test_both_routes_need_the_schedulers_identity(server: Server, path: str, headers: dict[str, str]) -> None:
    assert server.client.post(path, headers=headers).status_code == 401


@pytest.mark.parametrize("path", ["/tasks/check-nodes", "/tasks/sync-devices"])
def test_both_routes_refuse_another_account(server: Server, path: str) -> None:
    server.verifier.claims = {"email": "someone@example.com", "email_verified": True}

    assert server.client.post(path, headers=TASK_AUTH).status_code == 403


def test_a_check_with_nothing_configured_does_nothing(clock: Clock) -> None:
    with running(config=settings(nodes={}, alert_modes={CROSSING: AlertMode.BLOCKED_AND_CLEARED})) as s:
        assert check(s, clock, minutes=20) == {"wentOffline": [], "notes": 0}
