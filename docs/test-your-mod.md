# Test your mod

```sh
./tgemu setup
./tgemu goggles                          # leave it running; it prints the address of the goggles' screen
```

In a second terminal, with the folder that has your `mod.json` (new: [the template](https://github.com/tinkerglass-org/tinkerglass-mod-template)):

```sh
./tgemu goggles mod ~/my-mod             # builds it and puts it on
./tgemu goggles tg logs --mod=my_mod     # any `tg` command, for these goggles only
./tgemu goggles tg config my_mod key=value
./tgemu goggles tg ui go "Mods/My mod"
./tgemu goggles snap screen.jpg
```

In a flight, with telemetry coming in over Wi-Fi:

```sh
./tgemu run flight --set 'install=["work/mods/my_mod.zip"]' --set 'mods={"my_mod": "key=value"}'
```

One command checks a mod on emulated goggles without a running page: it builds and installs the folder, checks that the mod
runs and its index row and log are there, changes and restores its settings, opens its console page, measures CPU, memory and
picture timing with `goggles perf` (optional budget JSON), and stops and starts the mods again:

```sh
./tgemu goggles validate ~/my-mod
./tgemu goggles validate ~/my-mod --seconds 10 --settings 2 --budget budget.json
./tgemu goggles perf --open network --seconds 15    # only the measurement, with this mod open
```

| Try | How |
|---|---|
| Bad Wi-Fi, a cut link | the slider and the scissors on the page |
| Your mod crashes or hangs | `./tgemu goggles check crash_init hang_init` does it with a test mod |
| Power lost in the middle of an update | `./tgemu goggles check cut.update` |
| Performance regression | `./tgemu goggles validate FOLDER --budget FILE` or `./tgemu goggles perf --budget FILE` |

| Works as on the goggles | Does not |
|---|---|
| TinkerGlass, menus of mods, settings, hub, files, Wi-Fi, processes | ARM assembler, DJI's own libraries beyond what `goggles/ui` copies |
| Crash handling, updates, rollback | speed and memory, which `goggles perf` only estimates; heat, battery life, the mods' NEON code |

Telemetry: CRSF frames, one in each UDP datagram, port 14550. What a mod can count on is in [TinkerGlass's guide](https://github.com/tinkerglass-org/tinkerglass/blob/main/docs/mods.md).
