"""The Detector end to end: each synthetic log produces exactly the CrossingEvents in blueprint 06's
table (and tests/data/README.md), and nothing for the truck, the empty track, or OmniPreSense's
real bike and walker recordings. Then the details: event fields, the clear hold, faults, OC."""

import logging
from collections.abc import Callable, Iterable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

import pytest

from mavradar_edge.contract import CrossingEvent, ReportedState
from mavradar_edge.detector.background import BackgroundMap
from mavradar_edge.detector.detector import CLASSIFIER_VERSION, Detector
from mavradar_edge.detector.settings import DetectorSettings
from mavradar_edge.radar.omnipresense import RecordingSource
from mavradar_edge.radar.replay import ReplaySource
from mavradar_edge.radar.source import (
    Distance,
    OcReport,
    RadarSource,
    RangeFrame,
    RangeReport,
    Reading,
    Speed,
    SpeedReport,
)

R = ReportedState
DATA = Path(__file__).parent / "data"
RECORDINGS = DATA / "omnipresense"
START = datetime(2026, 11, 9, 14, 0, tzinfo=UTC)
S = DetectorSettings()
MAP = BackgroundMap.from_frames(list(ReplaySource(DATA / "empty_track.jsonl", speed=0).range_frames(1e9)))


def radar_clock(t: float) -> datetime:
    return START + timedelta(seconds=t)


def detector(
    log_only: bool = True,
    background: BackgroundMap = MAP,
    start_offline: bool = False,
    time_of: Callable[[float], datetime] = radar_clock,
) -> Detector:
    return Detector(
        node_id="node-a",
        crossing_id="794980D",
        log_only=log_only,
        background=background,
        settings=S,
        time_of=time_of,
        start_offline=start_offline,
    )


def run(readings: Iterable[Reading], d: Detector | None = None) -> list[CrossingEvent]:
    d = d or detector()
    return [event for reading in readings if (event := d.on_reading(reading)) is not None]


def changes(events: list[CrossingEvent]) -> list[tuple[ReportedState, ReportedState]]:
    return [(e.from_state, e.to_state) for e in events]


def log(name: str) -> RadarSource:
    return ReplaySource(DATA / f"{name}.jsonl", speed=0)


# End to end


def test_the_passing_train() -> None:
    assert changes(run(log("train_passing").readings())) == [
        (R.CLEAR, R.APPROACHING),
        (R.APPROACHING, R.BLOCKED),
        (R.BLOCKED, R.CLEAR),
    ]


def test_the_stopping_train() -> None:
    assert changes(run(log("train_stopping").readings())) == [
        (R.CLEAR, R.APPROACHING),
        (R.APPROACHING, R.BLOCKED),
        (R.BLOCKED, R.STOPPED),
        (R.STOPPED, R.BLOCKED),  # moving again, never straight to clear
        (R.BLOCKED, R.CLEAR),
    ]


@pytest.mark.parametrize("name", ["truck", "empty_track"])
def test_no_events_for_the_truck_or_the_empty_track(name: str) -> None:
    assert run(log(name).readings()) == []


@pytest.mark.skipif(not any(RECORDINGS.glob("*.txt")), reason="run scripts/fetch_recordings.py")
@pytest.mark.parametrize("path", sorted(RECORDINGS.glob("*.txt")), ids=lambda p: p.stem)
def test_no_events_for_the_real_bikes_and_walker(path: Path) -> None:
    assert run(RecordingSource(path).readings()) == []


# Every event


@pytest.mark.parametrize("log_only", [True, False])
def test_every_event_has_a_new_id_and_the_log_only_flag_from_config(log_only: bool) -> None:
    events = run(log("train_stopping").readings(), detector(log_only))

    assert len({e.event_id for e in events}) == len(events)
    assert all(UUID(e.event_id) for e in events)
    assert all(e.log_only is log_only for e in events)
    assert all(e.node_id == "node-a" and e.crossing_id == "794980D" for e in events)
    assert all(e.classifier_version == CLASSIFIER_VERSION for e in events)


def test_every_event_is_valid_by_the_contract() -> None:
    for event in run(log("train_stopping").readings()):
        assert CrossingEvent.from_dict(event.to_dict()) == event


def test_approaching_and_blocked_carry_the_trains_speed() -> None:
    approaching, blocked, *_ = run(log("train_passing").readings())

    assert approaching.train is not None and approaching.train.speed_mps == pytest.approx(11, abs=0.5)
    assert blocked.train is not None


def test_a_clear_is_dated_when_the_train_left_not_when_it_was_confirmed() -> None:
    clear = run(log("train_passing").readings())[-1]
    readings = list(log("train_passing").readings())
    last_motion = max(r.t for r in readings if isinstance(r, SpeedReport))

    # About the 3 s gap allowance after the last car, not that plus the 10 s hold.
    after_last_motion = (clear.occurred_at - START).total_seconds() - last_motion
    assert S.gap_s <= after_last_motion < S.gap_s + 1


def test_events_have_the_same_times_on_the_nodes_clock() -> None:
    # The node's clock only knows "now", whatever radar time it's asked about.
    now = START
    d = detector(time_of=lambda t: now)
    events: list[CrossingEvent] = []
    for reading in log("train_stopping").readings():
        now = radar_clock(reading.t)
        events += run([reading], d)

    assert [e.occurred_at for e in events] == [e.occurred_at for e in run(log("train_stopping").readings())]


def test_a_lost_radar_is_dated_at_its_last_reading_on_the_nodes_clock() -> None:
    now = START
    d = detector(time_of=lambda t: now)
    d.on_reading(RangeFrame(100, MAP.bin_size_m, MAP.normal))
    now += timedelta(seconds=10)  # silence, until the radar counts as lost

    lost = d.radar_lost()

    assert lost is not None and lost.occurred_at == START


# The clear hold


TRAIN_FRAME = tuple(88.0 if i in MAP.track_bands(S) else v for i, v in enumerate(MAP.normal))


def train(t: float) -> list[Reading]:
    """One radar frame of a train crossing. The range line names only the strongest echo, here the
    mast at 8 m, as on the bench; only the range frame shows the train in the track band."""
    return [
        SpeedReport(t, (Speed(-11, 90),)),
        RangeReport(t, (Distance(8.0, 900),)),
        RangeFrame(t, MAP.bin_size_m, TRAIN_FRAME),
    ]


def train_then(gap_s: float, then: float, quiet_s: float = 30) -> list[Reading]:
    """A train present for 12 s, a gap with nothing at all, then (optionally) more train, then
    `quiet_s` of an empty crossing."""
    readings: list[Reading] = []
    t = 100.0
    while t < 112:
        readings += train(t)
        t += 0.2
    t += gap_s
    while t < 112 + gap_s + then:
        readings += train(t)
        t += 0.2
    end = t + quiet_s
    while t < end:  # then quiet: nothing moving, empty band frames
        readings.append(RangeFrame(t, MAP.bin_size_m, MAP.normal))
        t += 0.5
    return readings


def test_a_gap_between_cars_doesnt_clear() -> None:
    events = run(train_then(gap_s=6, then=5))

    assert changes(events) == [(R.CLEAR, R.APPROACHING), (R.APPROACHING, R.BLOCKED), (R.BLOCKED, R.CLEAR)]


def test_the_clear_waits_for_the_hold() -> None:
    assert changes(run(train_then(gap_s=0, then=0, quiet_s=9)))[-1] == (R.APPROACHING, R.BLOCKED)
    assert changes(run(train_then(gap_s=0, then=0, quiet_s=15)))[-1] == (R.BLOCKED, R.CLEAR)


# Road traffic: a steady line of cars is one long movement, and nothing says how far away it is


def radar(start: float, seconds: float, mps: float | None, band: tuple[float, ...] | None) -> list[Reading]:
    """Ten frames a second for `seconds`: something moving at `mps`, and what the track band shows."""
    readings: list[Reading] = []
    for i in range(round(seconds * 10)):
        t = start + i / 10
        if mps is not None:
            readings.append(SpeedReport(t, (Speed(mps, 90),)))
        if band is not None:
            readings.append(RangeFrame(t, MAP.bin_size_m, band))
    return readings


def test_a_truck_on_the_rails_in_steady_traffic_doesnt_block() -> None:
    events = run(
        radar(100, 20, 12, MAP.normal) + radar(120, 6, 12, TRAIN_FRAME) + radar(126, 60, 12, MAP.normal)
    )

    assert R.BLOCKED not in [e.to_state for e in events]


def test_traffic_after_a_train_doesnt_hold_it_blocked() -> None:
    events = run(radar(100, 60, -11, TRAIN_FRAME) + radar(160, 120, -12, MAP.normal))

    assert changes(events)[-1] == (R.BLOCKED, R.CLEAR)
    # Dated when the train left the band, not when the detector was sure.
    assert events[-1].occurred_at == START + timedelta(seconds=160)


def test_a_clear_is_never_dated_before_the_approach_it_ends() -> None:
    # The band was empty all along, long before anything approached.
    events = run(
        radar(100, 60, None, MAP.normal) + radar(160, 8, 12, MAP.normal) + radar(168, 20, None, MAP.normal)
    )

    assert changes(events) == [(R.CLEAR, R.APPROACHING), (R.APPROACHING, R.CLEAR)]
    assert events[1].occurred_at > events[0].occurred_at


def test_events_never_go_back_in_time() -> None:
    # A stopped train's band empties with no motion seen: blocked, then a clear that began earlier.
    # The server drops an event dated before the last one.
    events = run(
        radar(100, 15, -11, TRAIN_FRAME)
        + radar(115, 20, None, TRAIN_FRAME)
        + radar(135, 15, None, MAP.normal)
    )

    assert changes(events)[-2:] == [(R.STOPPED, R.BLOCKED), (R.BLOCKED, R.CLEAR)]
    times = [e.occurred_at for e in events]
    assert times == sorted(times)


def test_a_moving_train_the_band_loses_for_a_while_stays_blocked() -> None:
    # Low, empty cars: a wrong clear in front of a moving train is worse than a late one.
    events = run(
        radar(100, 30, -11, TRAIN_FRAME) + radar(130, 20, -11, MAP.normal) + radar(150, 10, -11, TRAIN_FRAME)
    )

    assert changes(events)[-1] == (R.APPROACHING, R.BLOCKED)


def test_motion_with_no_range_frames_never_clears() -> None:
    # The radar lost its range output (a reset, say): nothing shows the band is empty.
    events = run(radar(100, 30, -11, TRAIN_FRAME) + radar(130, 120, -11, None))

    assert changes(events)[-1] == (R.APPROACHING, R.BLOCKED)


# Faults


def test_silence_is_sensor_offline_and_recovery_reports_what_it_sees() -> None:
    d = detector()
    run(log("truck").readings(), d)

    offline = d.tick(200)
    assert offline is not None and (offline.from_state, offline.to_state) == (R.CLEAR, R.SENSOR_OFFLINE)
    assert d.tick(201) is None  # only once

    back = d.on_reading(RangeFrame(202, MAP.bin_size_m, MAP.normal))
    assert back is not None and (back.from_state, back.to_state) == (R.SENSOR_OFFLINE, R.CLEAR)


def test_recovery_on_a_stopped_train_reports_stopped() -> None:
    d = detector()
    d.on_reading(RangeFrame(100, MAP.bin_size_m, MAP.normal))
    d.tick(120)
    stopped_train = tuple(88.0 if i in MAP.track_bands(S) else v for i, v in enumerate(MAP.normal))

    back = d.on_reading(RangeFrame(121, MAP.bin_size_m, stopped_train))

    assert back is not None and back.to_state is R.STOPPED


def test_the_real_radar_is_sensor_offline_until_its_first_range_frame() -> None:
    d = detector(start_offline=True)
    assert d.current_status().state is R.SENSOR_OFFLINE  # what the first heartbeat says

    assert d.on_reading(SpeedReport(100, (Speed(1, 90),))) is None
    assert (
        d.on_reading(RangeReport(100.05, (Distance(8.0, 900),))) is None
    )  # a range line shows no stopped train
    back = d.on_reading(RangeFrame(100.05, MAP.bin_size_m, MAP.normal))

    assert back is not None and (back.from_state, back.to_state) == (R.SENSOR_OFFLINE, R.CLEAR)


def test_a_train_already_stopped_at_start_up_is_reported_stopped_not_clear() -> None:
    d = detector(start_offline=True)

    events = run([RangeReport(100, (Distance(8.0, 900),)), RangeFrame(100, MAP.bin_size_m, TRAIN_FRAME)], d)

    assert changes(events) == [(R.SENSOR_OFFLINE, R.STOPPED)]


def test_a_lost_radar_reports_sensor_offline_once_dated_at_the_last_reading() -> None:
    d = detector()
    run(log("truck").readings(), d)
    last = START + timedelta(seconds=max(r.t for r in log("truck").readings()))

    lost = d.radar_lost()

    assert lost is not None and (lost.from_state, lost.to_state) == (R.CLEAR, R.SENSOR_OFFLINE)
    assert lost.occurred_at == last
    assert d.radar_lost() is None


def test_no_fault_while_readings_keep_coming() -> None:
    d = detector()
    d.on_reading(RangeFrame(100, MAP.bin_size_m, MAP.normal))

    assert d.tick(109) is None


# The OC double-check


def oc(start: float, end: float, length_m: float) -> OcReport:
    seconds = end - start
    return OcReport(end, False, start, end, round(seconds * 1000), 11, 10, 120, 90, 50, 4.5, length_m, 0.1)


def test_agreeing_oc_reports_log_nothing(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING):
        run(log("train_stopping").readings())
        run(log("truck").readings())

    assert "OC disagrees" not in caplog.text


def test_a_long_oc_report_with_no_call_is_a_likely_miss(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING):
        run([RangeFrame(100, MAP.bin_size_m, MAP.normal), oc(100, 240, 1500)])

    assert "likely miss" in caplog.text


def test_a_short_oc_report_during_a_call_is_a_likely_false_alarm(caplog: pytest.LogCaptureFixture) -> None:
    readings = [r for r in log("train_passing").readings() if not isinstance(r, OcReport)]
    call_time = 125.0
    with caplog.at_level(logging.WARNING):
        run([*(r for r in readings if r.t <= call_time), oc(124, 125.5, 20)])

    assert "likely false alarm" in caplog.text


def test_the_real_radar_on_the_bench_plays_through_and_a_walker_is_never_a_train() -> None:
    # Indoors, one person walking 0.6 to 2.4 m away (docs/RADAR_BENCH_2026-12-04.md). Too cluttered
    # to tune anything with; it proves real output runs through the whole detector.
    bench = ReplaySource(DATA / "walk_2026-12-04_1601.jsonl", speed=0)
    own_map = BackgroundMap.from_frames(list(bench.range_frames(1e9)))

    assert run(bench.readings(), detector(background=own_map)) == []
