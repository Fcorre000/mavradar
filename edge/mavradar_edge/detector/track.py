"""Track: one thing the radar keeps seeing, built up reading by reading.

Speed and range are measured separately and never paired (radar/source.py). The track takes its
duration, speed and direction from the speed reports, and from the range frames only when the
track band last looked train-sized (the BandWatcher decides, against the background map). The
classifier relates them by asking for both at once, never by matching one speed to one distance.

Not from range reports: they list only the strongest echo, and a mast or gate arm nearer the
radar can outshout a train on every line (E6 bench test).
"""

import statistics
from collections import deque
from dataclasses import dataclass, field

from mavradar_edge.detector.settings import DetectorSettings
from mavradar_edge.radar.source import Reading, SpeedReport

RECENT = 10  # speed readings that decide the current direction
SPEEDS_KEPT = 100  # about 10 s of them: every reading takes their median, and traffic can go on for hours


def _speeds() -> deque[float]:
    return deque(maxlen=SPEEDS_KEPT)


@dataclass
class Track:
    start_t: float  # first strong speed reading
    last_t: float  # latest strong speed reading
    now: float  # the latest reading of any kind
    speeds_mps: deque[float] = field(default_factory=_speeds)  # the latest strong readings, signed
    last_in_band_t: float | None = None  # latest range frame with the track band train-sized
    in_band_since_t: float | None = None  # where that stretch began, across gaps between cars

    @property
    def duration_s(self) -> float:
        return self.last_t - self.start_t

    @property
    def in_band_s(self) -> float:
        """How long the track band has stayed train-sized. Not the track's own duration: steady road
        traffic is one long track, so that says nothing about what is on the rails."""
        if self.last_in_band_t is None or self.in_band_since_t is None:
            return 0.0
        return self.last_in_band_t - self.in_band_since_t

    @property
    def median_speed_mps(self) -> float:
        return statistics.median(abs(s) for s in self.speeds_mps)

    @property
    def toward(self) -> bool:
        """Mostly moving toward the radar lately. Positive speed is toward, so toward also means
        the range is closing."""
        recent = list(self.speeds_mps)[-RECENT:]
        return sum(s > 0 for s in recent) > len(recent) / 2

    def in_band(self, window_s: float) -> bool:
        return self.last_in_band_t is not None and self.now - self.last_in_band_t <= window_s


class TrackBuilder:
    """Feed it every reading in time order; it keeps the current track, or none."""

    def __init__(self, settings: DetectorSettings) -> None:
        self._settings = settings
        self._track: Track | None = None
        self._last_motion_t: float | None = None

    def still_s(self, now: float) -> float:
        """How long nothing has moved, even after the track ended. Infinite before any motion."""
        return float("inf") if self._last_motion_t is None else now - self._last_motion_t

    @property
    def track(self) -> Track | None:
        return self._track

    def add(self, reading: Reading, last_in_band_t: float | None = None) -> Track | None:
        """`last_in_band_t`: the latest range frame that showed the track band train-sized."""
        s = self._settings
        track = self._track
        if track is not None and reading.t - track.last_t > s.gap_s:
            track = None  # gone for longer than a gap between cars

        if isinstance(reading, SpeedReport):
            # The strongest object above the floor; the radar lists them strongest first.
            strong = next(
                (
                    o
                    for o in reading.objects
                    if o.magnitude >= s.min_magnitude and abs(o.mps) >= s.clutter_mps
                ),
                None,
            )
            if strong is not None:
                self._last_motion_t = reading.t
                if track is None:
                    track = Track(start_t=reading.t, last_t=reading.t, now=reading.t)
                track.last_t = reading.t
                track.speeds_mps.append(strong.mps)

        if track is not None:
            track.now = reading.t
            if last_in_band_t is not None:
                previous = track.last_in_band_t
                if previous is None or last_in_band_t - previous > s.gap_s:
                    track.in_band_since_t = last_in_band_t
                track.last_in_band_t = last_in_band_t
        self._track = track
        return track
