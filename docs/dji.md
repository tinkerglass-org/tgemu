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

Pictures of DJI's UI are DJI's: `--shot` does not write them into this repository.

## What works

| Works | Does not |
|---|---|
| DJI's home, menus and live view with its OSD | DJI's video link: the picture is the simulated camera's |
| TinkerGlass, its menu, the mods and their settings | the Analog mod's picture: Select Aircraft and its channel list open, but its radio is not here. `./tgemu run analog` has the picture |
| DJI's background services `dji_config_store`, `dji_sys`, `dji_arhome` and `dji_charger` beside the UI (`dji/services.c`, in the same sandbox; DUSS is the real framework for them and faked only for TinkerGlass's programs); a service that ends is started again | their binder peers, `dji_media_server`/MDC, the radio model, speed, heat, recording, other firmware versions |
| the real disconnected state: no flight feed answers modem state 6 (the Connection failed / Connecting banner, `IsPlayerUavConnected` false); a flight feed answers 4 (an O4 Air Unit connected). Battery 100 %, 8.43 V, 21 C, `battery_status`/`charge_state` 1 as on a healthy unit; `--fresh` seeds the owner's TinkerGlass settings (`background.conf` Stars, `themes.conf` DJI, `core.display.conf` status_icons active, sounds) | all OSD readouts beyond the feed's position, height, horizontal speed, course, distance to home and satellites (for example climb, wind and power), SD card/storage, audio volume, proximity, Real View camera |
| live flight telemetry into DJI's own OSD (`dji/feed.py` sends the CRSF frames to UDP 14550 inside the sandbox and writes `/tmp/telemetry`; when `local.toml` names `[source.homehud]` or `[source.txscreen]`, those local mods are staged into the bundle; Home HUD's own native hook calls DJI's `FlyCtrlManager` OSD and home handlers from those UDP frames; otherwise `dji/shim/telemetry.c` calls them with the same 0x43/0x44 payloads. DJI's own protobuf pushes, home point marker, height, distance and speed fields draw; the shim keeps the video downlink signal quality nonzero so DJI's speed and distance formatters do not show dashes) | DUSS replies to DJI's own FC status questions, the real flight link's OSD fields beyond the O4/Avata subset |
