# The ESP32 board

The TX15 screen bridge's firmware between the radio's USB port and the goggles' Wi-Fi. Its sources are fetched at the commit in
[sources.toml](../sources.toml); on the PC its ESP-IDF calls, flash, bootloader and Wi-Fi events are stood in for by
[parts/board/sim.c](../parts/board/sim.c), and mbedtls supplies SHA-256.

```sh
./tgemu setup board
./tgemu check board           # the stand-in radio, USB, ESP32 firmware and Wi-Fi, each link cut in turn
./tgemu check board-elrs      # real ExpressLRS, the board firmware and the goggles
./tgemu check board-edgetx    # real EdgeTX's screen and telemetry stream over USB, and the board firmware
./tgemu test board            # the firmware's own contract: USB, Wi-Fi joins, resets and a busy screen
```

`radio = "relay"` or `radio = "edgetx"` and `board = "esp32"` put the real firmware in a run. `board = "forward"` is the stand-in that copies
each telemetry packet from USB to one UDP datagram for the goggles. EdgeTX's simulator listens on the run's USB port (`TGEMU_USB`) and
streams the same `E S` screen packets, STATE and CRSF telemetry as the bridge expects. The module's own Wi-Fi bypass is off in a board
scenario: the bridge carries the telemetry to the goggles' port 14550, and the board's STATE datagrams go to port 14561. Its picture TCP
stream is not connected to a Radio Screen mod in this emulator yet; the board part counts the picture bytes it receives for the tests.
