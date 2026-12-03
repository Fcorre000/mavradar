"""In-memory repositories, for tests and local runs. The stores can be told to fail their next
writes (`fail_next`), to exercise the 503 path."""

from collections.abc import Iterable, Sequence
from datetime import UTC, datetime
from uuid import UUID

from app.contract import BlockageEventDoc, CrossingDoc, DeviceDoc, HistorySummaryDoc, NodeDoc, NodeOnline
from app.domain.crossing_state import AlertKind
from app.repositories.base import (
    AlertRecord,
    EventRecord,
    MissingDocument,
    OpenBlockage,
    Repositories,
    SummaryRange,
    ToldRecord,
)
from app.services.subscriptions import Device


class MemoryAlertLog:
    """The one AlertLog: it lives in memory, and FirestoreAlertRecords holds its copy."""

    def __init__(self) -> None:
        self._since: dict[str, datetime | None] = {}
        self._told: dict[str, dict[str, frozenset[AlertKind]]] = {}

    def open_blockage(self, crossing_id: str, since: datetime) -> None:
        if crossing_id not in self._since or self._since[crossing_id] != since:
            self._since[crossing_id] = since
            self._told[crossing_id] = {}

    def current(self, crossing_id: str) -> OpenBlockage | None:
        if crossing_id not in self._since and not self._told.get(crossing_id):
            return None
        return OpenBlockage(crossing_id, self._since.get(crossing_id), self.who_was_told(crossing_id))

    def restore(self, blockage: OpenBlockage) -> None:
        self._since[blockage.crossing_id] = blockage.since
        self._told[blockage.crossing_id] = dict(blockage.told)

    def who_was_told(self, crossing_id: str) -> ToldRecord:
        return dict(self._told.get(crossing_id, {}))

    def mark_told(self, crossing_id: str, tokens: Iterable[str], kind: AlertKind) -> None:
        told = self._told.setdefault(crossing_id, {})
        for token in tokens:
            told[token] = told.get(token, frozenset()) | {kind}

    def close_blockage(self, crossing_id: str) -> None:
        self._since.pop(crossing_id, None)
        self._told.pop(crossing_id, None)


class _Flaky:
    def __init__(self) -> None:
        self.fail_next = 0  # tests set this to make the next writes fail

    def _maybe_fail(self) -> None:
        if self.fail_next:
            self.fail_next -= 1
            raise ConnectionError("Firestore unavailable")


class MemoryCrossingRepository(_Flaky):
    def __init__(self) -> None:
        super().__init__()
        self.docs: dict[str, CrossingDoc] = {}
        self.blockages: dict[str, dict[UUID, BlockageEventDoc]] = {}
        self.summaries: dict[tuple[str, SummaryRange], HistorySummaryDoc] = {}
        self.refreshes = 0  # lastReadingAt-only updates

    async def save_state(self, crossing_id: str, doc: CrossingDoc) -> None:
        self._maybe_fail()
        self.docs[crossing_id] = doc

    async def load_state(self, crossing_id: str) -> CrossingDoc | None:
        self._maybe_fail()
        return self.docs.get(crossing_id)

    async def refresh_last_reading(self, crossing_id: str, at: datetime) -> None:
        self._maybe_fail()
        doc = self.docs.get(crossing_id)
        if doc is None:
            raise MissingDocument(crossing_id)
        self.docs[crossing_id] = doc.model_copy(
            update={"last_reading_at": at, "updated_at": datetime.now(UTC)}
        )
        self.refreshes += 1

    async def add_blockage(self, crossing_id: str, blockage_id: UUID, doc: BlockageEventDoc) -> None:
        self._maybe_fail()
        self.blockages.setdefault(crossing_id, {})[blockage_id] = doc

    async def recent_blockages(self, crossing_id: str, since: datetime) -> list[BlockageEventDoc]:
        self._maybe_fail()
        return [doc for doc in self.blockages.get(crossing_id, {}).values() if doc.start >= since]

    async def save_summary(self, crossing_id: str, range_: SummaryRange, doc: HistorySummaryDoc) -> None:
        self._maybe_fail()
        self.summaries[(crossing_id, range_)] = doc


class MemoryEventStore(_Flaky):
    def __init__(self) -> None:
        super().__init__()
        self.records: dict[UUID, EventRecord] = {}

    async def append(self, record: EventRecord) -> None:
        self._maybe_fail()
        self.records[record.event.event_id] = record


class MemoryAlertRecords(_Flaky):
    def __init__(self) -> None:
        super().__init__()
        self.alerts: dict[UUID, AlertRecord] = {}
        self.blockages: dict[str, tuple[datetime | None, ToldRecord]] = {}

    async def record_alert(self, event_id: UUID, record: AlertRecord) -> None:
        self._maybe_fail()
        self.alerts[event_id] = record

    async def save_blockage(self, crossing_id: str, since: datetime | None, told: ToldRecord) -> None:
        self._maybe_fail()
        self.blockages[crossing_id] = (since, dict(told))

    async def delete_blockage(self, crossing_id: str) -> None:
        self._maybe_fail()
        self.blockages.pop(crossing_id, None)

    async def open_blockages(self) -> list[OpenBlockage]:
        self._maybe_fail()
        return [
            OpenBlockage(crossing_id, since, told) for crossing_id, (since, told) in self.blockages.items()
        ]


class MemoryTokenRegistry(_Flaky):
    def __init__(self) -> None:
        super().__init__()
        self.docs: dict[str, DeviceDoc] = {}  # what the app has written
        self.removed: list[str] = []

    async def load_all(self) -> list[Device]:
        self._maybe_fail()
        return [Device(token, doc) for token, doc in self.docs.items()]

    async def changed_since(self, since: datetime) -> list[Device]:
        self._maybe_fail()
        changed = [Device(token, doc) for token, doc in self.docs.items() if doc.updated_at >= since]
        return sorted(changed, key=lambda device: device.doc.updated_at)

    async def remove(self, tokens: Sequence[str]) -> None:
        self._maybe_fail()
        self.removed.extend(token for token in tokens if token not in self.removed)
        for token in tokens:
            self.docs.pop(token, None)


class MemoryNodeRepository(_Flaky):
    def __init__(self) -> None:
        super().__init__()
        self.docs: dict[str, NodeDoc] = {}

    async def save_health(self, node_id: str, doc: NodeDoc) -> None:
        self._maybe_fail()
        self.docs[node_id] = doc

    async def mark_offline(self, node_id: str, last_seen: datetime | None) -> None:
        self._maybe_fail()
        doc = self.docs.get(node_id)
        if doc is None:
            raise MissingDocument(node_id)
        self.docs[node_id] = doc.model_copy(
            update={"status": NodeOnline.OFFLINE, "last_seen_at": last_seen or doc.last_seen_at}
        )

    async def load_all(self) -> dict[str, NodeDoc]:
        self._maybe_fail()
        return dict(self.docs)


def memory_repositories() -> Repositories:
    return Repositories(
        alert_log=MemoryAlertLog(),
        crossings=MemoryCrossingRepository(),
        events=MemoryEventStore(),
        alert_records=MemoryAlertRecords(),
        tokens=MemoryTokenRegistry(),
        nodes=MemoryNodeRepository(),
    )
