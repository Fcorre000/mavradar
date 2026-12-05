# OPS243-C bench test, 2026-12-04

Handoff for E6 (SCRUM-63) and its follow-up SCRUM-76. The Jira task has the fix checklist; this file has the raw evidence behind it, so nobody has to rerun the bench test to answer a format question. Everything here was observed on the real radar unless it says "untested".

The recording it describes is `edge/tests/data/walk_2026-12-04_1601.jsonl`.

## Setup

- Radar: OmniPreSense OPS243-C-FC-RP, rev D2, firmware 1.2.9.
- Node: Pi Zero 2 W, Raspberry Pi OS Trixie, Python 3.13.5.
- Connection: the radar's micro-USB port to the Pi's middle "USB" port with an OTG cable. The Pi's own supply goes in PWR IN. The radar draws its power over the same USB cable; `vcgencmd get_throttled` stayed `0x0`.
- The radar appears as a USB CDC device: `/dev/ttyACM0`, group `dialout`. dmesg: `idVendor=058b, idProduct=0058`, `Product: IFX CDC`, `Manufacturer: Infineon`, driver `cdc_acm`. The baud rate doesn't matter over USB CDC (115200 was used).
- Pi boot config has USB gadget mode enabled (`dtoverlay=dwc2` in `config.txt`, `modules-load=dwc2,g_ether` in `cmdline.txt`) as a rescue route for SSH over USB. The port still switches to host mode with the OTG cable, and the radar enumerates normally. Leave it unless it causes trouble.
- Test space: indoors, about 7 ft (2.1 m) of clear floor, closest approach about 2 ft (0.6 m), with a desk and other clutter within 2 m of the radar.

## Talking to the radar

- Commands are two characters, sent with no newline. The radar processes them as they arrive.
- The radar does not echo input. Stray letters in the bench pastes (like `O"m",0.7`) came from miniterm's local echo (`-e`), not the radar.
- Capital letter turns an output option on, lowercase turns it off. They set state; they don't toggle. Resending one is harmless.
- Settings last until the radar loses power. Saving them to flash (`A!`) is untested. The adapter should send its full startup set every time it opens the port anyway.
- Every command gets a one-line JSON reply, mixed into the data stream:

```
{"SpeedOutputFeature" : "J"}       <- OJ
{"SpeedOutputFeature" : "M"}       <- OM
{"RangeOutputFeature" : "M"}       <- oM
{"SpeedOutputFeature" : "T"}       <- OT (it timestamps range lines too)
{"SpeedOutputFeature" : "C"}       <- OC
{"SpeedOutputFeature" : "F"}       <- OF (speed FFT on: the wrong one, see below)
{"RangeOutputFeature" : "F"}       <- oF (range FFT on)
{"UnknownCommand" : "z"}           <- a bare z
{"RangeResolution":0.3407, "RangeUnit":"m"}   <- ?z
{"SpeedResolution":0.1214, "SpeedUnit":"mps"} <- ?Z
```

The adapter has to recognize these as replies, not readings. It could also use them to confirm each startup command took.

- The reply to `Of` (speed FFT off) wasn't captured. After sending it, only range FFT lines appeared.
- `O=3` (up to three objects per line) is untested. By default every speed and range line carries one object.

## `??` output (verbatim)

```
{"Product":"OPS243-C", "rev":"D2", "features":"UART/RS232 PLL"}
{"Version":"1.2.9"}
{"Clock":567}
{"PowerMode":"Active Continuously"}
{"Power":"Max"}
{"OperationMode":"Speed and Distance Mode"}
{"FMCWSampleRateHz" 320000}
{"FMCWSampleSize":512}
{"RangeFFTScale":2, "RangeFFTSize":1024}
{"RangeResolution":0.3407, "RangeUnit":"m"}
{"RangeMagnitudeMin":20, "RangeMagnitudeMax":"No Maximum Range Magnitude"}
{"RequiredMinRange":0.000, "RequiredMaxRange":"No Maximum Range", "RangeUnit":"m"}
{"RangeUnit":"m"}
{"DopplerSampleRateHz":10000}
{"DopplerSampleSize":512}
{"SpeedFFTScale":1, "SpeedFFTSize":512}
{"SpeedResolution":0.1214, "SpeedUnit":"mps"}
{"SpeedMagnitudeMin":20, "SpeedMagnitudeMax":"No Maximum Speed Magnitude"}
{"RequiredMinSpeed":0.000, "RequiredMaxSpeed":"No Maximum Speed", "RequiredDirection":"Either", "SpeedUnit":"mps"}
{"SpeedUnit":"mps"}
```

Note `{"FMCWSampleRateHz" 320000}` is not valid JSON (no colon). The radar can print malformed lines, so the adapter must skip a line it can't parse, not crash on it.

Defaults worth knowing: units are already m/s and meters (no `UM`/`uM` needed), the magnitude floor is 20 for both speed and range, and there's no range or speed limit set.

## Line formats

Default output before `OJ` (not used, shown for recognition):

```
"m",0.7
"mps",-0.2
```

With `OJ OM oM OT OC oF` on, verbatim from the recording:

```
{"time":1588.836, "unit" : "m", "magnitude":1792, "range":0.7}
{"time":1588.780, "unit" : "mps", "magnitude":31, "speed":-0.5}
{"classifier" : "object_inbound", "end_time":1588.489, "start_time":1588.294, "delta_time_msec" : 195, "max_speed_mps" : 0.85, "min_speed_mps" : 0.24, "max_magnitude" : 47, "avg_magnitude" : 34, "total_frames" : 2, "frames_per_mps" : 2.3544, "length_m" : 0.17, "speed_change_mps_per_sec" : 3.112, "object_class" : "pedestrian"}
{"FFT":[909,1575,1792,1432,1310,603,217,96,55,61,145,162, ... 512 values ... ,2,4,6]}
```

Differences from `edge/tests/data/README.md`:

- Numbers are plain JSON numbers, not strings. The parser already accepts both.
- Spaces around some colons (`"unit" : "m"`). Valid JSON, nothing to do.
- OC uses `speed_change_mps_per_sec`, not `speed_change`. The current parser rejects it.
- OC has an extra `object_class` field (`"pedestrian"`, `"car"`). It once labeled a quick step as `"car"` at 1.46 m/s, so treat it as a hint at best.
- FFT lines have no `time`.
- A blank line follows each FFT line. The parser already skips blanks.

## Range FFT vs speed FFT

Both print as `{"FFT":[...]}`, 512 values, with nothing saying which is which. The adapter must send `Of` then `oF` so only the range FFT is on.

Range FFT (`oF`): magnitude per distance band, nearest first, band = `?z` = 0.3407 m, so 512 bins cover about 174 m. The peak bin times 0.3407 equals the preceding range line's `range`, and the peak value equals its `magnitude`. That held for 425 of 425 frames in the recording. Values are in the hundreds to thousands near the radar. The last few bins tick upward on every line (`...,1,2,4,6`); that's an edge artifact, so ignore the tail.

Speed FFT (`OF`): mostly 0 to 3 when nothing moves, peaks up to about 80 while walking. It's a Doppler spectrum: low bins are motion away from the radar, and toward-the-radar motion wraps around from the top (bins 504 to 510). Bin 7 times 0.1214 = 0.85 m/s, which matched the OC summary's `max_speed_mps` exactly. Not needed now, but if both ever got turned on, this is how to tell them apart.

## Ordering and timing

- One range line per radar frame. Frames are about 0.068 s apart with no FFT output, and about 0.097 s with `oF` on (the extra output slows the frame rate).
- Each range FFT line follows its frame's range line. When an OC summary is printed in that frame, it lands between them (range, OC, FFT; 12 of 425 frames). So "stamp the FFT with the time of the last range line" is the rule, not "the last timed line".
- Speed lines only appear while something moves, about 0.04 s after the frame's range line.
- `time` is seconds since the radar powered on, and it never went backwards.
- An OC line prints just after the object leaves the beam, so its `end_time` trails the line before it a little (the README already allows this).

## Magnitudes (indoors, one person, 0.6 to 2.4 m)

- Speed lines: 20 to about 150.
- Range lines: about 430 to 6,000. A static reflector at 0.68 m (bin 2, the desk area) read 1,500 to 5,800 and was usually the strongest return. The walker only won the range line when close.
- The synthetic logs use about 90 for everything, so they don't resemble real scales.
- `MAVRADAR_NODE_MIN_MAGNITUDE=40` applies to speed lines only (`detector/track.py`); since E6 the detector takes the track band from the range FFT, not from range lines. Its scale is plausible, but no threshold should be tuned from indoor data.

## Data rate

The 41 s recording is 492 KB, about 12 KB/s or about 45 MB an hour with `oF` on. That's fine for test recordings. A node recording continuously would need rotation or recording only around events.

## The recording

`walk_2026-12-04_1601.jsonl` (492 KB, 41 s, recorded 2026-12-04T22:01:39Z), in `edge/tests/data/`. It has no location data.

How it was made (radar already configured in miniterm, then miniterm closed):

```
f=~/recordings/walk_$(date +%F_%H%M).jsonl
echo "{\"recordedAt\": \"$(date -u +%FT%TZ)\", \"source\": \"ops243\"}" > "$f"
stty -F /dev/ttyACM0 raw -echo
cat /dev/ttyACM0 | tee -a "$f"
```

Test sequence:

1. About 5 s standing off to the side.
2. Walked away from the radar and back, twice, between about 0.6 and 2.1 m.
3. Stood still in front of it, then stepped out.

Contents:

- Line 1 is the recorder's metadata line.
- Line 2 was a broken fragment. `cat` started in the middle of an FFT line. The recorder and the adapter should both discard everything up to the first newline after opening the port. The copy in the repo has that line removed; nothing else was changed.
- After that: 425 range lines, 425 range FFT lines, 93 speed lines, 12 OC lines. No command replies.

With three fixes applied to a copy (rename the OC field, stamp FFT lines with the last range time, drop line 2), the file loads in `ReplaySource(..., range_bin_m=0.3407)`: 425 RangeReport, 425 RangeFrame, 93 SpeedReport, 12 OcReport.

Sanity check of detection: using the median of all frames as the background, the bin that changed most moved between about 0.7 and 2.4 m during the walks, matching the walk distances. It's noisy, because the clutter within 2 m is as strong as a person. Use this file to test parsing, not to tune the detector.

## Still unknown

- `O=3` behavior and line format with several objects.
- `A!` (save settings to flash), and what the radar prints on power-up.
- Real magnitudes and FFT shape for a vehicle or train at 15 to 60 m. That needs an outdoor recording.
- Whether turning on both `OF` and `oF` gives two FFT lines per frame or replaces one with the other. During the bench test, `oF` after `OF` left one FFT line per frame. Avoid the question by always sending `Of`.
- Whether a Pi Zero 2 W keeps up with continuous `oF` output plus detection. The rate is modest (about 12 KB/s), so it probably does, but it hasn't been measured.
