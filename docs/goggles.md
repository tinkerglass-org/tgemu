# The goggles

```sh
./tgemu goggles                       # power on, install TinkerGlass with its mods, show them on a page
./tgemu goggles --empty               # as from DJI
```

In a second terminal, for the goggles that run:

```sh
./tgemu goggles tg status             # TinkerGlass's own `tg`
./tgemu goggles key OK DOWN           # buttons, each down for 0.15 s
./tgemu goggles key --hold 1.2 UP
./tgemu goggles snap screen.jpg
./tgemu goggles sound buzzer.wav
```

On the page: arrows, Enter (OK) and Escape (Back). "Web app" opens TinkerGlass's installer against these goggles. "Pull battery" ends everything at once.

| | |
|---|---|
| Runs | TinkerGlass (launcher, console, hub) and its mods, compiled for a PC from the same sources |
| Imitated | DJI's UI, start-up, screen, buttons, head sensor, flash |
| Changed | the few lines in `patches/goggles-x86.patch` and `patches/analog-x86.patch` |
| Not there | DJI's video link; the Analog mod's radio is a recording or the made-up 5.8 GHz air (`./tgemu goggles analog FILE.iqp`, `--air`) |

The buttons act as Linux's input devices do, here and with [DJI's own UI](dji.md): a program that takes them with `EVIOCGRAB` is the only one that
hears them, a release included, and what a program writes into a device reaches its readers. A UI that saw a press and not its release
takes the key for down and loses the next press of it. `./tgemu goggles check fx_push` shows both. How long a finger stays on a button is
not measured: 0.15 s is made up, and longer than a mod's popup takes to open.

The head turns with `./tgemu goggles head` ([DJI's own UI](dji.md) has the table): 100 attitudes a second, each with the angles and the
stamp of its moment. `./tgemu goggles drone armed` tells them of a drone.

What the display and the decoder do as the real ones, and settings for them: [display.md](display.md).

## Another TinkerGlass

```toml
[source.platform]                     # in local.toml, then ./tgemu setup
path = "~/src/tinkerglass"
commit = "main"
```

The pinned one has Network as a mod, and most mods in its tree and its `stack.json`. One with Network in its core (`device/core/network`) has
no mods: it gets those that `sources.toml` names. For such a one `setup` also builds upstream's from before the move, and
`./tgemu goggles check network_moves` updates from that: a hotspot with a password, a phone on it, Screen Cast 0.8.0, and the rollback.
`./tgemu test` skips the web app and Screen Cast as a plain program there: both tests are written for the pinned one's.

## `tg` by USB

`tg` reaches these goggles by adb, as ever. A case can put them on USB for it (`by_usb` in `goggles/tg.py`), with other devices in adb's list:
`goggles/usb.mjs` takes the place of the npm package `usb`. It needs `registerHooks`, so Node 22.15 or newer, of 23 at least 23.5;
`./tgemu setup` brings its own. As measured on the goggles, the device stays when the mods end, and only the link drops. `./tgemu goggles check over_usb`: an update, or a start, that ends the mods while adb lists a phone too. Before
tinkerglass#405 `tg` ends there with "several ADB devices" and leaves the mods off; with it they come back, as on the goggles.

## Performance

```sh
./tgemu goggles perf                  # CPU, memory and picture updates of every process, for 8 s
./tgemu goggles perf --open network --seconds 15
./tgemu goggles perf --save base.json --budget budget.json   # exit code 1 over budget
./tgemu goggles validate FOLDER --budget budget.json         # build, install, settings, page, perf, stop/start
./tgemu goggles analog FILE.iqp --seconds 4 --snap out.jpg    # Analog mod menu, channel list and viewer on a recording
./tgemu goggles analog --air --search --audience               # the Analog mod's radio path on the made-up air
```

`perf` samples the processes of one emulated pair of goggles from outside and groups them by the mod or platform part. It
reports CPU time as a share of one core, the most memory, threads and open files that a part's processes had together (shared
memory counts in each), the picture updates a second, and the time from a button to the next picture, which says nothing while the
picture moves by itself. The same `dd | sha256sum` benchmark on the emulated goggles and on a real Goggles 3
(0.26 s of CPU time, firmware 01.00.1600, 2026-12-30) turns the computer's CPU time into an estimate of the goggles' seconds
(`goggles_cpu_scale`). The budget JSON can limit `cpu_percent` (of the goggles, by that estimate), `rss_kb`, `updates_per_s`
(at least), `key_ms` (at most), and per part under `parts` (`required`: false when a mod need not run). A limit on something that was
not measured, or that has another name, fails too.

Limits: the estimate is one CPU-bound integer benchmark, not each mod's NEON code; an x86 PC's cache, memory and scheduling
are its own. Analog's `--air` mode also counts the simulated transmitter and air in its CPU; a capture replay measures the
decoder alone. The emulator does not model heat or battery life, and the memory limit is not the goggles' 450 MB unless
a case sets it (see `goggles/cases.py`).

## Faults

```sh
./tgemu goggles check                 # all: crashes, hangs, full disks, 200 power cuts
./tgemu goggles check hang_init cut.update@17
./tgemu goggles check --short         # ten of them, as in ./tgemu test
```

`ok`, `known` (TinkerGlass has this fault already) or `FAULT`. The number after `@` makes it the same again. The log is in `work/runs/`.

The flash follows ext4's documentation: files that were not synced can be empty after a power cut. It has no torn sectors.
