"""Settings from environment variables. See .env.example."""

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.contract import AlertMode, CrossingId, NodeSide


class NodeConfig(BaseModel):
    """One field node: the SHA-256 hash of its key (never the key itself) and the crossing it watches."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    # 64 hex characters, so pasting the raw key here by mistake fails at startup.
    key_hash: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    crossing_id: CrossingId
    side: NodeSide = NodeSide.AT_CROSSING  # D4: the one node sits at the crossing


class HealthLimits(BaseModel):
    """Readings outside these get flagged for the maintainer (UC2 step 4, UC12). Starting values for
    the 12 V LiFePO4 battery and the enclosure, to tune once the node has run outdoors."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    # About 20% charge at rest; the charge controller's load cutoff sits well below this.
    battery_low_v: float = 12.4
    # Above the charger's absorption voltage (about 14.4 V), so a normal charge never trips it.
    battery_high_v: float = 14.8
    # LiFePO4 must not charge below freezing.
    temp_low_c: float = 0
    temp_high_c: float = 60


class Settings(BaseSettings):
    """Read once at startup by the lifespan; a missing or bad value fails there, not mid-request."""

    model_config = SettingsConfigDict(env_prefix="MAVRADAR_", env_file=".env", extra="ignore", frozen=True)

    version: str = "dev"
    # MAVRADAR_NODES, as JSON: {"node-id": {"key_hash": "...", "crossing_id": "794980D"}}.
    # On Cloud Run this comes from Secret Manager as an env var (S7).
    nodes: dict[str, NodeConfig] = Field(default_factory=dict[str, NodeConfig])
    # MAVRADAR_ALERT_MODES, as JSON: {"794980D": "blockedAndCleared"}. A crossing that isn't listed
    # is logOnly, so a forgotten entry stays silent instead of alerting (D1: every crossing starts
    # there). Changing a mode is rare, so a restart to pick it up is fine.
    alert_modes: dict[CrossingId, AlertMode] = Field(default_factory=dict[CrossingId, AlertMode])

    # MAVRADAR_FCM_DRY_RUN. On unless someone turns it off on purpose: in dry run FCM checks every
    # message but nothing reaches a phone, so a forgotten setting can't send a real alert.
    fcm_dry_run: bool = True
    # Cloud Tasks and Cloud Scheduler (D5, S5). MAVRADAR_SERVICE_URL is this service's Cloud Run URL:
    # where tasks call back, and the audience their identity tokens must carry.
    # MAVRADAR_SCHEDULER_SA_EMAIL is the service account that signs those calls. Without both,
    # no task is scheduled and every /tasks call is refused.
    service_url: str | None = None
    scheduler_sa_email: str | None = None
    tasks_location: str = "us-central1"
    tasks_queue: str = "blockage-checks"

    # MAVRADAR_HEALTH_LIMITS, as JSON, to override any of the defaults.
    health_limits: HealthLimits = HealthLimits()
    firebase_project_id: str = "mavradar-4a74a"

    @property
    def tasks_configured(self) -> bool:
        return bool(self.service_url and self.scheduler_sa_email)

    @property
    def tasks_queue_path(self) -> str:
        return (
            f"projects/{self.firebase_project_id}/locations/{self.tasks_location}/queues/{self.tasks_queue}"
        )

    def alert_mode(self, crossing_id: str) -> AlertMode:
        return self.alert_modes.get(crossing_id, AlertMode.LOG_ONLY)

    def node_ids(self, crossing_id: str) -> list[str]:
        """The nodes watching a crossing (the contract allows two)."""
        return sorted(node_id for node_id, node in self.nodes.items() if node.crossing_id == crossing_id)[:2]
