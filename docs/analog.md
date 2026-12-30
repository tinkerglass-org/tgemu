# Analog video and IQ

The Analog mod's own decoder (`analog/`) runs on a PC in three ways: as the goggles of a run, behind a made-up 5.8 GHz air
(`./tgemu run analog`), as the whole mod in emulated goggles (`./tgemu goggles analog`), or as the decoder alone over a recorded stream
(`analog.iq`).

```sh
./tgemu run analog                                  # the camera, transmitter, air and the mod's viewer
./tgemu run analog --set capture=/path/file.iqp      # a recorded receive stream instead of the air
./tgemu goggles analog /path/file.iqp               # the mod in emulated goggles: menu, channel list, viewer, performance
./tgemu goggles analog --air [--search] [--audience] # the mod's own radio path on the made-up air: tune, search, Audience
python -m analog.iq inspect /path/file.iqp          # frames, samples, seconds of air, continuity
python -m analog.iq replay /path/file.iqp           # decode as fast as the PC can: air/wall, CPU share of a core
python -m analog.iq replay FILE --budget budget.json
```

An `.iqp` file is the receive stream of the mod's `iqcap` on the goggles (`view/iq_pack.h`), frame by frame: a 16-byte
header and payload per frame, formats PHASE8, IQ44, PH8X2, IQ8X4 and IQ8_MRC4 (the four antennas combined on the radio). The
mod's own `analog_view -r FILE.iqp` already replays it; `analog/native/live.c` passes a capture to that viewer, paced at the
stream's sample rate, through the same decoder and panel path as the live picture. The image settings apply as on air.

`analog.iq replay` feeds the same decoder (`analog/native/bench.c`) with the capture and reports the wall and CPU time:
`realtime` is seconds of air per wall second, `cpu_percent` is user + system time over wall time as a share of one core. A
budget JSON has optional `realtime_min` and `cpu_max`; over either exits 1. Without `--seconds` the whole file is decoded. One capture from
goggles (1.0 s, IQ8_MRC4, 15.36 MS/s) took an x86 laptop 0.47 to 0.53 s and 0.63 to 0.74 s of CPU: 1.9 to 2.1 times real time, 141 % of a core, in
the plain C decoder. On the goggles the same code runs NEON and multithreaded, so compare this number only with another from the same PC.

## Upstream's Analog mod

`sources.toml` pins a fork of the mod. To run a commit of
[upstream's](https://github.com/tinkerglass-org/tinkerglass-mod-analog) instead, name it in `local.toml` and run
`./tgemu setup analog goggles`:

```toml
[source.analog]
url = "https://github.com/tinkerglass-org/tinkerglass-mod-analog"
commit = "aa861f961c38309f946aae69f21e63e66662eec0"   # v0.11.0
```

The build takes `patches/analog-upstream-x86.patch` when the mod has no `view/iqcap.c`. Upstream has no Audience, so
`--audience` fails there, and its viewer replays captures of one-byte phase frames only (`antennas=Best one`), not the
four-antenna streams. CI builds the fork only.

## In the emulated goggles

`./tgemu goggles` builds the Analog mod too and installs it with the others. Its settings and console pages work, the
stock Select Aircraft menu has the ANALOG row, and picking it opens the channel list. The x86 build takes the radio's
hardware out of the mod's service (`patches/analog-x86.patch`) and has `analog/native/radio_emu.c` as its `view/radio.c`: the
mod's own viewer, scanner and Audience keep their real `radio_open`, `radio_tune`, `radio_start` and `radio_next` calls,
and get frames from the made-up air (`analog/native/air.c`) instead of a Sparrow2 hook on USB. No firmware is loaded,
the DDR clock and the 2.4 GHz module are left alone, and the radio is always present.

With an `.iqp` file, `data/analog/capture.iqp` makes the service start `analog_view -r capture.iqp`, so the recording
plays through the same decoder and panel path and performance measures the mod's decoder alone. With `--air` there is
no capture: `data/analog/air` sets the air (`tx_mhz=5658` default, channel R1, plus any `--air-set KEY=VALUE` of
`air.c`), and channel changes tune the simulated receiver. A setting that `air.c` does not know is a fault. The air
takes about four cores; when it falls behind real time a note says so (`air_late` in the JSON), and the rates are too low. `--search` sends the service's `search common` command,
waits for `state=searched`, requires a hit in `scan-results.txt` and tunes back; `--audience` starts the Audience, waits
for a live NTSC tile in `audience.status`, stops it and waits for the picture again. In `--air` mode the performance
probe includes the simulated transmitter and air; use a capture for decoder-only numbers.

The command drives the menu as a user does, picks channel R1, waits for `state=viewing`, `video=1`, `sync=100`,
measures CPU, memory and picture updates while it plays, checks an optional budget file, and can write a JPEG:

```sh
./tgemu goggles analog /path/file.iqp --seconds 4 --snap playing.jpg --budget budget.json
./tgemu goggles analog --air --search --audience --seconds 4 --snap playing.jpg --json
```

Not covered: the ARM radio hook itself (its firmware load, CP offload, fast gain, trim, park and 2.4 GHz
quiet paths are not run on a PC), the recorder's picture (DJI's media service is not there), and the real goggles' CPU
load while decoding.
