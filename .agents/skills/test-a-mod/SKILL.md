---
name: test-a-mod
description: Build a TinkerGlass mod for the emulated goggles, install it, drive it and look at its screen and log. Use when asked to try, debug or check a goggles mod in tgemu.
---

1. `./tgemu setup --check`. Something missing: `./tgemu setup`.
2. Start `./tgemu goggles` in the background and wait for the line `./tgemu goggles tg status`. It ends with its process.
3. `./tgemu goggles mod FOLDER`, with the folder that has `mod.json`. After a change: the same again.
4. `./tgemu goggles tg status --json`: the mod is `running`, nobody is `suspect`.
5. Drive it with `./tgemu goggles tg ui go "Mods/NAME"`, `tg ui expect ...`, `tg config ID key=value`; look with `./tgemu goggles snap FILE.jpg`.
6. `./tgemu goggles tg logs --mod=ID`.
7. With telemetry: `./tgemu run flight --set 'install=["work/mods/ID.zip"]'`. What happened is in `work/runs/`, the newest folder.

Report what you saw, and that speed, memory and DJI's own UI were not tested. More: [docs/test-your-mod.md](../../../docs/test-your-mod.md).
