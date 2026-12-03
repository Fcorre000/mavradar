"""The Firestore repositories. Only ever called after the push (SD3): nothing here is on the path
an alert waits for."""

import logging
from collections.abc import AsyncIterator, Sequence
from datetime import UTC, datetime
from typing import cast
from uuid import UUID

from google.api_core.exceptions import NotFound
from google.cloud.firestore import AsyncClient, AsyncDocumentReference, DocumentSnapshot
from google.cloud.firestore_v1.base_query import FieldFilter
from pydantic import ValidationError

from app.contract import BlockageEventDoc, CrossingDoc, DeviceDoc, HistorySummaryDoc, NodeDoc, NodeOnline
from app.domain.crossing_state import AlertKind
from app.repositories.base import (
    AlertRecord,
    EventRecord,
    MissingDocument,
    OpenBlockage,
    SummaryRange,
    ToldRecord,
)
from app.services.subscriptions import Device

WRITE_TIMEOUT_S = 5

logger = logging.getLogger(__name__)


class FirestoreCrossingRepository:
    def __init__(self, client: AsyncClient) -> None:
        self._client = client

    async def save_state(self, crossing_id: str, doc: CrossingDoc) -> None:
        # Python mode keeps datetimes as datetimes, so Firestore stores real Timestamps, not text.
        data = doc.model_dump(by_alias=True)
        await _set(self._client.collection("crossings").document(crossing_id), data)

    async def load_state(self, crossing_id: str) -> CrossingDoc | None:
        ref = self._client.collection("crossings").document(crossing_id)
        snapshot = await ref.get(timeout=WRITE_TIMEOUT_S)  # pyright: ignore[reportUnknownMemberType]  (untyped transaction arg)
        data = snapshot.to_dict()
        if data is None:
            return None
        try:
            return CrossingDoc.model_validate(data)
        except ValidationError:
            logger.exception("crossings/%s doesn't match the contract; not reloaded", crossing_id)
            return None

    async def refresh_last_reading(self, crossing_id: str, at: datetime) -> None:
        ref = self._client.collection("crossings").document(crossing_id)
        await _update(ref, {"lastReadingAt": at, "updatedAt": datetime.now(UTC)})

    async def add_blockage(self, crossing_id: str, blockage_id: UUID, doc: BlockageEventDoc) -> None:
        events = self._client.collection("crossings", crossing_id, "events")
        await _set(events.document(str(blockage_id)), doc.model_dump(by_alias=True))

    async def recent_blockages(self, crossing_id: str, since: datetime) -> list[BlockageEventDoc]:
        events = self._client.collection("crossings", crossing_id, "events")
        recent = events.where(filter=FieldFilter("start", ">=", since))  # pyright: ignore[reportUnknownMemberType]  (untyped value arg)
        return [
            BlockageEventDoc.model_validate(doc.to_dict())
            async for doc in recent.stream(timeout=WRITE_TIMEOUT_S)
        ]

    async def save_summary(self, crossing_id: str, range_: SummaryRange, doc: HistorySummaryDoc) -> None:
        summary = self._client.collection("crossings", crossing_id, "summary")
        await _set(summary.document(range_), doc.model_dump(by_alias=True))


async def _set(ref: AsyncDocumentReference, data: dict[str, object]) -> None:
    await ref.set(data, timeout=WRITE_TIMEOUT_S)  # pyright: ignore[reportUnknownMemberType]  (set takes a bare dict)


async def _update(ref: AsyncDocumentReference, data: dict[str, object]) -> None:
    """Changes only these fields. Unlike set(merge=True), never creates a half-filled document."""
    try:
        await ref.update(data, timeout=WRITE_TIMEOUT_S)  # pyright: ignore[reportUnknownMemberType]  (update takes a bare dict)
    except NotFound:
        raise MissingDocument(ref.path) from None


class FirestoreEventStore:
    """crossingEvents/{eventId}. Server-only: firestore.rules opens nothing outside crossings and
    devices to the app."""

    def __init__(self, client: AsyncClient) -> None:
        self._client = client

    async def append(self, record: EventRecord) -> None:
        event = record.event
        data: dict[str, object] = event.model_dump(by_alias=True)
        data["eventId"] = str(event.event_id)  # Firestore has no UUID type
        data["receivedAt"] = record.received_at
        data["applied"] = record.applied
        await _set(self._client.collection("crossingEvents").document(str(event.event_id)), data)


class FirestoreAlertRecords:
    """alerts/{eventId} and blockages/{crossingId}. Server-only, like the event history."""

    def __init__(self, client: AsyncClient) -> None:
        self._client = client

    async def record_alert(self, event_id: UUID, record: AlertRecord) -> None:
        data: dict[str, object] = {
            "crossingId": record.crossing_id,
            "kind": record.kind.value,
            "channel": record.channel,
            "delivered": record.delivered,
            "dead": record.dead,
            "failed": record.failed,
            "sentAt": record.sent_at,
        }
        await _set(self._client.collection("alerts").document(str(event_id)), data)

    async def save_blockage(self, crossing_id: str, since: datetime | None, told: ToldRecord) -> None:
        data: dict[str, object] = {
            "since": since,
            "told": {token: sorted(kind.value for kind in kinds) for token, kinds in told.items()},
            "updatedAt": datetime.now(UTC),
        }
        await _set(self._client.collection("blockages").document(crossing_id), data)

    async def delete_blockage(self, crossing_id: str) -> None:
        await self._client.collection("blockages").document(crossing_id).delete(timeout=WRITE_TIMEOUT_S)

    async def open_blockages(self) -> list[OpenBlockage]:
        found: list[OpenBlockage] = []
        async for doc in self._client.collection("blockages").stream(timeout=WRITE_TIMEOUT_S):
            data = doc.to_dict() or {}
            since = data.get("since")
            told: dict[str, frozenset[AlertKind]] = {}
            told_data = data.get("told")
            if isinstance(told_data, dict):
                for token, kinds in cast(dict[str, object], told_data).items():
                    if isinstance(kinds, list):
                        told[token] = frozenset(AlertKind(kind) for kind in cast(list[str], kinds))
            found.append(OpenBlockage(doc.id, since if isinstance(since, datetime) else None, told))
        return found


# Firestore takes at most 500 writes in one batch.
BATCH_LIMIT = 500


# Reads at startup can be large (every device), so they get longer than a write.
READ_ALL_TIMEOUT_S = 15


class FirestoreTokenRegistry:
    def __init__(self, client: AsyncClient) -> None:
        self._client = client

    async def load_all(self) -> list[Device]:
        devices = self._client.collection("devices")
        return [d async for d in _devices(devices.stream(timeout=READ_ALL_TIMEOUT_S))]

    async def changed_since(self, since: datetime) -> list[Device]:
        devices = self._client.collection("devices")
        changed = devices.where(filter=FieldFilter("updatedAt", ">=", since)).order_by("updatedAt")  # pyright: ignore[reportUnknownMemberType]  (untyped value arg)
        return [d async for d in _devices(changed.stream(timeout=WRITE_TIMEOUT_S))]

    async def remove(self, tokens: Sequence[str]) -> None:
        for start in range(0, len(tokens), BATCH_LIMIT):
            batch = self._client.batch()
            for token in tokens[start : start + BATCH_LIMIT]:
                batch.delete(self._client.collection("devices").document(token))
            await batch.commit(timeout=WRITE_TIMEOUT_S)


async def _devices(docs: AsyncIterator[DocumentSnapshot[AsyncDocumentReference]]) -> AsyncIterator[Device]:
    async for doc in docs:
        try:
            yield Device(doc.id, DeviceDoc.model_validate(doc.to_dict()))
        except ValidationError:
            # The app writes these through rules that check the shape, so this is a bug somewhere.
            # Never log the whole token (backend guide, section 6).
            logger.exception("devices/...%s doesn't match the contract; skipped", doc.id[-6:])


class FirestoreNodeRepository:
    """nodes/{nodeId}. Server-only, like the event history."""

    def __init__(self, client: AsyncClient) -> None:
        self._client = client

    async def save_health(self, node_id: str, doc: NodeDoc) -> None:
        await _set(self._client.collection("nodes").document(node_id), doc.model_dump(by_alias=True))

    async def mark_offline(self, node_id: str, last_seen: datetime | None) -> None:
        data: dict[str, object] = {"status": NodeOnline.OFFLINE.value}
        if last_seen is not None:
            data["lastSeenAt"] = last_seen
        await _update(self._client.collection("nodes").document(node_id), data)

    async def load_all(self) -> dict[str, NodeDoc]:
        found: dict[str, NodeDoc] = {}
        async for doc in self._client.collection("nodes").stream(timeout=WRITE_TIMEOUT_S):
            try:
                found[doc.id] = NodeDoc.model_validate(doc.to_dict())
            except ValidationError:
                logger.exception("nodes/%s doesn't match the contract; not reloaded", doc.id)
        return found
