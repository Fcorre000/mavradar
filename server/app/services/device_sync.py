"""DeviceSync: keeps the SubscriptionMap in step with devices/{token} (SD8, D5).

At startup every device is loaded, before the first event. After that, Cloud Scheduler calls
/tasks/sync-devices once a minute, and only the documents whose updatedAt moved are fetched. The
app's rules make updatedAt the write time, so a follow, an unfollow and a settings change all move
it. The hot path never reads Firestore: it reads the map this keeps up to date.
"""

import asyncio
import logging
from datetime import datetime

from app.repositories.base import TokenRegistry
from app.services.subscriptions import SubscriptionMap

logger = logging.getLogger(__name__)


class DeviceSync:
    def __init__(self, subscriptions: SubscriptionMap) -> None:
        self._subscriptions = subscriptions
        # The newest updatedAt seen: Firestore's clock, so the server's clock can't skip a change.
        # None until a full load has worked, so a failed startup load is redone by the first sync.
        self._last_sync: datetime | None = None
        self._loaded = False
        self._lock = asyncio.Lock()  # one sync at a time, so last_sync only moves forward

    @property
    def last_sync(self) -> datetime | None:
        return self._last_sync

    async def load_all(self, registry: TokenRegistry) -> int:
        """SD8 messages 1 to 4. Returns how many devices were loaded."""
        async with self._lock:
            devices = await registry.load_all()
            for device in devices:
                self._subscriptions.upsert(device.token, device.doc)
            self._loaded = True
            self._advance([device.doc.updated_at for device in devices])
            return len(devices)

    async def sync(self, registry: TokenRegistry) -> int:
        """SD8 messages 5 to 12: the devices changed since the last sync. Returns how many."""
        if not self._loaded:
            logger.warning("no full device load yet; loading everything")
            return await self.load_all(registry)
        async with self._lock:
            since = self._last_sync
            if since is None:  # loaded, but there were no devices at all
                devices = await registry.load_all()
            else:
                devices = await registry.changed_since(since)
            for device in devices:
                # Moves the token between crossings and keeps the latest preferences.
                self._subscriptions.upsert(device.token, device.doc)
            self._advance([device.doc.updated_at for device in devices])
            return len(devices)

    def _advance(self, seen: list[datetime]) -> None:
        newest = max(seen, default=None)
        if newest is not None and (self._last_sync is None or newest > self._last_sync):
            self._last_sync = newest
