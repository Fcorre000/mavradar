"""Record the real radar: python -m mavradar_edge.record FILE [--seconds N]

Writes what the node keeps from the radar, in the replay format (tests/data/README.md): a
recordedAt line, then each reading line exactly as the radar printed it. Replies to commands and
lines the node can't read are left out, so the file replays strictly (E6). Ctrl-C ends it.

Only one program can use the radar, so this stops the node's service first and starts it again
however it ends, like calibrate. About 45 MB an hour: for test recordings, not for leaving on.
A recording must carry no location: not in the file name, not in the first line.
"""

import argparse
import json
import signal
import sys
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path

from mavradar_edge.calibrate import SERVICE, exit_on_signal, systemctl
from mavradar_edge.config import ConfigError, NodeConfig
from mavradar_edge.radar.ops243 import Ops243Source
from mavradar_edge.radar.source import RadarLost


def main(
    argv: Sequence[str] | None = None,
    env: Mapping[str, str] | None = None,
    out: Callable[[str], object] = print,
    service: Callable[[str], bool] | None = None,
    command_gap_s: float = 0.1,
) -> int:
    """0: recorded (or stopped with Ctrl-C). 1: the radar was lost. 2: not set up, or the file exists."""
    parser = argparse.ArgumentParser(prog="python -m mavradar_edge.record", description=__doc__)
    parser.add_argument("file", type=Path, help="where to write the recording (.jsonl)")
    parser.add_argument("--seconds", type=float, help="stop after this long (default: until Ctrl-C)")
    args = parser.parse_args(argv)
    try:
        config = NodeConfig.from_env(env)
    except ConfigError as error:
        out(f"Not set up: {error}")
        return 2
    if args.file.exists():
        out(f"{args.file} already exists. Pick a new name; a recording is never overwritten.")
        return 2

    service = service or systemctl
    count = 0
    try:
        service("stop")  # before the radar is opened
        with args.file.open("x") as file:
            recorded_at = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
            file.write(json.dumps({"recordedAt": recorded_at, "source": "ops243"}) + "\n")
            radar = Ops243Source(
                config.radar_port,
                silence_s=config.detector.fault_after_s,
                range_bin_m=config.range_bin_m,
                record=file,
                command_gap_s=command_gap_s,
            )
            out(f"Recording to {args.file}. Ctrl-C to stop.")
            first: float | None = None
            try:
                for reading in radar.readings():  # each one is in the file before it gets here
                    count += 1
                    first = reading.t if first is None else first
                    if args.seconds is not None and reading.t - first >= args.seconds:
                        break
            except KeyboardInterrupt:
                pass
        out(f"Saved {count} readings to {args.file}.")
        return 0
    except RadarLost as error:
        out(f"Lost the radar: {error}. Kept the {count} readings before it in {args.file}.")
        return 1
    finally:
        if not service("start"):
            out(f"The node service wasn't started again. On the node, run: systemctl --user start {SERVICE}")


if __name__ == "__main__":
    signal.signal(signal.SIGHUP, exit_on_signal)  # the SSH session dropped
    signal.signal(signal.SIGTERM, exit_on_signal)
    sys.exit(main())
