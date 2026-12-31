# AGENTS.md

For coding agents. For people: [README.md](README.md).

## Rules

1. Nothing of DJI's gets in: no files, no addresses, no decompiled findings. The exception: names and offsets that `goggles/ui` and `dji/shim` cannot work without.
2. No flight logs, places, people, serials or keys. `work/` and `local.toml` stay out of git.
3. TXSIM states no licence: run it, never copy from it or patch it.
4. Never change a file in `work/sources`: a build works on a copy in `work/build`.
5. A stand-in says so in `parts/index.toml`. Never call a model's number a measurement.
6. Text (documents, page, messages, comments): facts and mechanism, no advertising, no jokes.

## Map

| Path | What |
|---|---|
| `tgemu`, `chain/cli.py` | the one command |
| `chain/` | runs the parts, the links between them (`wires.py`; Wi-Fi: `stalls.py`, `wifi5.py`), the log and what reads it (`trace.py`), the page's server |
| `parts/` | the parts; `index.toml` names them, `devices.toml` is the README's picture. `edgetx/`: the TX15 |
| `scenarios/` | which parts, which settings |
| `goggles/` | the goggles: flash, start-up, DJI's UI as a stand-in (`ui/`), faults (`cases.py`, `cuts.py`) |
| `dji/` | DJI's own UI, from the user's copy of the firmware: only what goes around it (`shim/`), and the sandbox |
| `vm/` | the whole firmware in a virtual machine; `guest/` is what runs in it besides DJI's programs |
| `camera/`, `analog/`, `apps/` | the drone's picture; the Analog mod's signal; single mods as plain programs |
| `replay/` | flights from blackbox logs |
| `web/` | the pages, no build step |
| `setup/`, `sources.toml`, `patches/` | what is fetched, and how it is built |
| `tests/`, `tools/` | tests; helpers and hooks |

## Commands

```sh
./tgemu setup [PART...] [--check]     # only what changed is built again
./tgemu check SCENARIO                # 20 s to 2 min, exit code
./tgemu test WORD...                  # by name; --list
uv run prek run --all-files
```

A run is a folder in `work/runs/`: `log.jsonl` (every frame and event), `run.json`, and each part's output as `NAME.txt`.

## Traps

| Trap | What to do |
|---|---|
| A run dies at once, or `setup` stops at "namespaces" | `./tgemu setup --check` says what to allow |
| Timing tests fail on a busy PC | `./tgemu test --beside 2` |
| Changed C, nothing happens | `./tgemu setup camera` (or `edgetx`, `goggles`, `apps`, `analog`) |
| Another commit of TinkerGlass or EdgeTX | `patches/goggles-x86.patch` or `patches/edgetx.patch` has to fit it |
| `goggles/holder.py`, `goggles/air.py` | run on the system's Python, inside the sandbox: standard library only |
| `dji/` changed | `./tgemu dji --check` needs the firmware ([docs/dji.md](docs/dji.md)); without it `./tgemu test` skips it: say so |
| `vm/`, `dji/shim/` or `dji/wrapper.c` changed | the same with `./tgemu vm --check` ([docs/vm.md](docs/vm.md)), 2 to 6 minutes |
| A service does not start in the VM | `console.log` in the run's folder: init says why. It refuses files that others may write, and programs without their SELinux label |
| Radio rates look low | they are a model's: compare with `./tgemu measure`, not with a real link |

## Done means

- `uv run prek run --all-files` and `./tgemu test` pass on your PC; say which tests were skipped. CI runs only what builds in seconds: no flight, no goggles.
- A new part is in `index.toml`; what a device runs or imitates is in `devices.toml`, and `./tgemu diagram` is run. A new behaviour has a test.
- Commit subjects: `area: what it does`, imperative, at most 72 characters.
