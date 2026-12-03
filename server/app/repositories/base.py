"""The repository protocols (blueprint 08, section 2).

Routes and services depend on these protocols, never on a storage implementation. memory.py has the
in-memory versions, used by tests; firestore.py has the Firestore ones.
"""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol
from uuid import UUID

from app.contract import BlockageEventDoc, CrossingDoc, CrossingEventIn, HistorySummaryDoc, NodeDoc
from app.domain.crossing_state import AlertKind
from app.services.subscriptions import Device

# push token -> the alert kinds that phone was sent during the current blockage
ToldRecord = Mapping[str, frozenset[AlertKind]]


@dataclass(frozen=True)
class OpenBlockage:
    """A blockage that hasn't cleared: when it started, and who was told what about it."""

    crossing_id: str
    since: datetime | None  # None only for a record saved before S5 kept the start
    told: ToldRecord


class AlertLog(Protocol):
    """Who was told what about each crossing's current blockage (SD4). Kept in memory so the hot
    path reads nothing from Firestore; S3 also writes it there, so a restart can reload it."""

    def open_blockage(self, crossing_id: str, since: datetime) -> None:
        """A new blockage started (SD4 message 1). Replaces any record of an older one."""
        ...

    def current(self, crossing_id: str) -> OpenBlockage | None:
        """The open blockage, or None when there is none."""
        ...

    def restore(self, blockage: OpenBlockage) -> None:
        """Puts back a blockage reloaded from Firestore at startup."""
        ...

    def who_was_told(self, crossing_id: str) -> ToldRecord: ...

    def mark_told(self, crossing_id: str, tokens: Iterable[str], kind: AlertKind) -> None: ...

    def close_blockage(self, crossing_id: str) -> None:
        """The train has cleared: forget who was told, so the next train starts fresh."""
        ...


SummaryRange = Literal["7d", "30d"]


class MissingDocument(Exception):
    """An update found no document to change."""


class CrossingRepository(Protocol):
    """crossings/{usdotId} and its events and summary, all of which the app reads (SD3)."""

    async def save_state(self, crossing_id: str, doc: CrossingDoc) -> None:
        """Replaces the whole document. Raises if the write fails."""
        ...

    async def refresh_last_reading(self, crossing_id: str, at: datetime) -> None:
        """Sets only lastReadingAt and updatedAt, so a heartbeat can't overwrite a state an event
        request is writing at the same moment (SD5 messages 18 and 19). Raises MissingDocument if
        the crossing has no document yet."""
        ...

    async def load_state(self, crossing_id: str) -> CrossingDoc | None:
        """The saved crossing document, for the startup reload. None if missing or unreadable."""
        ...

    async def add_blockage(self, crossing_id: str, blockage_id: UUID, doc: BlockageEventDoc) -> None:
        """crossings/{id}/events/{blockageId}, keyed by the clearing event's eventId so a resend
        rewrites the same record instead of adding a second blockage to History."""
        ...

    async def recent_blockages(self, crossing_id: str, since: datetime) -> list[BlockageEventDoc]:
        """Finished blockages that started at or after `since`."""
        ...

    async def save_summary(self, crossing_id: str, range_: SummaryRange, doc: HistorySummaryDoc) -> None: ...


@dataclass(frozen=True)
class EventRecord:
    """One accepted event, for the history: log-only and out-of-order ones too."""

    event: CrossingEventIn
    received_at: datetime  # the server's clock
    applied: bool  # False: older than the crossing's state, so history only


@dataclass(frozen=True)
class AlertRecord:
    """One alert that went out. Counts only: push tokens are private and stay out of logs."""

    crossing_id: str
    kind: AlertKind
    channel: str
    delivered: int
    dead: int
    failed: int
    sent_at: datetime


class CrossingEventStore(Protocol):
    """crossingEvents/{eventId}, server-only. Keyed by eventId, so a resend rewrites the same
    document instead of adding a second one."""

    async def append(self, record: EventRecord) -> None: ...


class AlertRecordStore(Protocol):
    """The Firestore copies of the alert log and the open blockage records (OQ16), server-only.
    Every write is idempotent, so a failed save can simply be redone."""

    async def record_alert(self, event_id: UUID, record: AlertRecord) -> None:
        """alerts/{eventId}: at most one alert per event."""
        ...

    async def save_blockage(self, crossing_id: str, since: datetime | None, told: ToldRecord) -> None:
        """blockages/{crossingId}: who was told what during the current blockage."""
        ...

    async def delete_blockage(self, crossing_id: str) -> None: ...

    async def open_blockages(self) -> list[OpenBlockage]:
        """Every blockages/{crossingId}, for the startup reload."""
        ...


class TokenRegistry(Protocol):
    """devices/{fcmToken}, written by the app's registerDevice(). The server reads them into the
    SubscriptionMap (SD8) and deletes only tokens FCM reported dead (SD3 messages 7 to 9)."""

    async def load_all(self) -> list[Device]:
        """Every device, at startup. A document that breaks the contract is skipped and logged."""
        ...

    async def changed_since(self, since: datetime) -> list[Device]:
        """Devices whose updatedAt is at or after `since`, oldest first (SD8). At, not after, so a
        write in the same instant as the last one seen is never missed; reading it twice is fine."""
        ...

    async def remove(self, tokens: Sequence[str]) -> None:
        """Deleting a document that's already gone is fine, so a resend can redo this."""
        ...


class NodeRepository(Protocol):
    """nodes/{nodeId}, server-only (UC12). Written every 5 minutes, not on every heartbeat (OQ7)."""

    async def save_health(self, node_id: str, doc: NodeDoc) -> None:
        """Replaces the whole document."""
        ...

    async def mark_offline(self, node_id: str, last_seen: datetime | None) -> None:
        """Sets status to offline (UC3 step 5), and lastSeenAt to the last heartbeat when known: the
        5-minute snapshot can lag it, and a restart reads it to tell whether the outage's note went
        out. Raises MissingDocument for a node never saved."""
        ...

    async def load_all(self) -> dict[str, NodeDoc]:
        """Every node's saved document, for the startup reload (SD6, UC3 2a)."""
        ...


@dataclass
class Repositories:
    """Built once by the lifespan. Tests swap in the in-memory ones."""

    alert_log: AlertLog
    crossings: CrossingRepository
    events: CrossingEventStore
    alert_records: AlertRecordStore
    tokens: TokenRegistry
    nodes: NodeRepository
