# DJI's own menus

DJI's UI in qemu, with TinkerGlass and its mods in it. Needs the firmware of your Goggles 3, version 01.00.1600. No file of DJI's is in this
repository.

## Start

```sh
# Ubuntu, Debian
sudo apt install --no-install-recommends bubblewrap qemu-user-static adb
# Fedora
sudo dnf install bubblewrap qemu-user-static-aarch64 android-tools
```

On Fedora the package registers qemu without the flag `P`. TinkerGlass's loader then sees another program name and loads no mods:
`/proc/sys/fs/binfmt_misc/qemu-aarch64*` has to say `flags: PF`.

```sh
./tgemu setup dji                 # fetches Android's compiler, 0.7 GB
./tgemu dji --copy-firmware       # goggles on USB, with ADB as root: `tg adb` of TinkerGlass gives it
./tgemu dji --check
./tgemu dji                       # prints an address: open it
```

Copying only reads, then compares every file with the goggles. A copy that you have: name its folder in `local.toml` (`local.example.toml`).

## Use

| | |
|---|---|
| Arrows, Enter, Escape | the buttons |
| `./tgemu dji --keys "SWIPE 1 DOWN OK" --shot menu.jpg` | a picture after these buttons. `SWIPE` opens DJI's menu, a number waits so many seconds |
| `./tgemu dji --aircraft avata2` | another drone: `o4-pro`, `o4`, `o3`, `avata`, `avata2`, `avata360`, `neo`, `neo2`, `air3`, `mini4-pro` |
| `./tgemu dji --flight RUN` | a stored run behind the live view. One that is in the air is taken by itself |
| `./tgemu dji --fresh` | forget all settings |
| `./tgemu dji --state NAME` | settings and mods of its own, so that another one can run beside it; a name, or a folder |
| `./tgemu dji --platform CHECKOUT` | TinkerGlass from a checkout as it lies there, built again when a file of it changed |

For the one that runs (the newest, if there are more), from a second terminal:

| | |
|---|---|
| `./tgemu goggles tg status` | TinkerGlass's own `tg`: config, logs, `ui` |
| `./tgemu goggles mod FOLDER` | builds a mod and installs it |
| `./tgemu goggles key --hold 0.4 UP` | [buttons](goggles.md), as Linux's input devices act, `EVIOCGRAB` included |
| `./tgemu goggles head swing 15 2` | the head turns; also `YAW PITCH ROLL`, or a file with `seconds yaw pitch roll` in each line |
| `./tgemu goggles drone armed` | `connected`, `armed` or `gone`, while the UI runs |
| `./tgemu goggles wear off` | taken off the face; `on` |

The head sends 100 attitudes a second, each stamped with its moment. The wear sensor's two values are made up: they lie far on both
sides of the limits of DJI's UI, which reads them as it does on the goggles.

Pictures of DJI's UI are DJI's: `--shot` does not write them into this repository.

## What works

| Works | Does not |
|---|---|
| DJI's home, menus and live view with its OSD | DJI's video link: the picture is the simulated camera's |
| TinkerGlass, its menu, the mods and their settings | the Analog mod's picture: Select Aircraft and its channel list open, but its radio is not here. `./tgemu run analog` has the picture |
| DJI's services `dji_config_store`, `dji_sys`, `dji_arhome` and `dji_charger`; one that ends is started again (`dji/services.c`) | their binder peers, `dji_media_server`/MDC, the radio model, heat, recording, other firmware versions |
| the connection: without a flight the UI says that no aircraft is connected, with one that an O4 Air Unit is | DUSS replies to DJI's own questions about the flight controller's status |
| a flight in DJI's OSD: position, height, horizontal speed, course, home point, distance to home, satellites | the other OSD readouts, such as climb, wind and power |
| the battery, always at 100 %, 8.43 V and 21 C | SD card, audio volume, proximity, Real View camera |

DJI's services use DJI's DUSS library; for the UI and TinkerGlass's programs `dji/shim/mcu.c` stands in for it. A sandbox without settings starts
with TinkerGlass's Stars background, DJI palette, active status icons and tick sound.

`dji/feed.py` sends a flight's CRSF frames to UDP port 14550 in the sandbox and writes their values to `/tmp/telemetry`, from which
`dji/shim/telemetry.c` calls the UI's own OSD and home handlers. `[source.homehud]` and `[source.txscreen]` in `local.toml` add Home HUD and
Radio Screen to the bundle. With Home HUD installed its own hook calls those handlers. In both cases the shim holds the video link's signal
quality above 0: at 0 DJI's speed and distance readouts show dashes.
