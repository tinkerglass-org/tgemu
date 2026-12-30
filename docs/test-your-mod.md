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

| Try | How |
|---|---|
| Bad Wi-Fi, a cut link | the slider and the scissors on the page |
| Your mod crashes or hangs | `./tgemu goggles check crash_init hang_init` does it with a test mod |
| Power lost in the middle of an update | `./tgemu goggles check cut.update` |

| Works as on the goggles | Does not |
|---|---|
| TinkerGlass, menus of mods, settings, hub, files, Wi-Fi, processes | ARM assembler, DJI's own libraries beyond what `goggles/ui` copies |
| Crash handling, updates, rollback | speed, memory, heat |

Telemetry: CRSF frames, one in each UDP datagram, port 14550. What a mod can count on is in [TinkerGlass's guide](https://github.com/tinkerglass-org/tinkerglass/blob/main/docs/mods.md).
