"""The FastAPI app. Run with: uv run uvicorn app.main:app --workers 1"""

import asyncio
import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from google.cloud import tasks_v2
from google.cloud.firestore import AsyncClient

from app.api import events, health, heartbeats, tasks
from app.api.deps import get_repositories
from app.config import Settings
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
from app.services.blockage_checks import reload_open_blockages
from app.services.crossing_tracker import CrossingTracker
from app.services.event_log import EventLog
from app.services.node_monitor import NodeMonitor
from app.services.notifications import FirebaseFcmClient, NotificationService
from app.services.scheduler_auth import GoogleTokenVerifier
from app.services.subscriptions import SubscriptionMap
from app.services.task_queue import CloudTasksQueue, DisabledTaskQueue, TaskQueue

logger = logging.getLogger(__name__)

# A hung Firestore mustn't keep the server from starting.
RELOAD_TIMEOUT_S = 20


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
    # Every long-lived object is built here once and kept on app.state, never as a module
    # global, so tests can swap it (blueprint 07, Singleton card).
    settings = Settings()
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
    # Tests swap storage through this override; using it here too means the startup reload reads
    # the same stores the requests will, and never Firestore.
    override = app.dependency_overrides.get(get_repositories)
    app.state.repositories = override() if override else repositories
    app.state.event_log = EventLog()
    app.state.crossing_tracker = CrossingTracker()
    app.state.node_monitor = NodeMonitor(app.state.crossing_tracker, settings.health_limits)
    app.state.subscriptions = SubscriptionMap()
    app.state.alert_policy = AlertPolicy(app.state.subscriptions)
    fcm = FirebaseFcmClient(settings.firebase_project_id, dry_run=settings.fcm_dry_run)
    app.state.notifications = NotificationService(fcm)

    queue: TaskQueue = DisabledTaskQueue()
    if settings.tasks_configured:
        queue = CloudTasksQueue(
            tasks_v2.CloudTasksAsyncClient(),
            settings.tasks_queue_path,
            settings.service_url or "",
            settings.scheduler_sa_email or "",
        )
    app.state.task_queue = queue
    app.state.token_verifier = GoogleTokenVerifier()
    app.state.blockage_lock = asyncio.Lock()

    stores: Repositories = app.state.repositories
    try:
        reloaded = await asyncio.wait_for(
            reload_open_blockages(
                stores.alert_records, stores.crossings, stores.alert_log, app.state.crossing_tracker
            ),
            RELOAD_TIMEOUT_S,
        )
        logger.info("reloaded %d open blockages", reloaded)
    except Exception:
        # Start anyway: alerts for new trains matter more than the checks of one already blocking.
        logger.exception("reloading open blockages failed; their remaining blocked alerts are lost")
    yield


app = FastAPI(title="MavRadar", lifespan=lifespan)
app.include_router(health.router)
app.include_router(events.router)
app.include_router(heartbeats.router)
app.include_router(tasks.router)
