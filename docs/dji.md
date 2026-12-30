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
| | speed, heat, recording, other firmware versions |
