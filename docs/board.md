# The ESP32 board

The TX15 screen bridge's firmware between the radio's USB port and the goggles' Wi-Fi. Its sources are not published yet: name a checkout as
`[source.board]` in `local.toml` ([local.example.toml](../local.example.toml)). On the PC [parts/board/sim.c](../parts/board/sim.c) stands in for
ESP-IDF, the flash, the bootloader and the Wi-Fi events, and mbedtls supplies SHA-256.

```sh
./tgemu setup board
./tgemu check board           # the stand-in radio, USB, ESP32 firmware and Wi-Fi, each link cut in turn
./tgemu check board-elrs      # real ExpressLRS, the board firmware and the goggles
./tgemu check board-edgetx    # EdgeTX's screen and its telemetry over USB, and the board firmware
./tgemu test board            # the firmware alone: USB, Wi-Fi joins, resets and a busy screen
```

`radio = "relay"` or `radio = "edgetx"` and `board = "esp32"` put the real firmware in a run. `board = "forward"` is the stand-in that copies
each telemetry packet from USB to one UDP datagram for the goggles. With EdgeTX,
`parts/edgetx/tgemu_radio.cpp` listens on the run's USB port (`TGEMU_USB`) and makes the `E S` packets that the bridge expects from EdgeTX's
screen and telemetry; the pinned EdgeTX has no such stream itself.

In a board scenario the module does not send to the goggles: the board's telemetry datagrams (port 14550) do. Its STATE datagrams (port 14561)
are dropped, and its picture (TCP, port 14560) is only counted, as `board_picture` in the log: neither reaches a Radio Screen mod.
