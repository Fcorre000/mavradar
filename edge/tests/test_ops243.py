"""Ops243Source against a fake radar: a pseudo-terminal standing in for the OPS243-C's USB port.
The adapter opens it like /dev/ttyACM0; the test reads the commands it sent and prints what the
real radar printed on the bench (docs/RADAR_BENCH_2026-12-04.md). Also the recorder command."""

import io
import json
import logging
import os
import select
import threading
import time
from collections.abc import Callable, Iterator
from itertools import islice
from pathlib import Path
from typing import TextIO

import pytest

from mavradar_edge.radar.ops243 import SETTINGS, Ops243Source
from mavradar_edge.radar.replay import ReplaySource
from mavradar_edge.radar.source import RadarLost, RangeFrame, RangeReport, SpeedReport
from mavradar_edge.record import main as record

COMMANDS = "".join(SETTINGS).encode()
RANGE = '{"time":1588.836, "unit" : "m", "magnitude":1792, "range":0.7}'
FFT = json.dumps({"FFT": [909, 1575, 1792, 1432, 1310, 603, 217, 96] + [60] * 504})
SPEED = '{"time":1588.880, "unit" : "mps", "magnitude":31, "speed":-0.5}'


class FakeRadar:
    """Waits for the adapter's settings, then prints `lines`, one every `every` seconds. Hangs up
    (unplugged) if asked."""

    def __init__(
        self, *lines: str, unplug: bool = False, every: float = 0, cut_off: str = "62,7,1,2,4,6]}"
    ) -> None:
        self.master, self._slave = os.openpty()
        self.port = os.ttyname(self._slave)
        self.commands = b""
        self._lines = [cut_off, *lines]
        self._every = every
        self._unplug = unplug
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        while len(self.commands) < len(COMMANDS):
            self.commands += os.read(self.master, 64)
        if not self._every:
            os.write(self.master, "".join(line + "\n" for line in self._lines).encode())
        for line in self._lines if self._every else []:
            os.write(self.master, (line + "\n").encode())
            time.sleep(self._every)
        if self._unplug:
            time.sleep(0.2)
            os.close(self.master)

    def close(self) -> None:
        while self._thread.is_alive():  # still printing what the test never read: the port holds little
            if select.select([self._slave], [], [], 0.05)[0]:
                os.read(self._slave, 65536)
        for fd in (self.master, self._slave):
            try:
                os.close(fd)
            except OSError:
                pass


Radar = Callable[..., FakeRadar]


@pytest.fixture
def radar_with() -> Iterator[Radar]:
    """Makes fake radars and closes them after the test."""
    made: list[FakeRadar] = []

    def make(*lines: str, unplug: bool = False, every: float = 0) -> FakeRadar:
        made.append(FakeRadar(*lines, unplug=unplug, every=every))
        return made[-1]

    yield make
    for radar in made:
        radar.close()


def source(radar: FakeRadar, record: TextIO | None = None) -> Ops243Source:
    return Ops243Source(radar.port, silence_s=0.5, command_gap_s=0, record=record)


def test_it_sends_the_settings_in_order(radar_with: Radar) -> None:
    radar = radar_with(RANGE)

    next(source(radar).readings())

    assert radar.commands == b"OJOMoMOTOCOfoF"  # speed FFT off before range FFT on


def test_it_keeps_readings_and_skips_the_cut_off_line_replies_and_junk(
    radar_with: Radar, caplog: pytest.LogCaptureFixture
) -> None:
    radar = radar_with(
        '{"SpeedOutputFeature" : "J"}',  # a reply to OJ
        '{"FMCWSampleRateHz" 320000}',  # malformed, as the radar printed it in ??
        '"m",0.7',  # the default output, before OJ
        RANGE,
        FFT,
        "",  # the radar prints a blank line after each FFT line
        SPEED,
    )
    caplog.set_level(logging.INFO)

    readings = list(islice(source(radar).readings(), 3))

    assert [type(r) for r in readings] == [RangeReport, RangeFrame, SpeedReport]
    assert readings[1].t == 1588.836  # the FFT takes its range line's time
    assert "radar replied" in caplog.text
    assert caplog.text.count("skipped a line from the radar") == 2  # not the cut-off line, not the blank


def test_a_range_frame_with_a_number_missing_is_skipped(
    radar_with: Radar, caplog: pytest.LogCaptureFixture
) -> None:
    # It parses, but its bands don't line up with the map, which would end the node.
    damaged = FFT.replace("1575,", "", 1)
    radar = radar_with(RANGE, damaged, FFT, SPEED)

    kept = list(islice(source(radar).readings(), 3))

    assert [type(r) for r in kept] == [RangeReport, RangeFrame, SpeedReport]
    assert "511" in caplog.text


def test_a_silent_radar_is_lost(radar_with: Radar) -> None:
    radar = radar_with(RANGE)
    readings = source(radar).readings()
    next(readings)
    started = time.monotonic()

    with pytest.raises(RadarLost, match="nothing readable"):
        next(readings)
    assert 0.4 < time.monotonic() - started < 2


def test_a_radar_printing_only_what_it_cant_read_is_lost_too(radar_with: Radar) -> None:
    # A brownout reset its settings: it keeps printing its default output, which the node skips.
    radar = radar_with(*['"m",0.7'] * 40, every=0.05)  # 2 s of it
    started = time.monotonic()

    with pytest.raises(RadarLost, match="nothing readable"):
        next(source(radar).readings())
    assert time.monotonic() - started < 1.5  # while it was still printing: skipped lines aren't hearing it


def test_an_unplugged_radar_is_lost(radar_with: Radar) -> None:
    radar = radar_with(RANGE, unplug=True)
    readings = source(radar).readings()
    next(readings)

    with pytest.raises(RadarLost, match="port"):
        next(readings)


def test_a_missing_radar_is_lost(tmp_path: Path) -> None:
    with pytest.raises(RadarLost, match="can't open the radar"):
        next(Ops243Source(str(tmp_path / "ttyACM0"), silence_s=0.5).readings())


def test_range_frames_cover_the_asked_seconds(radar_with: Radar) -> None:
    frames: list[str] = []
    for i in range(6):
        frames += [f'{{"time":{100 + i * 0.1:.3f}, "unit" : "m", "magnitude":90, "range":20.5}}', FFT]
    radar = radar_with(*frames)

    assert [round(f.t, 1) for f in source(radar).range_frames(0.25)] == [100.0, 100.1, 100.2]


def test_a_recording_holds_only_the_kept_lines_and_replays_strictly(
    radar_with: Radar, tmp_path: Path
) -> None:
    radar = radar_with('{"SpeedOutputFeature" : "J"}', RANGE, '{"FMCWSampleRateHz" 320000}', FFT, SPEED)
    written = io.StringIO()

    live = list(islice(source(radar, record=written).readings(), 3))
    path = tmp_path / "walk.jsonl"
    path.write_text(written.getvalue())

    assert written.getvalue().splitlines() == [RANGE, FFT, SPEED]
    assert list(ReplaySource(path, speed=0).readings()) == live


# The recorder command


def settings(radar: FakeRadar) -> dict[str, str]:
    return {
        "MAVRADAR_NODE_ID": "node-a",
        "MAVRADAR_NODE_CROSSING_ID": "794980D",
        "MAVRADAR_NODE_RADAR_PORT": radar.port,
        "MAVRADAR_NODE_FAULT_AFTER_S": "0.5",
    }


def test_the_recorder_writes_a_file_that_replays(radar_with: Radar, tmp_path: Path) -> None:
    lines = [RANGE, FFT, SPEED, '{"time":1589.0, "unit" : "m", "magnitude":90, "range":0.7}', FFT]
    radar = radar_with('{"SpeedOutputFeature" : "J"}', *lines)
    path = tmp_path / "walk.jsonl"
    calls: list[str] = []
    printed: list[str] = []

    code = record(
        [str(path), "--seconds", "0.1"],
        settings(radar),
        out=printed.append,
        service=lambda action: calls.append(action) or True,
        command_gap_s=0,
    )

    first, *rest = path.read_text().splitlines()
    assert code == 0
    assert calls == ["stop", "start"]  # the service had the radar; it gets it back
    assert json.loads(first)["source"] == "ops243" and json.loads(first)["recordedAt"].endswith("Z")
    assert rest == lines[:4]  # up to the first reading 0.1 s in, no reply
    assert len(list(ReplaySource(path, speed=0).readings())) == 4
    assert "Saved 4 readings" in printed[-1]


def test_the_recorder_never_overwrites_a_recording(tmp_path: Path) -> None:
    path = tmp_path / "walk.jsonl"
    path.write_text("keep me\n")
    calls: list[str] = []

    code = record(
        [str(path)],
        {"MAVRADAR_NODE_ID": "a", "MAVRADAR_NODE_CROSSING_ID": "b"},
        out=lambda _: None,
        service=lambda action: calls.append(action) or True,
    )

    assert code == 2 and path.read_text() == "keep me\n" and calls == []


def test_the_recorder_keeps_what_it_had_when_the_radar_is_lost(radar_with: Radar, tmp_path: Path) -> None:
    radar = radar_with(RANGE, FFT, unplug=True)
    path = tmp_path / "walk.jsonl"
    calls: list[str] = []

    code = record(
        [str(path)],
        settings(radar),
        out=lambda _: None,
        service=lambda action: calls.append(action) or True,
        command_gap_s=0,
    )

    assert code == 1 and calls == ["stop", "start"]
    assert path.read_text().splitlines()[1:] == [RANGE, FFT]
