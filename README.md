# tgemu

Runs the software of an FPV drone, a RadioMaster TX15 and DJI Goggles 3 on a Linux PC, without the hardware. For testing goggles mods and radio links.

![How each device is simulated: what runs, and what is imitated](docs/diagrams/devices.svg)

The three are connected as in the air: the pilot moves the TX15's sticks, ELRS carries them to Betaflight, telemetry comes back to the radio, and
from the ELRS transmitter over Wi-Fi to the goggles (CRSF on UDP 14550, as an ELRS backpack sends it).

## Start

A Linux PC (x86-64), Python 3.12 or newer, about 5 GB of disk. `setup` takes 5 to 30 minutes.

```sh
# Ubuntu 24.04, Debian 13
sudo apt install --no-install-recommends python3 ca-certificates git gcc make patch xz-utils libc6-dev libjpeg-dev clang lld llvm binutils bash busybox iproute2 util-linux dnsmasq-base curl
sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0   # Ubuntu only, until the next restart
# Fedora
sudo dnf install python3 ca-certificates git gcc make patch xz glibc-devel libjpeg-turbo-devel clang lld llvm binutils bash busybox iproute iproute-tc util-linux dnsmasq curl
```

```sh
git clone https://github.com/tinkerglass-org/tgemu && cd tgemu
./tgemu setup      # fetches the sources in sources.toml and builds them into work/. Goes on where it stopped
./tgemu run        # prints the address of the page
```

The page has the three screens, the keys of radio and goggles, a power button for each program, and scissors for each link. The drone takes off
after about 40 s. In VS Code: "Reopen in Container". macOS and Windows: a Linux virtual machine.

## Commands

| | |
|---|---|
| `./tgemu run` | all three |
| `./tgemu drone` | the drone. Radio and goggles are stand-ins |
| `./tgemu radio` | the radio with its ELRS transmitter. The drone is a stand-in that sends telemetry |
| `./tgemu goggles` | the goggles: buttons, mods, log, `tg`, `perf`, `validate`, `analog` |
| `./tgemu dji` | the goggles with [DJI's own menus](docs/dji.md) |
| `./tgemu vm` | the goggles' [whole firmware in a virtual machine](docs/vm.md) |
| `./tgemu run flight --set distance=2000` | ELRS over 2 km |
| `./tgemu run flight --set wifi_signal=-85 --set wifi_busy=50 --set 'wifi_bursts=[0.5,300]'` | bad Wi-Fi: -85 dBm, half of the air taken, 0.5 bursts of 300 ms a second |
| `./tgemu run flight --set wifi_stalls=bad` | Wi-Fi that stands still again and again and loses nothing ([docs/wifi.md](docs/wifi.md)) |
| `./tgemu scenarios` | other combinations: a blackbox log flown again, analog video |
| `./tgemu page` | stored runs, or two in one picture |
| `./tgemu check flight` | cuts each link in turn and looks whether it shows there, and only there |
| `./tgemu test` | every test |

## Limits

| | |
|---|---|
| Speed, heat, battery life | not simulated: the programs run at the speed of the PC |
| Radio range | from TXSIM's model of loss by distance and power. Not compared with a real link |
| Positions a second | one real drone, measured once, sent about four times what this one does at the ratio 1:16 |
| DJI's video link | not simulated |

## More

[Test your mod](docs/test-your-mod.md) · [The goggles](docs/goggles.md) · [DJI's own menus](docs/dji.md) · [The whole firmware](docs/vm.md) · [Wi-Fi](docs/wifi.md) · [The display and a PC's picture](docs/display.md) · [Analog video and IQ](docs/analog.md) · [The ESP32 board](docs/board.md) · [Add a part](docs/add-a-part.md) · [Contribute](CONTRIBUTING.md) · [Words](docs/words.md)

AGPL-3.0-or-later; files under other terms are in [NOTICE](NOTICE). Not affiliated with DJI, RadioMaster or EdgeTX.
