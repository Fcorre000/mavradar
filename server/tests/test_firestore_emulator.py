"""What actually lands in Firestore, against the local emulator (09 S3 done-when). Run from the repo
root with: firebase emulators:exec --only firestore "cd server && uv run pytest -m emulator"
"""

import asyncio
import base64
import json
import os
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast
from uuid import uuid4

import httpx2
import pytest
from google.cloud.firestore import AsyncClient
from google.cloud.firestore_v1.base_query import FieldFilter

from app.api.deps import get_clock
from app.contract import (
    AlertMode,
    BlockageEventDoc,
    CrossingDoc,
    CrossingEventIn,
    HistorySummaryDoc,
    NodeDoc,
    NodeHealthDoc,
    NodeOnline,
    NodeSide,
    ReportedState,
    SensorDoc,
)
from app.domain.crossing_state import AlertKind
from app.domain.stats import Blockage, blockage_summary
from app.main import app
from app.repositories.base import AlertRecord, EventRecord, MissingDocument, OpenBlockage
from app.repositories.firestore import (
    FirestoreAlertRecords,
    FirestoreCrossingRepository,
    FirestoreEventStore,
    FirestoreNodeRepository,
    FirestoreTokenRegistry,
    _set,  # pyright: ignore[reportPrivateUsage]  (test setup only)
)
from app.services.device_sync import DeviceSync
from app.services.subscriptions import SubscriptionMap
from tests.test_blockage_checks import GOOD, TASK_AUTH, running
from tests.test_heartbeats import heartbeat

pytestmark = pytest.mark.emulator

SCHEMA = Path(__file__).parents[2] / "contract/schemas/firestore/crossing.schema.json"
NODE_SCHEMA = SCHEMA.with_name("node.schema.json")
# Every field app/src/data/firestore-mapping.ts toReading() reads.
APP_READS = {"state", "since", "stoppedAt", "detectedAt", "clearSince", "lastReadingAt", "sensor"}
T = datetime(2026, 11, 4, 20, 14, 3, 250000, tzinfo=UTC)


def blocked_doc() -> CrossingDoc:
    return CrossingDoc(
        state=ReportedState.BLOCKED,
        since=T,
        stopped_at=None,
        detected_at=T,
        clear_since=None,
        last_reading_at=T,
        sensor=SensorDoc(name="Crossing node", battery_ok=True),
        node_ids=["node-a"],
        alert_mode=AlertMode.BLOCKED_AND_CLEARED,
        updated_at=T,
    )


async def save_and_read(doc: CrossingDoc) -> dict[str, object]:
    client = AsyncClient(project="mavradar-4a74a")
    crossing_id = f"9{uuid4().int % 10**5:05d}T"  # a fresh, valid-looking ID per test
    await FirestoreCrossingRepository(client).save_state(crossing_id, doc)
    ref = client.collection("crossings").document(crossing_id)
    snapshot = await ref.get()  # pyright: ignore[reportUnknownMemberType]  (untyped transaction arg)
    data = snapshot.to_dict()
    assert data is not None
    return data


@pytest.mark.anyio
async def test_the_document_has_exactly_the_contracts_fields() -> None:
    data = await save_and_read(blocked_doc())

    schema = cast(dict[str, dict[str, object]], json.loads(SCHEMA.read_text()))
    assert set(data) == set(schema["properties"])
    assert APP_READS <= set(data)
    assert data["sensor"] == {"name": "Crossing node", "batteryOk": True}


@pytest.mark.anyio
async def test_times_are_firestore_timestamps_and_empty_ones_are_null() -> None:
    data = await save_and_read(blocked_doc())

    # Stored as Timestamps (read back as datetimes), never as text, so the app's .toMillis() works.
    assert data["since"] == T
    assert isinstance(data["lastReadingAt"], datetime)
    assert data["stoppedAt"] is None and data["clearSince"] is None


@pytest.mark.anyio
async def test_it_reads_back_into_the_contract_model() -> None:
    data = await save_and_read(blocked_doc())

    assert CrossingDoc.model_validate(data) == blocked_doc()


# The server-only records (S3 group 2)


def an_event() -> CrossingEventIn:
    return CrossingEventIn(
        schema_version=1,
        event_id=uuid4(),
        node_id="node-a",
        crossing_id="794980D",
        from_state=ReportedState.CLEAR,
        to_state=ReportedState.BLOCKED,
        occurred_at=T,
        log_only=True,
    )


async def read(client: AsyncClient, path: str) -> dict[str, object] | None:
    ref = client.document(path)
    snapshot = await ref.get()  # pyright: ignore[reportUnknownMemberType]  (untyped transaction arg)
    return snapshot.to_dict()


@pytest.mark.anyio
async def test_a_resend_rewrites_the_same_history_document() -> None:
    client = AsyncClient(project="mavradar-4a74a")
    store = FirestoreEventStore(client)
    event = an_event()

    await store.append(EventRecord(event, T, applied=True))
    await store.append(EventRecord(event, T, applied=True))  # the resend

    data = await read(client, f"crossingEvents/{event.event_id}")
    assert data is not None and data["eventId"] == str(event.event_id) and data["receivedAt"] == T
    events = client.collection("crossingEvents")
    same_id = FieldFilter("eventId", "==", str(event.event_id))
    matching = events.where(filter=same_id)  # pyright: ignore[reportUnknownMemberType]  (untyped value arg)
    assert len([doc async for doc in matching.stream()]) == 1


@pytest.mark.anyio
async def test_alert_and_blockage_records_land_at_their_paths() -> None:
    client = AsyncClient(project="mavradar-4a74a")
    store = FirestoreAlertRecords(client)
    event_id = uuid4()
    crossing = f"9{uuid4().int % 10**5:05d}B"

    alert = AlertRecord(
        "794980D", AlertKind.CLEARED, "train-alerts", delivered=3, dead=1, failed=0, sent_at=T
    )
    await store.record_alert(event_id, alert)
    await store.save_blockage(crossing, T, {"token-a": frozenset({AlertKind.BLOCKED, AlertKind.STOPPED})})

    logged = await read(client, f"alerts/{event_id}")
    assert logged is not None and (logged["kind"], logged["delivered"], logged["dead"]) == ("cleared", 3, 1)
    blockage = await read(client, f"blockages/{crossing}")
    assert blockage is not None and blockage["told"] == {"token-a": ["blocked", "stopped"]}

    await store.delete_blockage(crossing)
    assert await read(client, f"blockages/{crossing}") is None


# The rules: an app user can read crossings, never the server's records


def app_user_token() -> str:
    """An unsigned ID token for a signed-in anonymous user. Only the emulator accepts these."""

    def part(value: dict[str, object]) -> str:
        return base64.urlsafe_b64encode(json.dumps(value).encode()).decode().rstrip("=")

    now = int(time.time())
    claims: dict[str, object] = {
        "iss": "https://securetoken.google.com/mavradar-4a74a",
        "aud": "mavradar-4a74a",
        "sub": "app-user",
        "user_id": "app-user",
        "iat": now,
        "exp": now + 3600,
        "auth_time": now,
        "firebase": {"sign_in_provider": "anonymous", "identities": {}},
    }
    return f"{part({'alg': 'none', 'typ': 'JWT'})}.{part(claims)}."


def app_user_reads(path: str) -> int:
    host = os.environ["FIRESTORE_EMULATOR_HOST"]
    url = f"http://{host}/v1/projects/mavradar-4a74a/databases/(default)/documents/{path}"
    return httpx2.get(url, headers={"Authorization": f"Bearer {app_user_token()}"}).status_code


@pytest.mark.parametrize("path", ["blockages/794980D", "crossingEvents/any", "alerts/any"])
def test_app_users_cannot_read_the_servers_records(path: str) -> None:
    assert app_user_reads(path) == 403


def test_app_users_can_read_crossings() -> None:
    # Allowed, so a missing document is 404 rather than 403: proof the rules let this one through.
    assert app_user_reads("crossings/000000Z") == 404


# History: finished blockages and summaries (S3 group 3)


@pytest.mark.anyio
async def test_history_records_land_where_the_app_reads_them() -> None:
    client = AsyncClient(project="mavradar-4a74a")
    store = FirestoreCrossingRepository(client)
    crossing = f"9{uuid4().int % 10**5:05d}H"
    blockage_id = uuid4()
    old = BlockageEventDoc(
        start=T - timedelta(days=40), end=T - timedelta(days=40), duration_min=3, stopped=False
    )
    recent = BlockageEventDoc(start=T, end=T + timedelta(minutes=15), duration_min=15, stopped=True)

    await store.add_blockage(crossing, uuid4(), old)
    await store.add_blockage(crossing, blockage_id, recent)
    await store.add_blockage(crossing, blockage_id, recent)  # the resend

    stored = await read(client, f"crossings/{crossing}/events/{blockage_id}")
    assert stored is not None and stored["start"] == T and stored["durationMin"] == 15
    assert await store.recent_blockages(crossing, T - timedelta(days=30)) == [
        recent
    ]  # one, and not the old one

    summary = blockage_summary([Blockage(T, 15, True)], T + timedelta(hours=1), 7)
    await store.save_summary(crossing, "7d", summary)
    saved = await read(client, f"crossings/{crossing}/summary/7d")
    assert saved is not None and HistorySummaryDoc.model_validate(saved) == summary


# Dead tokens (S3 group 4)


@pytest.mark.anyio
async def test_dead_tokens_are_really_deleted() -> None:
    client = AsyncClient(project="mavradar-4a74a")
    token = f"dead-{uuid4()}"
    await _set(
        client.collection("devices").document(token), {"uid": "u", "platform": "android", "updatedAt": T}
    )

    await FirestoreTokenRegistry(client).remove([token, f"never-registered-{uuid4()}"])

    assert await read(client, f"devices/{token}") is None


# Heartbeats (S4)


@pytest.mark.anyio
async def test_refreshing_last_reading_touches_only_the_times() -> None:
    client = AsyncClient(project="mavradar-4a74a")
    crossing_id = f"9{uuid4().int % 10**5:05d}R"
    repo = FirestoreCrossingRepository(client)
    await repo.save_state(crossing_id, blocked_doc())
    later = T + timedelta(seconds=30)

    await repo.refresh_last_reading(crossing_id, later)

    data = await read(client, f"crossings/{crossing_id}")
    assert data is not None
    assert data["lastReadingAt"] == later
    assert (
        CrossingDoc.model_validate(data).model_copy(update={"last_reading_at": T, "updated_at": T})
        == blocked_doc()
    )


@pytest.mark.anyio
async def test_refreshing_a_missing_crossing_creates_nothing() -> None:
    client = AsyncClient(project="mavradar-4a74a")
    crossing_id = f"9{uuid4().int % 10**5:05d}M"

    with pytest.raises(MissingDocument):
        await FirestoreCrossingRepository(client).refresh_last_reading(crossing_id, T)

    assert await read(client, f"crossings/{crossing_id}") is None


def a_node() -> NodeDoc:
    return NodeDoc(
        crossing_id="794980D",
        side=NodeSide.AT_CROSSING,
        last_seen_at=T,
        status=NodeOnline.ONLINE,
        health=NodeHealthDoc(battery_voltage=12.6, enclosure_temp_c=31.4, uptime_sec=86400, signal_dbm=None),
        flags=["batteryLow"],
        software_version="0.1.0",
        map_version="794980D-1",
    )


@pytest.mark.anyio
async def test_the_health_snapshot_matches_the_contract_and_reads_back() -> None:
    client = AsyncClient(project="mavradar-4a74a")
    node_id = f"node-{uuid4().hex[:8]}"

    await FirestoreNodeRepository(client).save_health(node_id, a_node())

    data = await read(client, f"nodes/{node_id}")
    assert data is not None
    schema = cast(dict[str, dict[str, object]], json.loads(NODE_SCHEMA.read_text()))
    assert set(data) == set(schema["properties"])
    assert NodeDoc.model_validate(data) == a_node()


@pytest.mark.anyio
async def test_marking_a_node_offline_and_reloading_last_seen() -> None:
    client = AsyncClient(project="mavradar-4a74a")
    repo = FirestoreNodeRepository(client)
    node_id = f"node-{uuid4().hex[:8]}"
    await repo.save_health(node_id, a_node())

    last_heartbeat = T + timedelta(minutes=3)  # after the snapshot
    await repo.mark_offline(node_id, last_heartbeat)

    data = await read(client, f"nodes/{node_id}")
    assert data is not None and data["status"] == "offline"
    assert (await repo.load_all())[node_id].last_seen_at == last_heartbeat
    await repo.mark_offline(node_id, None)  # not heard from this run: lastSeenAt stays
    assert (await repo.load_all())[node_id].last_seen_at == last_heartbeat
    with pytest.raises(MissingDocument):
        await repo.mark_offline(f"node-{uuid4().hex[:8]}", None)


# The startup reload (S5)


@pytest.mark.anyio
async def test_open_blockages_read_back_what_was_saved() -> None:
    client = AsyncClient(project="mavradar-4a74a")
    records = FirestoreAlertRecords(client)
    crossing_id = f"9{uuid4().int % 10**5:05d}B"
    told = {"token-a": frozenset({AlertKind.BLOCKED, AlertKind.STOPPED})}

    await records.save_blockage(crossing_id, T, told)

    found = {b.crossing_id: b for b in await records.open_blockages()}
    assert found[crossing_id] == OpenBlockage(crossing_id, T, told)

    await records.delete_blockage(crossing_id)

    assert crossing_id not in {b.crossing_id for b in await records.open_blockages()}


@pytest.mark.anyio
async def test_an_open_blockage_nobody_was_told_about_reads_back_empty() -> None:
    client = AsyncClient(project="mavradar-4a74a")
    records = FirestoreAlertRecords(client)
    crossing_id = f"9{uuid4().int % 10**5:05d}E"

    await records.save_blockage(crossing_id, T, {})

    found = {b.crossing_id: b for b in await records.open_blockages()}
    assert found[crossing_id] == OpenBlockage(crossing_id, T, {})


@pytest.mark.anyio
async def test_load_state_reads_the_crossing_back() -> None:
    client = AsyncClient(project="mavradar-4a74a")
    repo = FirestoreCrossingRepository(client)
    crossing_id = f"9{uuid4().int % 10**5:05d}L"

    assert await repo.load_state(crossing_id) is None
    await repo.save_state(crossing_id, blocked_doc())

    assert await repo.load_state(crossing_id) == blocked_doc()


@pytest.mark.anyio
async def test_load_state_skips_a_document_that_breaks_the_contract() -> None:
    client = AsyncClient(project="mavradar-4a74a")
    crossing_id = f"9{uuid4().int % 10**5:05d}X"
    await _set(client.collection("crossings").document(crossing_id), {"state": "flying"})

    assert await FirestoreCrossingRepository(client).load_state(crossing_id) is None


# The follower sync and the offline check (S6)


def device_data(crossing_id: str, at: datetime, **change: object) -> dict[str, object]:
    """A device document as the app writes it."""
    data: dict[str, object] = {
        "uid": "uid",
        "platform": "android",
        "updatedAt": at,
        "subscriptions": [crossing_id],
        "minBlockMin": 1,
    }
    return {**data, **change}


@pytest.mark.anyio
async def test_the_registry_loads_every_device_and_skips_a_broken_one() -> None:
    client = AsyncClient(project="mavradar-4a74a")
    crossing_id = f"9{uuid4().int % 10**5:05d}D"
    good, broken = f"tok-{uuid4().hex}", f"tok-{uuid4().hex}"
    await _set(client.collection("devices").document(good), device_data(crossing_id, T))
    await _set(client.collection("devices").document(broken), {"uid": "uid", "platform": "toaster"})

    devices = {d.token: d for d in await FirestoreTokenRegistry(client).load_all()}

    assert devices[good].doc.subscriptions == [crossing_id]
    assert broken not in devices


@pytest.mark.anyio
async def test_changed_since_finds_only_newer_devices_oldest_first() -> None:
    client = AsyncClient(project="mavradar-4a74a")
    base = datetime.now(UTC) + timedelta(days=365)  # later than anything another test wrote
    crossing_id = f"9{uuid4().int % 10**5:05d}C"
    old, newer, newest = (f"tok-{uuid4().hex}" for _ in range(3))
    await _set(client.collection("devices").document(old), device_data(crossing_id, base))
    await _set(
        client.collection("devices").document(newest), device_data(crossing_id, base + timedelta(seconds=2))
    )
    await _set(
        client.collection("devices").document(newer), device_data(crossing_id, base + timedelta(seconds=1))
    )

    changed = await FirestoreTokenRegistry(client).changed_since(base + timedelta(seconds=1))

    mine = [d.token for d in changed if d.token in (old, newer, newest)]  # the emulator is shared
    assert mine == [newer, newest]


@pytest.mark.anyio
async def test_nodes_load_back_into_the_contract_model() -> None:
    client = AsyncClient(project="mavradar-4a74a")
    repo = FirestoreNodeRepository(client)
    node_id = f"node-{uuid4().hex[:8]}"
    await repo.save_health(node_id, a_node())

    assert (await repo.load_all())[node_id] == a_node()


def write_now(path: str, data: dict[str, object]) -> None:
    """From a test that runs the app: a fresh client per call, since each asyncio.run is a new loop."""

    async def go() -> None:
        await _set(AsyncClient(project="mavradar-4a74a").document(path), data)

    asyncio.run(go())


def read_now(path: str) -> dict[str, object] | None:
    return asyncio.run(read(AsyncClient(project="mavradar-4a74a"), path))


def test_a_follow_and_an_unfollow_reach_the_map_through_firestore() -> None:
    crossing_id = f"9{uuid4().int % 10**5:05d}F"
    token = f"tok-{uuid4().hex}"

    with running(firestore=True, follow=False) as s:
        subscriptions = cast(SubscriptionMap, app.state.subscriptions)
        # Just after anything the startup load saw, so earlier runs' documents can't hide this one.
        synced = cast(DeviceSync, app.state.device_sync).last_sync
        later = max(synced or T, datetime.now(UTC)) + timedelta(minutes=1)
        write_now(f"devices/{token}", device_data(crossing_id, later))

        assert s.client.post("/tasks/sync-devices", headers=TASK_AUTH).status_code == 200
        assert [d.token for d in subscriptions.followers(crossing_id)] == [token]

        write_now(
            f"devices/{token}", device_data(crossing_id, later + timedelta(minutes=1), subscriptions=[])
        )
        assert s.client.post("/tasks/sync-devices", headers=TASK_AUTH).status_code == 200
        assert subscriptions.followers(crossing_id) == []


def test_a_silent_node_is_written_offline_in_firestore() -> None:
    with running(firestore=True, follow=False) as s:
        assert s.client.post("/heartbeats", headers=GOOD, json=heartbeat(state="blocked")).status_code == 200
        later = datetime.now(UTC) + timedelta(seconds=95)
        app.dependency_overrides[get_clock] = lambda: lambda: later

        assert s.client.post("/tasks/check-nodes", headers=TASK_AUTH).status_code == 200

    crossing = read_now("crossings/794980D")
    node = read_now("nodes/node-a")
    assert crossing is not None and crossing["state"] == "sensorOffline"
    assert node is not None and node["status"] == "offline"
