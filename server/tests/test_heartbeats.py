"""POST /heartbeats (SD5): the node's key and body, lastReadingAt before the ack, the 5-minute
health snapshot, health flags, restoring the crossing, adopting a mismatch, and never a push.

FCM is the fake and storage is in memory, as in test_events.
"""

import json
import logging
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast

import pytest
from fastapi.testclient import TestClient

from app.config import HealthLimits, NodeConfig
from app.contract import CrossingDoc, HeartbeatIn, NodeDoc, NodeOnline, ReportedState
from app.domain.crossing_state import AlertKind
from app.domain.node_health import HealthFlag, health_flags
from app.main import app
from app.repositories.memory import MemoryAlertRecords, MemoryCrossingRepository, MemoryNodeRepository
from app.services.crossing_tracker import CrossingTracker
from app.services.node_monitor import SNAPSHOT_EVERY, NodeMonitor, Unsaved
from tests.helpers import FakeFcmClient, device
from tests.test_events import (
    CROSSING,
    GOOD,
    alert_log,
    at,
    configure_blocked_and_cleared,
    repositories,
    running_client,
    subscriptions,
    tracker,
)

S = ReportedState
EXAMPLES = Path(__file__).parents[2] / "contract/examples/heartbeat"
NODE = "node-a"


def heartbeat(**change: object) -> dict[str, object]:
    """The contract's example heartbeat, sent now, saying the crossing is clear."""
    body = cast(dict[str, object], json.loads((EXAMPLES / "valid/detecting.json").read_text()))
    sent = datetime.now(UTC)
    return {**body, "state": "clear", "sentAt": f"{sent:%Y-%m-%dT%H:%M:%S.%f}"[:-3] + "Z", **change}


@pytest.fixture
def fcm() -> FakeFcmClient:
    return FakeFcmClient()


@pytest.fixture
def client(fcm: FakeFcmClient) -> Iterator[TestClient]:
    yield from running_client(fcm)


def crossings() -> MemoryCrossingRepository:
    return cast(MemoryCrossingRepository, repositories().crossings)


def nodes() -> MemoryNodeRepository:
    return cast(MemoryNodeRepository, repositories().nodes)


def blockage_copies() -> MemoryAlertRecords:
    return cast(MemoryAlertRecords, repositories().alert_records)


def crossing_doc() -> CrossingDoc:
    return crossings().docs[CROSSING]


def monitor() -> NodeMonitor:
    return cast(NodeMonitor, app.state.node_monitor)


def beat(c: TestClient, **change: object) -> int:
    return c.post("/heartbeats", headers=GOOD, json=heartbeat(**change)).status_code


# The node's key and the body


def test_a_good_heartbeat_is_acknowledged(client: TestClient) -> None:
    response = client.post("/heartbeats", headers=GOOD, json=heartbeat())

    assert response.status_code == 200
    assert response.json() == {"nodeId": NODE}


@pytest.mark.parametrize("headers", [{"X-Node-Key": "made-up"}, {}], ids=["wrong key", "no key"])
def test_wrong_or_missing_key_gets_401(client: TestClient, headers: dict[str, str]) -> None:
    assert client.post("/heartbeats", headers=headers, json=heartbeat()).status_code == 401
    assert CROSSING not in crossings().docs


@pytest.mark.parametrize("path", sorted((EXAMPLES / "invalid").glob("*.json")), ids=lambda p: p.stem)
def test_every_invalid_contract_example_gets_422(client: TestClient, path: Path) -> None:
    body = json.loads(path.read_text())

    assert client.post("/heartbeats", headers=GOOD, json=body).status_code == 422


def test_heartbeat_for_another_node_gets_422(client: TestClient) -> None:
    assert beat(client, nodeId="node-b") == 422
    assert monitor().last_seen("node-b") is None


# lastReadingAt, before the ack


def test_the_first_heartbeat_writes_the_crossing(client: TestClient) -> None:
    before = datetime.now(UTC)
    assert beat(client) == 200

    doc = crossing_doc()
    assert doc.state is S.CLEAR
    assert doc.last_reading_at >= before
    assert doc.node_ids == [NODE]


def test_each_heartbeat_refreshes_last_reading_at_and_nothing_else(client: TestClient) -> None:
    beat(client)
    first = crossing_doc()

    assert beat(client) == 200

    second = crossing_doc()
    assert crossings().refreshes == 1  # the second only touched lastReadingAt
    assert second.last_reading_at > first.last_reading_at
    assert second.model_copy(update={"last_reading_at": None, "updated_at": None}) == first.model_copy(
        update={"last_reading_at": None, "updated_at": None}
    )


def test_freshness_uses_the_servers_clock_not_the_nodes(client: TestClient) -> None:
    beat(client, sentAt="2020-01-01T00:00:00.000Z")

    assert crossing_doc().last_reading_at.year == datetime.now(UTC).year
    assert cast(datetime, monitor().last_seen(NODE)) > datetime(2020, 1, 2, tzinfo=UTC)


def test_a_missing_crossing_document_is_written_whole(client: TestClient) -> None:
    beat(client)
    del crossings().docs[CROSSING]  # deleted by hand, say

    assert beat(client) == 200
    assert crossing_doc().state is S.CLEAR


def test_a_save_that_keeps_failing_gets_503_and_the_next_heartbeat_redoes_it(client: TestClient) -> None:
    crossings().fail_next = 3  # the first try and both retries

    assert beat(client) == 503
    assert CROSSING not in crossings().docs

    assert beat(client) == 200
    assert crossing_doc().state is S.CLEAR  # the whole document, not just a refresh
    assert crossings().refreshes == 0


def test_a_state_change_that_failed_to_save_is_saved_by_the_next_heartbeat(client: TestClient) -> None:
    beat(client, state="clear")
    crossings().fail_next = 3

    assert beat(client, state="blocked") == 503
    assert crossing_doc().state is S.CLEAR

    # Same state again, so nothing new changes; the owed write must still go out, not a refresh.
    assert beat(client, state="blocked") == 200
    assert crossing_doc().state is S.BLOCKED


# The health snapshot


def test_the_first_heartbeat_writes_the_health_snapshot(client: TestClient) -> None:
    beat(client)

    doc = nodes().docs[NODE]
    assert doc.crossing_id == CROSSING
    assert doc.status is NodeOnline.ONLINE
    assert doc.health.battery_voltage == 12.6
    assert doc.flags == []
    assert doc.software_version == "0.1.0"


def test_a_heartbeat_inside_five_minutes_writes_no_snapshot(client: TestClient) -> None:
    beat(client)
    first = nodes().docs[NODE]

    beat(client, uptimeSec=86430)

    assert nodes().docs[NODE] is first


def test_a_failed_snapshot_is_written_by_the_next_heartbeat(client: TestClient) -> None:
    nodes().fail_next = 3

    assert beat(client) == 503
    assert NODE not in nodes().docs

    assert beat(client) == 200
    assert NODE in nodes().docs


def test_a_new_flag_writes_the_snapshot_at_once(client: TestClient) -> None:
    beat(client)

    beat(client, enclosureTempC=71.0)

    assert nodes().docs[NODE].flags == ["tempHigh"]


# Health flags


def test_low_battery_is_flagged_and_shown_on_the_crossing(client: TestClient) -> None:
    beat(client)
    assert crossing_doc().sensor.battery_ok

    beat(client, batteryVoltage=11.9)

    assert nodes().docs[NODE].flags == ["batteryLow"]
    assert not crossing_doc().sensor.battery_ok

    beat(client)  # charged again

    assert nodes().docs[NODE].flags == []
    assert crossing_doc().sensor.battery_ok


def test_a_new_flag_is_logged_once(client: TestClient, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING):
        beat(client, batteryVoltage=11.9)
        beat(client, batteryVoltage=11.8)

    assert [r.getMessage() for r in caplog.records].count("node health out of range: batteryLow") == 1


LIMITS = HealthLimits()


@pytest.mark.parametrize(
    ("change", "flags"),
    [
        ({}, ()),
        ({"batteryVoltage": LIMITS.battery_low_v}, ()),  # the limit itself is fine
        ({"batteryVoltage": LIMITS.battery_low_v - 0.1}, (HealthFlag.BATTERY_LOW,)),
        ({"batteryVoltage": LIMITS.battery_high_v + 0.1}, (HealthFlag.BATTERY_HIGH,)),
        ({"enclosureTempC": LIMITS.temp_low_c - 1}, (HealthFlag.TEMP_LOW,)),
        ({"enclosureTempC": LIMITS.temp_high_c + 1}, (HealthFlag.TEMP_HIGH,)),
        ({"status": "faulted"}, (HealthFlag.FAULTED,)),
        ({"status": "calibrating"}, ()),
        (
            {"batteryVoltage": 11.0, "enclosureTempC": 70, "status": "faulted"},
            (HealthFlag.BATTERY_LOW, HealthFlag.TEMP_HIGH, HealthFlag.FAULTED),
        ),
    ],
)
def test_health_flags(change: dict[str, object], flags: tuple[HealthFlag, ...]) -> None:
    assert health_flags(HeartbeatIn.model_validate(heartbeat(**change)), LIMITS) == flags


def test_the_limits_can_be_changed() -> None:
    hb = HeartbeatIn.model_validate(heartbeat(enclosureTempC=50))

    assert health_flags(hb, HealthLimits(temp_high_c=45)) == (HealthFlag.TEMP_HIGH,)


# Restoring the crossing and adopting a mismatch


def test_a_node_back_from_offline_restores_its_crossing(client: TestClient) -> None:
    client.post("/events", headers=GOOD, json=at(20, {"fromState": "approaching", "toState": "blocked"}))
    since = crossing_doc().since
    client.post("/events", headers=GOOD, json=at(21, {"fromState": "blocked", "toState": "sensorOffline"}))
    assert crossing_doc().state is S.SENSOR_OFFLINE

    assert beat(client, state="blocked") == 200

    assert crossing_doc().state is S.BLOCKED
    assert crossing_doc().since == since  # the same blockage, not a new one


def test_after_a_restart_the_first_heartbeat_sets_the_state(client: TestClient) -> None:
    assert tracker().reading(CROSSING) is None

    beat(client, state="stopped")

    assert crossing_doc().state is S.STOPPED
    assert crossing_doc().since is not None


def test_a_mismatch_is_adopted_and_logged(client: TestClient, caplog: pytest.LogCaptureFixture) -> None:
    client.post("/events", headers=GOOD, json=at(20, {"fromState": "approaching", "toState": "clear"}))

    with caplog.at_level(logging.WARNING):
        beat(client, state="blocked")  # the blocked event was lost

    assert crossing_doc().state is S.BLOCKED
    assert "state mismatch: server had clear, node reports blocked; adopted" in caplog.messages


def test_a_mismatch_that_ends_a_blockage_closes_it_without_a_cleared_alert(
    client: TestClient, fcm: FakeFcmClient
) -> None:
    configure_blocked_and_cleared()
    client.post("/events", headers=GOOD, json=at(20, {"fromState": "approaching", "toState": "blocked"}))
    subscriptions().upsert("token-a", device("token-a").doc)
    alert_log().mark_told(CROSSING, ["token-a"], AlertKind.BLOCKED)
    client.post("/events", headers=GOOD, json=at(21, {"fromState": "blocked", "toState": "stopped"}))
    assert CROSSING in blockage_copies().blockages
    pushes = len(fcm.calls)

    beat(client, state="clear")  # the clear event was lost

    assert crossing_doc().state is S.CLEAR
    assert alert_log().who_was_told(CROSSING) == {}  # the next train starts fresh
    assert CROSSING not in blockage_copies().blockages
    assert len(fcm.calls) == pushes


def test_a_heartbeat_older_than_the_last_event_changes_nothing(client: TestClient) -> None:
    client.post("/events", headers=GOOD, json=at(20, {"fromState": "approaching", "toState": "blocked"}))
    built_before = datetime.now(UTC) - timedelta(minutes=20)

    beat(client, state="clear", sentAt=f"{built_before:%Y-%m-%dT%H:%M:%S}.000Z")

    assert crossing_doc().state is S.BLOCKED


def test_calibrating_shows_unknown_until_detecting_again(client: TestClient) -> None:
    beat(client, state="clear")

    beat(client, status="calibrating")
    assert crossing_doc().state is S.SENSOR_OFFLINE
    assert nodes().docs[NODE].status is NodeOnline.CALIBRATING

    beat(client, state="clear")
    assert crossing_doc().state is S.CLEAR
    assert nodes().docs[NODE].status is NodeOnline.ONLINE


def test_a_faulted_node_shows_unknown_and_is_flagged(client: TestClient) -> None:
    beat(client, status="faulted", state="blocked")

    assert crossing_doc().state is S.SENSOR_OFFLINE
    assert nodes().docs[NODE].flags == ["faulted"]


def test_no_heartbeat_ever_sends_a_push(client: TestClient, fcm: FakeFcmClient) -> None:
    # Every way a heartbeat can change a crossing, with a follower who'd get any alert going.
    configure_blocked_and_cleared()
    subscriptions().upsert("token-a", device("token-a").doc)
    for state in ("blocked", "stopped", "blocked", "clear", "approaching", "sensorOffline", "clear"):
        assert beat(client, state=state) == 200
    beat(client, status="calibrating")
    beat(client, status="faulted")
    beat(client, batteryVoltage=10.0)

    assert fcm.calls == []


# NodeMonitor on its own, with a clock the test controls

T0 = datetime(2026, 11, 3, 14, 0, tzinfo=UTC)
CONFIG = NodeConfig(key_hash="0" * 64, crossing_id=CROSSING)


def hb(sent: datetime, **change: object) -> HeartbeatIn:
    return HeartbeatIn.model_validate({**heartbeat(**change), "sentAt": sent.isoformat()})


def test_the_snapshot_is_due_every_five_minutes() -> None:
    m = NodeMonitor(CrossingTracker(), LIMITS)
    m.record(hb(T0), CONFIG, T0)
    assert m.take_snapshot(NODE, T0) is not None

    later = T0 + SNAPSHOT_EVERY - timedelta(seconds=1)
    m.record(hb(later), CONFIG, later)
    assert m.take_snapshot(NODE, later) is None

    due = T0 + SNAPSHOT_EVERY
    m.record(hb(due), CONFIG, due)
    snapshot = cast(NodeDoc, m.take_snapshot(NODE, due))
    assert snapshot.last_seen_at == due


def test_no_snapshot_for_a_node_never_heard_from() -> None:
    assert NodeMonitor(CrossingTracker(), LIMITS).take_snapshot(NODE, T0) is None


def test_writes_handed_back_after_a_failure_are_owed_again() -> None:
    m = NodeMonitor(CrossingTracker(), LIMITS)
    m.record(hb(T0, state="blocked"), CONFIG, T0)
    owed = m.take_unsaved(CROSSING)
    assert owed == {Unsaved.CROSSING}
    assert m.take_unsaved(CROSSING) == frozenset()

    m.return_unsaved(CROSSING, owed)

    assert m.take_unsaved(CROSSING) == {Unsaved.CROSSING}


def test_an_unchanged_state_owes_nothing() -> None:
    m = NodeMonitor(CrossingTracker(), LIMITS)
    m.record(hb(T0), CONFIG, T0)
    m.take_unsaved(CROSSING)

    m.record(hb(T0 + timedelta(seconds=30)), CONFIG, T0 + timedelta(seconds=30))

    assert m.take_unsaved(CROSSING) == frozenset()
