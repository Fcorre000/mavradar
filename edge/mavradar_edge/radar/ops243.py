"""Ops243Source: the real OmniPreSense OPS243-C over USB (E6). What the bench test found is in
docs/RADAR_BENCH_2026-12-04.md; the line formats are in tests/data/README.md.

On the Pi the radar is a USB serial device, /dev/ttyACM0 (group dialout). Standard library only,
like the rest of the node: raw mode on the port, and the baud rate doesn't matter over USB.

Every time the port opens, the radar gets the full set of settings: they last only until it loses
power. Then the adapter reads lines, keeps the readings, and skips the rest: replies to its
commands, the odd malformed line, and the cut-off line it opened in the middle of. Nothing it
skips counts as hearing from the radar, so a radar that reset itself and went back to its default
output looks silent, and silent for `silence_s` is RadarLost (exit 1, restart, settings again).
"""

import contextlib
import logging
import os
import select
import time
import tty
from collections.abc import Callable, Generator, Iterator
from typing import TextIO

from mavradar_edge.config import NodeConfig
from mavradar_edge.radar.replay import LineReader, LogFormatError, NotAReading, ReplaySource
from mavradar_edge.radar.source import (
    OPS243_RANGE_BANDS,
    OPS243_RANGE_BIN_M,
    RadarLost,
    RadarSource,
    RangeFrame,
    Reading,
)

logger = logging.getLogger(__name__)

# JSON mode, magnitudes on speed and range, timestamps, OC summaries, speed FFT off, range FFT on.
# Of before oF: both FFTs print as {"FFT": [...]} with nothing saying which.
SETTINGS = ("OJ", "OM", "oM", "OT", "OC", "Of", "oF")


class Ops243Source:
    def __init__(
        self,
        port: str,
        *,
        silence_s: float,
        range_bin_m: float = OPS243_RANGE_BIN_M,
        record: TextIO | None = None,
        command_gap_s: float = 0.1,
        sleep: Callable[[float], object] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """`record`: where to write each kept line exactly as printed (the recorder). Replies and
        skipped lines never reach it, so a recording replays strictly."""
        self._port = port
        self._silence_s = silence_s
        self._range_bin_m = range_bin_m
        self._record = record
        self._command_gap_s = command_gap_s
        self._sleep = sleep
        self._clock = clock

    def readings(self) -> Generator[Reading, None, None]:
        try:
            fd = os.open(self._port, os.O_RDWR | os.O_NOCTTY)
        except OSError as error:
            raise RadarLost(f"can't open the radar at {self._port}: {error.strerror}") from None
        try:
            tty.setraw(fd)  # bytes as the radar sends them: no echo, no line editing
            for command in SETTINGS:
                os.write(fd, command.encode())  # two characters, no newline
                self._sleep(self._command_gap_s)
            yield from self._read(fd)
        finally:
            os.close(fd)

    def range_frames(self, seconds: float) -> Iterator[RangeFrame]:
        """The next `seconds` of range frames, by the radar's clock (calibration)."""
        end: float | None = None
        with contextlib.closing(self.readings()) as readings:
            for reading in readings:
                if isinstance(reading, RangeFrame):
                    end = reading.t + seconds if end is None else end
                    if reading.t >= end:
                        return
                    yield reading

    def _read(self, fd: int) -> Generator[Reading, None, None]:
        lines = LineReader(self._range_bin_m)
        pending = b""
        cut_off = True  # whatever comes before the first newline started before we opened
        heard = self._clock()
        while True:
            left = self._silence_s - (self._clock() - heard)
            if left <= 0:
                raise RadarLost(f"nothing readable from the radar for {self._silence_s:g} s")
            if not select.select([fd], [], [], left)[0]:
                continue
            try:
                chunk = os.read(fd, 4096)
            except OSError as error:  # EIO when it's unplugged
                raise RadarLost(f"the radar's port failed: {error.strerror}") from None
            if not chunk:
                raise RadarLost("the radar's port closed")
            *complete, pending = (pending + chunk).split(b"\n")
            for raw in complete:
                if cut_off:
                    cut_off = False
                    continue
                text = raw.decode("utf-8", errors="replace").strip()
                if not text:
                    continue
                try:
                    reading = lines.read(text, "radar")
                except NotAReading:
                    logger.info("radar replied: %s", text[:120])
                    continue
                except LogFormatError as error:
                    logger.warning("skipped a line from the radar: %s (%s)", text[:120], error)
                    continue
                if isinstance(reading, RangeFrame) and len(reading.bins) != OPS243_RANGE_BANDS:
                    # It parses, but its bands don't line up with the map, which would end the node.
                    logger.warning(
                        "skipped a range frame with %d bands, not %d", len(reading.bins), OPS243_RANGE_BANDS
                    )
                    continue
                if self._record is not None:
                    self._record.write(text + "\n")
                heard = self._clock()
                yield reading


def source_for(config: NodeConfig) -> RadarSource:
    """A replay of the log when MAVRADAR_NODE_REPLAY_LOG is set, otherwise the real radar."""
    if config.replay_log is not None:
        return ReplaySource(config.replay_log, speed=config.replay_speed, range_bin_m=config.range_bin_m)
    return Ops243Source(
        config.radar_port, silence_s=config.detector.fault_after_s, range_bin_m=config.range_bin_m
    )
