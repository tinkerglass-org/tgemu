# The goggles

```sh
./tgemu goggles                       # power on, install TinkerGlass with its mods, show them on a page
./tgemu goggles --empty               # as from DJI
```

In a second terminal, for the goggles that run:

```sh
./tgemu goggles tg status             # TinkerGlass's own `tg`
./tgemu goggles key OK DOWN           # buttons
./tgemu goggles snap screen.jpg
./tgemu goggles sound buzzer.wav
```

On the page: arrows, Enter (OK) and Escape (Back). "Web app" opens TinkerGlass's installer against these goggles. "Pull battery" ends everything at once.

| | |
|---|---|
| Runs | TinkerGlass (launcher, console, hub) and its mods, compiled for a PC from the same sources |
| Imitated | DJI's UI, start-up, screen, buttons, head sensor, flash |
| Changed | the few lines in `patches/goggles-x86.patch` |
| Not there | the Analog mod's picture (try `./tgemu run analog`), DJI's video link |

## Faults

```sh
./tgemu goggles check                 # all: crashes, hangs, full disks, 200 power cuts
./tgemu goggles check hang_init cut.update@17
./tgemu goggles check --short         # ten of them, as in ./tgemu test
```

`ok`, `known` (TinkerGlass has this fault already) or `FAULT`. The number after `@` makes it the same again. The log is in `work/runs/`.

The flash follows ext4's documentation: files that were not synced can be empty after a power cut. It has no torn sectors.
