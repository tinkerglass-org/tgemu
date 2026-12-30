# Add a part

| Device | Places |
|---|---|
| Drone | `flight`, `drone` (flight controller), `receiver`, `camera` |
| Radio | `radio`, `module` (ELRS transmitter) |
| Goggles | `goggles` |

A scenario names one part for each place.

1. Write `parts/PLACE_NAME.py`. The shortest one: [parts/goggles_home.py](../parts/goggles_home.py).
2. Name it in [parts/index.toml](../parts/index.toml).
3. Name it in a scenario, or try it: `./tgemu run standins --set goggles=NAME`.
4. `./tgemu check SCENARIO`.

If it changes what a device runs or imitates: [parts/devices.toml](../parts/devices.toml), then `./tgemu diagram`.

A part is a program:

| It gets | |
|---|---|
| `part.ports["NAME"]` | where to connect or listen. The names: `PORTS` in [chain/run.py](../chain/run.py) |
| `part.set["NAME"]` | the scenario's settings; changes arrive while it runs |

| It gives | |
|---|---|
| `part.say(ev="trouble", text="...")` | a line for the page and the log |
| an exception | the page shows the part as dead |

Parts talk to each other through `chain/wires.py`, which delays, loses and cuts.

## Sources

[sources.toml](../sources.toml) has the URL, commit and licence of each, [setup/recipes.py](../setup/recipes.py) how it is built. Your own checkout
instead: copy [local.example.toml](../local.example.toml) to `local.toml`.
