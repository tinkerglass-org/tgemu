# The whole firmware in a virtual machine

`./tgemu dji` runs DJI's UI alone. `./tgemu vm` starts the firmware as the goggles do: DJI's `/init` mounts the partitions and starts
DJI's services, and one of them is the UI. TinkerGlass's own `tg` then installs TinkerGlass over ADB. Needs the firmware of your
Goggles 3, version 01.00.1600. No file of DJI's is in this repository.

## Start

```sh
# Ubuntu, Debian
sudo apt install --no-install-recommends qemu-system-arm e2fsprogs adb
# Fedora
sudo dnf install qemu-system-aarch64 e2fsprogs android-tools
```

```sh
./tgemu setup vm dji              # fetches Android's compiler, 0.7 GB, and a kernel, 17 MB; dji builds TinkerGlass
./tgemu vm --copy-firmware        # goggles on USB, with ADB as root: `tg adb` of TinkerGlass gives it
./tgemu vm --check
./tgemu vm                        # prints an address: open it
```

Copying only reads, and compares the partitions with the goggles by their SHA-256. It takes 0.8 GB. The copy has what is installed in
`/vendor`, TinkerGlass too. A copy that you have: name its folder in `local.toml` (`local.example.toml`).

The first picture comes after about a minute. `tg` then installs and starts TinkerGlass, 2 more minutes; the next time it only starts it.
The VM has 768 MB of memory and four processors.

## Use

| | |
|---|---|
| Arrows, Enter, Escape | the buttons |
| `./tgemu vm --keys "SWIPE 1 DOWN OK" --shot menu.jpg` | a picture after these buttons. `SWIPE` opens DJI's menu, a number waits so many seconds |
| `./tgemu goggles tg status` | `tg` for this VM, and only for it: also `logs`, `stop`, `boot on`, `install MOD.zip` |
| `./tgemu vm --empty` | does not install or start TinkerGlass |
| `./tgemu vm --fresh` | with empty partitions for data, and `/vendor` as in the firmware |
| `console.log` in the run's folder | what the kernel, init and the services say |

`/system` is only read. `/vendor` is a copy, which `tgd` writes to as on the goggles. It and the partitions for data stay in
`work/vm/state`; the copy of the firmware does not change.

The VM has a network of its own with nothing else in it, and `tg` and `adb` run in there, without USB: they cannot reach real goggles.

## Start at power-on

```sh
./tgemu goggles tg boot on        # in a second terminal, while the VM runs
./tgemu vm --empty                # after ending the first one with Ctrl+C: this is the next power-on
```

DJI's own script then starts `tgd`, 1.5 to 2.5 minutes after power-on, and `tgd` starts the UI with the mods. On the page's log and with
`tg status` it says what it decided. Ctrl+C is a power cut. The buttons work from the page once there is a picture.

## What is not DJI's

| On the goggles | Here |
|---|---|
| Kernel | Google's for Android, 5.4. DJI's has no drivers for a virtual machine, and its own need the goggles' chip |
| What the services ask of that kernel | `vm/guest/kernel.c`, preloaded into each: System V shared memory, the physical counter, the file with the boot mode |
| Real-time priority | `dji/shim/prio.c`, preloaded into each, gives none: on the slower processors such threads leave no time for the others |
| Device files | `vm/guest/first.c` makes them, and names the drives as the goggles' partitions |
| Display, graphics memory, JPEG decoder | `dji/shim`, preloaded into the UI. The picture lies in memory that the VM shares with the PC |
| Buttons, touch pad | `vm/guest/keys.c` |
| ADB over USB | DJI's `adbd` over the VM's network, as root |
| Start of the UI | `dji/wrapper.c` lies over `/system/bin/dji_glasses` and starts it with the libraries above, for init and for `tgd` |
| SELinux, dm-verity | SELinux only reports, dm-verity is off. The memory in which `tgd` switches SELinux is a file, for `tgd` alone |

## What works

| Works | Does not |
|---|---|
| DJI's start, home and menus | the live view: there is no picture behind the OSD |
| The services that need no other chip | `dji_dsp`, `dji_sec`, `dji_media_server`, `dji_arhome`, `dji_gfsk_agent`, `dji_camera3`, `cam_logcat` and `interconnect_service` are left out (`vm/guest/tgemu.rc`): they end at missing hardware |
| TinkerGlass: `tg`, `tgd`, its start at power-on, the loader, the mods' menus | the mods' use of radio, Wi-Fi, video and sound |
| | TinkerGlass's USB mode: it is off (`tgd usb off`) |
| | battery, fan, sensors, radio, Wi-Fi, USB, sound, recording, speed, other firmware versions |
