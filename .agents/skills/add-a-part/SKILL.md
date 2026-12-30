---
name: add-a-part
description: Add or replace a part of a tgemu device (flight, drone, receiver, camera, module, radio, goggles), real or stand-in, with its scenario and test.
---

1. Read [docs/add-a-part.md](../../../docs/add-a-part.md) and the present parts of that place in `parts/`.
2. A real program: pin it in `sources.toml` (URL, commit, licence), build it in `setup/recipes.py`, and name that recipe in the part's `needs`.
3. Write `parts/PLACE_NAME.py`; name it in `parts/index.toml` with `name` and `kind`; what it runs or imitates in `parts/devices.toml`.
4. A scenario of its own, if others should find it.
5. `./tgemu check SCENARIO` until it is all good: a cut link has to show there and only there.
6. A test in `tests/test_NAME.py` with a `main()` that returns 0 or 1; what it needs goes into `NEEDS` in `tests/all.py`.
7. `./tgemu diagram && ./tgemu test docs && uv run prek run --all-files`.
