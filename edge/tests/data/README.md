# Recorded radar logs

What `ReplaySource` (`mavradar_edge/radar/replay.py`) plays back, so the node can be built and tested with no radar. The lines are what the OPS243-C prints in **JSON mode** (`OJ`), with magnitude (`OM`, `oM`), time (`OT`), vehicle classification (`OC`) and the range FFT (`oF`) turned on. The formats below were checked on the real radar (rev D2, firmware 1.2.9) on 2026-12-04; the raw evidence is in [`docs/RADAR_BENCH_2026-12-04.md`](../../../docs/RADAR_BENCH_2026-12-04.md).

One JSON object per line ([JSON Lines](https://jsonlines.org)), in the order the radar printed them. Blank lines are skipped (the radar prints one after each FFT line). Numbers are plain JSON numbers; text numbers (`"11.20"`, as AN-010-AE shows them) are accepted too. Any field the format doesn't use is ignored, so a newer firmware adding one doesn't break the replay.

A recording holds only lines the node kept. The radar also prints replies to its own commands (`{"SpeedOutputFeature" : "J"}`), the odd malformed line (`{"FMCWSampleRateHz" 320000}`), and a cut-off line when the port opens. The live adapter skips those, and the recorder writes only what the adapter kept, so the replay can stay strict: **a line that breaks any rule stops the replay before it starts**, with the file name and line number.

## Time

`time` is the radar's clock: **seconds since it powered on** (`OT`), like `1588.836`. The replay waits `(time - previous time) / speed` before each line, so a log plays the same way any day. It may repeat but never go backwards. Two line types carry no `time` of their own:

- An **FFT** line takes the time of the last **range** line. The radar prints it right after its frame's range line; when an OC summary lands in that frame it sits between them (range, OC, FFT). An FFT line with no range line before it fails the load.
- An **OC** report uses its `end_time`. It's printed just after the object leaves, so it can trail the line before it a little; it keeps its place.

## The four line types

### Speed report (Doppler): what is moving

```json
{"time":1588.780, "unit" : "mps", "magnitude":31, "speed":-0.5}
```

Only printed while something moves. One object per line by default; with `O=n` the radar would list up to n, strongest first, as lists (untested on the real radar). `speed` is in m/s and **positive means toward the radar**; the node sits at the crossing, so that's toward the crossing. `magnitude` is the raw echo strength; it grows with size and reflectivity but shrinks with distance, so a person close by can out-echo a vehicle far away. A person at 1 to 2 m read 20 to about 150.

### Range report (FMCW): distances to whatever reflects

```json
{"time":1588.836, "unit" : "m", "magnitude":1792, "range":0.7}
```

One per radar frame, about 10 a second. Moving or not, so fixed clutter (a mast, a gate arm) shows up too, and with one object per line the strongest echo wins: on the bench a desk at 0.7 m usually beat the person. That's why the detector doesn't use range lines to see the track band (it reads the FFT); they still give each FFT line its time. The reported range is the range FFT's peak band, printed to 0.1 m. Magnitudes on the bench were about 430 to 6,000. **Speed and range are separate reports.** The radar measures them separately, so nothing says which speed goes with which distance; relating them is the detector's job.

### OC report: the radar's summary of one object

```json
{"classifier" : "object_inbound", "end_time":1588.489, "start_time":1588.294, "delta_time_msec" : 195, "max_speed_mps" : 0.85, "min_speed_mps" : 0.24, "max_magnitude" : 47, "avg_magnitude" : 34, "total_frames" : 2, "frames_per_mps" : 2.3544, "length_m" : 0.17, "speed_change_mps_per_sec" : 3.112, "object_class" : "pedestrian"}
```

Printed once the object leaves the beam (firmware 1.2.5 or newer). `delta_time_msec` is the time in view, `length_m` is max speed times that time (so overstated), and `speed_change_mps_per_sec` is (max speed - min speed) / time in view. `object_class` is the radar's own guess; it once called a quick step a `"car"`, so nothing reads it. OC is Doppler-based, so it never sees a stopped train. A long train may give **one report or several**, split at the gaps between cars; the synthetic logs have both.

### Raw range data (FFT): echo by distance band

```json
{"FFT":[909,1575,1792,1432,1310,603,217,96,55,61,145,162, ...]}
```

The range FFT (`oF`): 512 values, the raw magnitude per distance band, nearest first. One band is 0.3407 m (the radar reports it with `?z`; the setting is `MAVRADAR_NODE_RANGE_BIN_M`), so 512 bands cover about 174 m. The last few bands tick upward on every line (`...,1,2,4,6`), an artifact. Against the background map of the empty track, this is what shows a stopped train, which gives no speed reports.

The speed FFT (`OF`) prints the same `{"FFT":[...]}` with no label, so the node always sends `Of` (speed FFT off) before `oF`.

### Optional first line

```json
{"recordedAt": "2026-12-04T22:01:39Z", "source": "ops243"}
```

Written by our recorder (`python -m mavradar_edge.record`), never by the radar: when and how the log was made. Null for a synthetic log.

## The synthetic logs

Written by `scripts/make_logs.py` (seeded, so it always writes the same files). Edit the script and rerun it; don't edit the `.jsonl` files by hand. The node sits at the crossing with the rail about 20 m away (the track band, 18 to 23 m), a signal mast at 8 m and a gate arm at 14 m. Times start at 100 s, as if the radar had been on a while.

The lines have the real radar's shape: 512 bands of 0.3407 m, FFT lines after a range line with no time, plain numbers. Two things are not real yet. The echo levels (about 90 for a train) are guesses, since no train has been recorded, and the real range scale is in the thousands up close. And frames come every 2 s instead of about 10 a second, which keeps the files small.

| Log | What happens | OC reports | What E2's detector should report |
|---|---|---|---|
| `train_passing.jsonl` | Approaches from 100 m at about 25 mph, crosses for 130 s, leaves | one long one | approaching, blocked, clear |
| `train_stopping.jsonl` | Approaches, crosses, slows to a stop for 180 s (no speed reports, only range sees it), moves again, leaves | two, split at the stop | approaching, blocked, stopped, blocked, clear |
| `truck.jsonl` | A strong echo for 1.6 s on the road, then nothing | one short one | nothing |
| `empty_track.jsonl` | Background, clutter and two weak blips (birds) | one tiny one | nothing |

## The bench recording

`walk_2026-12-04_1601.jsonl` is the real OPS243-C indoors on 2026-12-04: 41 s of one person walking 0.6 to 2.4 m from it, with a desk and other clutter within 2 m. 425 range reports, 425 range frames, 93 speed reports, 12 OC reports. It was recorded with `cat`, which started mid-line, so the cut-off second line was removed by hand; everything else is as the radar printed it. Good for parsing; too cluttered to tune any threshold with. No location data. Details in [`docs/RADAR_BENCH_2026-12-04.md`](../../../docs/RADAR_BENCH_2026-12-04.md).

## OmniPreSense's sample recordings

Three bikes and a walker from [omnipresense/Radar-Datasets](https://github.com/omnipresense/Radar-Datasets), taken with an OPS243-A (Doppler only). None should ever look like a train. The dataset has no license, so the files are never committed: `uv run python -m scripts.fetch_recordings` downloads them into `omnipresense/` here (gitignored), and the tests that use them skip when they're missing.

They aren't this format: they're spreadsheet-converted plain speed reports, read by `mavradar_edge/radar/omnipresense.py`.
