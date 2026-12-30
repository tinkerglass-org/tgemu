# Analog video and IQ

The Analog mod's own decoder (`analog/`) runs on a PC in two ways: inside a run's goggle part, behind a made-up 5.8 GHz air
(`./tgemu run analog`), or as the decoder alone over a real or generated receive stream.

```sh
./tgemu run analog                                  # the camera, transmitter, air and the mod's viewer
./tgemu run analog --set capture=/path/file.iqp      # a recorded receive stream instead of the air
python -m analog.iq inspect /path/file.iqp          # frames, samples, seconds of air, continuity
python -m analog.iq replay /path/file.iqp           # decode as fast as the PC can: air/wall, CPU share of a core
python -m analog.iq replay FILE --budget budget.json
```

An `.iqp` file is the receive stream of the mod's `iqcap` on the goggles (`view/iq_pack.h`), frame by frame: a 16-byte
header and payload per frame, formats PHASE8, IQ44, PH8X2, IQ8X4 and IQ8_MRC4 (the four antennas combined on the radio). The
mod's own `analog_view -r FILE.iqp` already replays it; `analog/native/live.c` passes a capture to that viewer, paced at the
stream's sample rate, through the same decoder and panel path as the live picture. The image settings apply as on air.

`analog.iq replay` feeds the same decoder (`analog/native/bench.c`) with the capture and reports the wall and CPU time:
`realtime` is seconds of air per wall second, `cpu_percent` is user + system time over wall time as a share of one core. A
budget JSON has optional `realtime_min` and `cpu_max`; over either exits 1. Measured on this PC on the one real capture kept
locally (1.0 s, IQ8_MRC4, 15.36 MS/s): 1.0 s of air decoded in 0.47 to 0.53 s wall, 0.63 to 0.74 s CPU, so 1.9 to 2.1 times
real time and 141 % of one core in the plain C decoder. On the goggles the same code runs NEON and multithreaded, so this
number is a regression check here, not the goggles' CPU load.

What is still missing: DJI's real radio on the emulated goggles (the mod's ARM hook and the Sparrow2 receive path), the
recorder's picture, the audience channels changing the radio, and the real goggles' CPU load while decoding.
