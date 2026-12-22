"""The track builder and the rule-based classifier: each rule alone, then every synthetic log and
OmniPreSense's real bike and walker recordings run through them."""

from pathlib import Path

import pytest

from mavradar_edge.detector.background import BackgroundMap, BandWatcher
from mavradar_edge.detector.classifier import RuleBasedClassifier, Verdict, oc_says_train
from mavradar_edge.detector.settings import DetectorSettings
from mavradar_edge.detector.track import Track, TrackBuilder
from mavradar_edge.radar.omnipresense import RecordingSource
from mavradar_edge.radar.replay import ReplaySource
from mavradar_edge.radar.source import Distance, OcReport, RadarSource, RangeReport, Speed, SpeedReport

S = DetectorSettings()
V = Verdict
DATA = Path(__file__).parent / "data"
RECORDINGS = DATA / "omnipresense"


def speed(t: float, mps: float = 11.0, magnitude: float = 90.0) -> SpeedReport:
    return SpeedReport(t, (Speed(mps, magnitude),))


def build(*readings: SpeedReport | RangeReport, band_at: float | None = None) -> Track | None:
    """`band_at`: when a range frame showed the track band train-sized (the BandWatcher decides
    that against the map; test_background.py covers it)."""
    builder = TrackBuilder(S)
    track = None
    for reading in readings:
        track = builder.add(reading, band_at if band_at is not None and band_at <= reading.t else None)
    return track


def verdict(*readings: SpeedReport, band: tuple[float, float] | None = None) -> Verdict:
    """`band`: from when to when range frames showed the track band train-sized."""
    # Moving-train rules only; the background map and stopped are in test_background.py.
    builder = TrackBuilder(S)
    track = None
    for reading in readings:
        track = builder.add(reading, min(reading.t, band[1]) if band and reading.t >= band[0] else None)
    return RuleBasedClassifier(S).classify(track, occupied=False, still_s=0.0)


def steady(seconds: float, mps: float = 11.0, every: float = 0.2) -> list[SpeedReport]:
    return [speed(i * every, mps) for i in range(int(seconds / every) + 1)]


# The track


def test_weak_echoes_never_start_a_track() -> None:
    assert build(speed(0, magnitude=25), speed(0.2, magnitude=30)) is None  # birds


def test_a_gap_between_cars_keeps_the_track() -> None:
    track = build(speed(0), speed(2.5), speed(5.0))  # 2.5 s gaps, under the 3 s limit

    assert track is not None and track.duration_s == 5.0


def test_a_longer_gap_ends_it() -> None:
    track = build(speed(0), speed(1), speed(5))  # 4 s gap

    assert track is not None and track.start_t == 5


def test_the_speed_is_the_recent_one_however_long_the_track() -> None:
    # Steady traffic can be one track for an hour, and every reading takes this median.
    track = build(*steady(600, mps=1.3, every=0.1), *(speed(600 + i / 10) for i in range(1, 101)))

    assert track is not None and track.duration_s == 610
    assert track.median_speed_mps == 11
    assert len(track.speeds_mps) == 100


def test_the_strongest_object_above_the_floor_counts() -> None:
    builder = TrackBuilder(S)
    track = builder.add(SpeedReport(0, (Speed(1.3, 300.0), Speed(11.0, 90.0))))

    assert track is not None and list(track.speeds_mps) == [1.3]  # strongest first, as the radar lists them


def test_in_band_comes_from_the_range_frames_not_the_range_reports() -> None:
    # A range report listing something strong at 20.5 m doesn't count: only the strongest echo
    # makes the line, so the reports can't be trusted to show the train (E6 bench test).
    strong_at_the_rail = RangeReport(0.1, (Distance(20.5, 900.0),))
    no_frame = build(speed(0), strong_at_the_rail)
    framed = build(speed(0), speed(0.1), band_at=0.1)

    assert no_frame is not None and not no_frame.in_band(S.band_window_s)
    assert framed is not None and framed.in_band(S.band_window_s)


def test_one_dropped_band_reading_doesnt_lose_the_train() -> None:
    track = build(*steady(4), band_at=0)  # last in band at 0 s, now 4 s: inside the 5 s window

    assert track is not None and track.in_band(S.band_window_s)
    gone = build(*steady(6), band_at=0)  # 6 s since: past the window
    assert gone is not None and not gone.in_band(S.band_window_s)


# The rules


def test_present_needs_ten_seconds_in_the_band_at_train_speed() -> None:
    assert verdict(*steady(15), band=(4, 15)) is V.TRAIN_PRESENT


def test_a_longer_gap_in_the_band_starts_the_count_again() -> None:
    def in_band_s(*frames: float) -> float:
        """Steady movement for 11 s, with the band train-sized in range frames at these times."""
        builder = TrackBuilder(S)
        track = None
        for reading in steady(11):
            track = builder.add(reading, max((f for f in frames if f <= reading.t), default=None))
        return track.in_band_s if track else 0.0

    assert in_band_s(0, 2.5, 5, 7.5, 10) == 10  # 2.5 s apart: the gaps between a train's cars
    assert in_band_s(0, 2.5, 5, 9, 11) == 2  # 4 s with nothing in the band: something else came


@pytest.mark.parametrize(
    ("readings", "band"),
    [
        (steady(9), (0, 9)),  # too short: a truck
        (steady(38), (30, 38)),  # a truck in steady traffic: long movement, short in the band
        (steady(15, mps=1.3), (0, 15)),  # too slow: a walker
        (steady(15, mps=-11), None),  # never in the band, never toward
    ],
    ids=["too short", "a truck in traffic", "too slow", "off the track"],
)
def test_present_fails_if_any_one_is_missing(
    readings: list[SpeedReport], band: tuple[float, float] | None
) -> None:
    assert verdict(*readings, band=band) is not V.TRAIN_PRESENT


def test_strength_alone_never_makes_a_train() -> None:
    loud = [SpeedReport(i * 0.2, (Speed(0.5, 900.0),)) for i in range(60)]  # 12 s, very strong, slow

    assert verdict(*loud, band=(0, 12)) is V.NOT_A_TRAIN


def test_approaching_needs_duration_speed_and_toward() -> None:
    assert verdict(*steady(4)) is V.TRAIN_APPROACHING
    assert verdict(*steady(3)) is V.NOT_A_TRAIN
    assert verdict(*steady(4, mps=-11)) is V.NOT_A_TRAIN  # moving away


def test_a_train_reaching_the_crossing_stays_approaching_until_confirmed() -> None:
    # At the crossing it moves across, not toward the radar, but it is in the band.
    assert (
        verdict(*steady(4), *(speed(4 + i * 0.2, -11) for i in range(1, 15)), band=(4, 7))
        is V.TRAIN_APPROACHING
    )


# The OC double-check


def oc(seconds: float, length_m: float) -> OcReport:
    return OcReport(0, False, 0, seconds, round(seconds * 1000), 11, 10, 120, 90, 50, 4.5, length_m, 0.1)


def test_oc_says_train_only_when_long_in_view_and_long() -> None:
    assert oc_says_train(oc(138, 1559), S)
    assert not oc_says_train(oc(1.6, 21), S)  # a truck
    assert not oc_says_train(oc(60, 50), S)  # slow and short: something lingering, not a train


# Every log and recording through track and classifier


EMPTY = BackgroundMap.from_frames(list(ReplaySource(DATA / "empty_track.jsonl", speed=0).range_frames(1e9)))


def verdicts(source: RadarSource) -> list[Verdict]:
    builder, watcher, classifier = TrackBuilder(S), BandWatcher(EMPTY, S), RuleBasedClassifier(S)
    seen: list[Verdict] = []
    for reading in source.readings():
        watcher.add(reading)
        track = builder.add(reading, watcher.last_occupied_t)
        v = classifier.classify(track, occupied=False, still_s=builder.still_s(reading.t))
        if not seen or seen[-1] is not v:
            seen.append(v)
    return seen


def oc_results(name: str) -> list[bool]:
    source = ReplaySource(DATA / f"{name}.jsonl", speed=0)
    return [oc_says_train(r, S) for r in source.readings() if isinstance(r, OcReport)]


def test_the_passing_train_approaches_then_is_present_with_no_flicker() -> None:
    seen = verdicts(ReplaySource(DATA / "train_passing.jsonl", speed=0))

    assert seen == [V.NOT_A_TRAIN, V.TRAIN_APPROACHING, V.TRAIN_PRESENT, V.NOT_A_TRAIN]
    assert oc_results("train_passing") == [True]


def test_the_stopping_train_is_present_before_and_after_its_stop() -> None:
    # While stopped there are no speed reports, so the track ends; group 3's map takes over there.
    seen = verdicts(ReplaySource(DATA / "train_stopping.jsonl", speed=0))

    assert seen.count(V.TRAIN_PRESENT) == 2
    assert oc_results("train_stopping") == [True, True]  # one train, two OC reports


@pytest.mark.parametrize("name", ["truck", "empty_track"])
def test_no_train_in_the_truck_or_the_empty_track(name: str) -> None:
    assert verdicts(ReplaySource(DATA / f"{name}.jsonl", speed=0)) == [V.NOT_A_TRAIN]
    assert not any(oc_results(name))


@pytest.mark.skipif(not any(RECORDINGS.glob("*.txt")), reason="run scripts/fetch_recordings.py")
@pytest.mark.parametrize(
    "name",
    [
        "Bike_Inbound_231107_1254",
        "Bike_Inbound_231107_1307",
        "Bike_Outbound_231107_1304",
        "Walker_Outbound_231107_1252",
    ],
)
def test_no_train_in_the_real_bike_and_walker_recordings(name: str) -> None:
    assert verdicts(RecordingSource(RECORDINGS / f"{name}.txt")) == [V.NOT_A_TRAIN]
