"""The FastAPI app. Run with: uv run uvicorn app.main:app --workers 1"""

import asyncio
import logging
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import cast

from fastapi import FastAPI
from google.cloud import tasks_v2
from google.cloud.firestore import AsyncClient

from app.api import events, health, heartbeats, tasks
from app.api.deps import get_repositories, get_settings, get_task_queue
from app.config import Settings
from app.log import configure_logging
from app.repositories.base import Repositories
from app.repositories.firestore import (
    FirestoreAlertRecords,
    FirestoreCrossingRepository,
    FirestoreEventStore,
    FirestoreNodeRepository,
    FirestoreTokenRegistry,
)
from app.repositories.memory import MemoryAlertLog
from app.services.alert_policy import AlertPolicy
from app.services.blockage_checks import reload_crossings, reload_open_blockages
from app.services.crossing_tracker import CrossingTracker
from app.services.device_sync import DeviceSync
from app.services.event_log import EventLog
from app.services.node_monitor import NodeMonitor
from app.services.notifications import FirebaseFcmClient, NotificationService
from app.services.scheduler_auth import GoogleTokenVerifier
from app.services.subscriptions import SubscriptionMap
from app.services.task_queue import CloudTasksQueue, DisabledTaskQueue, TaskQueue

logger = logging.getLogger(__name__)

# A hung Firestore mustn't keep the server from starting.
RELOAD_TIMEOUT_S = 20


def _overridden[T](app: FastAPI, provider: Callable[..., T], build: Callable[[], T]) -> T:
    """Tests swap settings, storage and the task queue through dependency overrides. The lifespan
    uses the same ones, so what it loads at startup matches what requests see, and a test never
    builds a client that needs Google credentials."""
    override = app.dependency_overrides.get(provider)
    return cast(T, override()) if override else build()


def _task_queue(settings: Settings) -> TaskQueue:
    if not settings.tasks_configured:
        return DisabledTaskQueue()
    return CloudTasksQueue(
        tasks_v2.CloudTasksAsyncClient(),
        settings.tasks_queue_path,
        settings.service_url or "",
        settings.scheduler_sa_email or "",
    )


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
    # First, so the startup loads below are logged too.
    configure_logging()
    # Every long-lived object is built here once and kept on app.state, never as a module
    # global, so tests can swap it (blueprint 07, Singleton card).
    settings: Settings = _overridden(app, get_settings, Settings)
    app.state.settings = settings
    # Application Default Credentials, or the emulator when FIRESTORE_EMULATOR_HOST is set.
    firestore = AsyncClient(project=settings.firebase_project_id)
    repositories = Repositories(
        alert_log=MemoryAlertLog(),  # in memory for the hot path; alert_records keeps its copy
        crossings=FirestoreCrossingRepository(firestore),
        events=FirestoreEventStore(firestore),
        alert_records=FirestoreAlertRecords(firestore),
        tokens=FirestoreTokenRegistry(firestore),
        nodes=FirestoreNodeRepository(firestore),
    )
    app.state.repositories = _overridden(app, get_repositories, lambda: repositories)
    app.state.event_log = EventLog()
    app.state.crossing_tracker = CrossingTracker()
    started_at = datetime.now(UTC)
    app.state.node_monitor = NodeMonitor(app.state.crossing_tracker, settings.health_limits, started_at)
    app.state.subscriptions = SubscriptionMap()
    app.state.device_sync = DeviceSync(app.state.subscriptions)
    app.state.alert_policy = AlertPolicy(app.state.subscriptions)
    fcm = FirebaseFcmClient(settings.firebase_project_id, dry_run=settings.fcm_dry_run)
    app.state.notifications = NotificationService(fcm)

    app.state.task_queue = _overridden(app, get_task_queue, lambda: _task_queue(settings))
    app.state.token_verifier = GoogleTokenVerifier()
    app.state.blockage_lock = asyncio.Lock()

    stores: Repositories = app.state.repositories
    # Startup loads (SD6, SD8), before the first request. Each is bounded and none stops the
    # server starting: it's better up with a gap than not up at all.
    try:
        loaded = await asyncio.wait_for(app.state.device_sync.load_all(stores.tokens), RELOAD_TIMEOUT_S)
        logger.info("loaded %d devices", loaded)
    except Exception:
        logger.exception("loading devices failed; the first sync will load them all")
    try:
        saved_nodes = await asyncio.wait_for(stores.nodes.load_all(), RELOAD_TIMEOUT_S)
        for node_id, doc in saved_nodes.items():
            config = settings.nodes.get(node_id)
            if config is not None:
                app.state.node_monitor.restore(node_id, config, doc, started_at)
    except Exception:
        logger.exception("reloading nodes failed; they count as unheard-from since the start")
    try:
        reloaded = await asyncio.wait_for(
            reload_open_blockages(
                stores.alert_records, stores.crossings, stores.alert_log, app.state.crossing_tracker
            ),
            RELOAD_TIMEOUT_S,
        )
        logger.info("reloaded %d open blockages", reloaded)
        crossing_ids = sorted({node.crossing_id for node in settings.nodes.values()})
        await asyncio.wait_for(
            reload_crossings(crossing_ids, stores.crossings, app.state.crossing_tracker), RELOAD_TIMEOUT_S
        )
    except Exception:
        # Start anyway: alerts for new trains matter more than the checks of one already blocking.
        # A blocking crossing whose record didn't load isn't reloaded either: its checks would tell
        # everyone again.
        logger.exception("reloading crossings failed; the remaining alerts of open blockages are lost")
    yield


app = FastAPI(title="MavRadar", lifespan=lifespan)
app.include_router(health.router)
app.include_router(events.router)
app.include_router(heartbeats.router)
app.include_router(tasks.router)
