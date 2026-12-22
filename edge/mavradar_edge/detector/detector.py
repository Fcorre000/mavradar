"""Detector: radar readings in, CrossingEvents out (SD1 messages 3 to 6; blueprint 06).

Feed it every reading with on_reading(). When the radar is lost or goes silent, the live source
raises RadarLost and the run loop calls radar_lost() before the node exits (E6). A change in what
the crossing is, as the server sees it, produces exactly one CrossingEvent, per 06's "Which
changes produce a CrossingEvent".

From sensorOffline (a lost radar, or a live start) it waits for a range frame before saying
anything else: only a frame shows a train that is already stopped.

Log-only mode is not a state: the same machine runs, and every event carries the flag.
"""

import logging
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from mavradar_edge.contract import CrossingEvent, Direction, NodeStatus, ReportedState, Train
from mavradar_edge.detector.background import BackgroundMap, BandWatcher
from mavradar_edge.detector.classifier import RuleBasedClassifier, TrainClassifier, Verdict, oc_says_train
from mavradar_edge.detector.settings import DetectorSettings
from mavradar_edge.detector.states import FAULTED, IDLE, DetectorState, Evidence
from mavradar_edge.detector.track import Track, TrackBuilder
from mavradar_edge.radar.source import OcReport, RangeFrame, Reading

logger = logging.getLogger(__name__)

CLASSIFIER_VERSION = "rules-3"  # so later data shows which rules made each call
TRAIN_STATES = (ReportedState.APPROACHING, ReportedState.BLOCKED, ReportedState.STOPPED)
CALL_MEMORY_S = 900.0  # how far back an OC report can look for the detector's own call


def wall_clock(t: float) -> datetime:
    """On the node, a reading is heard now. Tests map the radar's seconds onto a fixed start instead."""
    return datetime.now(UTC)


@dataclass(frozen=True)
class DetectorStatus:
    """What a heartbeat says about detection (SD5 messages 2 and 3)."""

    status: NodeStatus
    state: ReportedState
    map_version: str


class Detector:
    def __init__(
        self,
        *,
        node_id: str,
        crossing_id: str,
        log_only: bool,
        background: BackgroundMap,
        settings: DetectorSettings,
        classifier: TrainClassifier | None = None,
        time_of: Callable[[float], datetime] = wall_clock,
        new_id: Callable[[], str] = lambda: str(uuid4()),
        start_offline: bool = False,
    ) -> None:
        """`background` is required: without a map of the empty crossing there's no seeing a stopped
        train. Capturing one is calibration (E5). `start_offline` is for the real radar: until its
        first range frame the crossing is sensorOffline, never clear (E6). A replay starts clear."""
        self._node_id = node_id
        self._crossing_id = crossing_id
        self._log_only = log_only
        self._s = settings
        self._classifier = classifier or RuleBasedClassifier(settings)
        self._time_of = time_of
        self._new_id = new_id
        self._tracks = TrackBuilder(settings)
        self._band = BandWatcher(background, settings)
        self._map_version = background.version
        self._state: DetectorState = FAULTED if start_offline else IDLE
        self._last_reading_t: float | None = None
        self._last_reading_at: datetime | None = None  # the same moment on the node's clock
        self._last_event_at: datetime | None = None
        self._quiet_since: float | None = None
        self._train_calls: deque[float] = deque()  # times the detector reported a train

    @property
    def state(self) -> DetectorState:
        return self._state

    def current_status(self) -> DetectorStatus:
        """Safe to call from the heartbeat thread: it reads the state once, and swapping one
        reference is atomic in Python, so it never sees half a change. Calibrating arrives with E5."""
        state = self._state
        status = NodeStatus.FAULTED if state is FAULTED else NodeStatus.DETECTING
        return DetectorStatus(status, state.reported, self._map_version)

    def on_reading(self, reading: Reading) -> CrossingEvent | None:
        t = reading.t
        self._last_reading_t, self._last_reading_at = t, self._time_of(t)
        self._band.add(reading)
        track = self._tracks.add(reading, self._band.last_occupied_t)
        if isinstance(reading, OcReport):
            self._check_oc(reading)
        if self._state is FAULTED and not isinstance(reading, RangeFrame):
            return None

        occupied = self._band.occupied(t)
        still_s = self._tracks.still_s(t)
        verdict = self._classifier.classify(track, occupied, still_s)
        moving = still_s < self._s.motion_window_s
        if verdict is Verdict.NOT_A_TRAIN and not occupied and not moving:
            if self._quiet_since is None:
                self._quiet_since = t
        else:
            self._quiet_since = None
        quiet_s = 0.0 if self._quiet_since is None else t - self._quiet_since

        left = self._band.empty_s(t) >= self._s.clear_moving_s

        ev = Evidence(t, verdict, track is not None, moving, occupied, quiet_s, left)
        new = self._state.next(ev, self._s.clear_hold_s)
        # A clear happened when the quiet began, or when the train left the band while traffic kept
        # moving, not when it was confirmed.
        began = None
        if quiet_s >= self._s.clear_hold_s:
            began = self._quiet_since
        elif left:
            began = self._band.empty_since_t
        at = began if new.reported is ReportedState.CLEAR and began is not None else t
        return self._move(new, at, track)

    def tick(self, now: float) -> CrossingEvent | None:
        """Call regularly with the radar's clock. Silence for fault_after_s means the radar has
        stopped responding."""
        if self._state is FAULTED or self._last_reading_t is None:
            return None
        if now - self._last_reading_t >= self._s.fault_after_s:
            return self._move(FAULTED, now, None)
        return None

    def radar_lost(self) -> CrossingEvent | None:
        """The radar is gone or silent and the node is about to exit: sensorOffline, dated at the
        last reading heard."""
        if self._state is FAULTED:
            return None
        return self._move(FAULTED, self._last_reading_t or 0.0, None)

    def _move(self, new: DetectorState, at: float, track: Track | None) -> CrossingEvent | None:
        old, self._state = self._state, new
        if new.reported in TRAIN_STATES:
            self._remember_call(at)
        if new.reported is old.reported:
            return None  # Idle and Tracking both read as clear: no event
        event = CrossingEvent(
            event_id=self._new_id(),
            node_id=self._node_id,
            crossing_id=self._crossing_id,
            from_state=old.reported,
            to_state=new.reported,
            occurred_at=self._occurred_at(at),
            log_only=self._log_only,
            train=_train(track)
            if new.reported in (ReportedState.APPROACHING, ReportedState.BLOCKED)
            else None,
            classifier_version=CLASSIFIER_VERSION,
        )
        logger.info(
            "%s to %s",
            event.from_state,
            event.to_state,
            extra={"event_id": event.event_id, "crossing_id": self._crossing_id, "log_only": self._log_only},
        )
        return event

    def _occurred_at(self, t: float) -> datetime:
        """Radar time `t` on the node's clock, counted from the last reading, since an event can be
        dated before the reading that confirmed it. Never before the last event: the server drops
        one that is."""
        if self._last_reading_t is None or self._last_reading_at is None:
            at = self._time_of(t)
        else:
            at = self._last_reading_at + timedelta(seconds=t - self._last_reading_t)
        self._last_event_at = at if self._last_event_at is None else max(at, self._last_event_at)
        return self._last_event_at

    def _remember_call(self, t: float) -> None:
        self._train_calls.append(t)
        while self._train_calls and t - self._train_calls[0] > CALL_MEMORY_S:
            self._train_calls.popleft()

    def _check_oc(self, oc: OcReport) -> None:
        """The after-the-fact double-check: does the radar's own summary agree with the call?"""
        called = any(oc.start_time <= t <= oc.end_time for t in self._train_calls)
        says = oc_says_train(oc, self._s)
        if called == says:
            return
        logger.warning(
            "OC disagrees: likely %s (%.1f s in view, %.0f m long, %.1f to %.1f)",
            "false alarm" if called else "miss",
            oc.delta_time_msec / 1000,
            oc.length_m,
            oc.start_time,
            oc.end_time,
            extra={"crossing_id": self._crossing_id, "oc_says_train": says, "detector_called_train": called},
        )


def _train(track: Track | None) -> Train | None:
    if track is None or not track.speeds_mps:
        return None
    return Train(
        speed_mps=round(track.median_speed_mps, 2),
        direction=Direction.TOWARD if track.toward else Direction.AWAY,
    )
