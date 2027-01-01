# The display and a PC's picture on it

`goggles/ui/hal.c` stands in for DJI's display library, `goggles/ui/vcodec.c` for the decoder's, `goggles/ui/panel.c` is the panel. The
goggles of `./tgemu goggles` have them, and a single program of a mod can have them on your PC (`apps/display.py`). They come from
measurements on one pair of Goggles 3, firmware 01.00.1600, on one evening.

| | As on the goggles |
|---|---|
| Rate | 100.079 Hz, one clock for all programs. A PC that sends 100 a second is a whole refresh behind after 12.6 s |
| Latch | pictures and crops count from 0.88 ms before the refresh. What comes later waits for the next one |
| Two pictures before one latch | the newer is shown. The other comes back like one that was shown: only the counters tell |
| Crop | can change at each refresh, with or without a new picture. One beyond the picture is refused |
| 3D | timing 1901: 1280x720 for each eye at 59.9 Hz. DJI's menu comes out garbled in the left eye and not at all in the right one. The timing stays when its program is killed |
| `/dev/display/plane`, `status`, `timing` | what `/proc/display` has on the goggles, ten times a second: counters, crop, who has the plane. Only as far as programs read it |
| Decoder | one buffer after the other: 2.6 ms and 0.02 ms for each Mbit/s, or as long as this PC needs. 12 output buffers in PC Display; with all of them out it waits |
| A slice missing | the picture comes back with size 0, without an error, and the next ones are wrong until a keyframe |
| A picture missing | no sign, and wrong pictures until a keyframe |
| HEVC | with all lines that are coded: 1088 for 1080 in blocks of 16 |

| Not as on the goggles | |
|---|---|
| Refresh | the picture changes at once. On the goggles the first line lights 0.14 ms after the refresh, the last one 9.7 ms later: `lit_us` in `apps/display.py` |
| Wrong pictures | ffmpeg hides damage in its own way; the real decoder's look different |
| HEVC with a slice missing | is not noticed |
| The first pushes in 3D | can fail on the goggles, nobody knows why; here they do not |
| `./tgemu dji` | has a display of its own (`dji/shim/display.c`): 60 Hz, without crop, 3D and decoder |

Settings: one line in the file `settings` of the display's folder, read when a program opens the display. In the goggles it is
`dev/display/settings` in the run's folder.

```text
hz=100.079187 latch_us=880 late=2,700 decode_us=3000 start=5700,2400
```

`start`: ms until the stand-in for DJI's UI has a picture, with the mods and without. Without them it is short, then as long again until the one
that stays. `./tgemu goggles check dark` looks at the screen while TinkerGlass is started, changed and stopped.

| Dark for | Goggles | Here |
|---|---|---|
| another version, in place | 6.1 s | 6.0 to 6.5 s |
| `tg stop` | 2.4 s, a short picture, 2.4 s | 2.2 to 2.5 s, a short picture, 2.4 s |
| `tg start` | 6.8 s | 6.0 to 6.4 s |

`late`: so many percent of the wake-ups by the refresh come so many us late, as on goggles whose four cores are busy.

## Which pictures were seen

```sh
./tgemu setup apps
./tgemu test display pcdisplay
TGEMU_PCDISPLAY=~/my-mod/bridge/out/pcdisplay_bridge_host ./tgemu test pcdisplay    # your build of the bridge (its bridge/build.sh)
```

A bridge that reports a picture as shown has handed it over; whether it was seen is another question. The pictures of `apps/clips.py`
have a number in them, and the display notes for each refresh which one was on the video plane, from its pixels (`Display.turns`). A black
picture has no number, a stale one an old one. `tests/test_apps_pcdisplay_shown.py`, on one PC:

| | PC Display 0.9.0 |
|---|---|
| 100 pictures a second for 26 s, delay of the link as in calm air | 5 to 7 % never on the panel, almost all in one half of every 12.6 s. It reports all of them as shown |
| a PC that follows the refresh by a newer bridge's reports (`--lock=7`) | under 1 % |
| a stall of 600 ms, no limit | after it the bridge's queue runs over, and it waits for the next keyframe: 0.4 s until the panel is up to date |
| the same with at most 5 pictures on their way | 20 to 40 ms |

A bridge that hands its pictures over once a refresh loses as many as long as the PC does not follow the refresh, but knows and says it. The
sources pin 0.9.0 (`[source.pcdisplay]`); `local.toml` can name a checkout of another version.

These tests run in a network of their own: on some computers a program calls every new port, and the link took it for a second PC.

On a PC that cannot decode 100 pictures a second in time the test says "too slow to judge" and is skipped. How long the decoder takes counts in every delay: `./tgemu test display` prints it.
