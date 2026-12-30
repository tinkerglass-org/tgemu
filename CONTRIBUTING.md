# Contributing

```sh
./tgemu setup --hooks                 # also installs the checks before each commit
./tgemu test --list                   # the tests, and which are left out here
./tgemu test wifi radio               # only those with these words in their name
uv run prek run --all-files           # formatting, linting and types over everything, as CI does
```

CI runs the linting and the tests that build in seconds. Flights and the goggles are left to you: `./tgemu test` before a pull request, or
`gh workflow run CI --ref BRANCH` for all of it there, 25 minutes.

The page: `uv run python -m tools.page_clicks` presses every control in a browser, `tools.page_shots PORT NAME` takes pictures at both sizes.

`uv` is at `work/tools/uv/uv` if you have none.

| Language | Tools |
|---|---|
| Python | ruff, ty |
| C | clang-format; CMake and Ninja, with `-Wall -Wextra` |
| JavaScript, CSS | Biome; no build step |
| Shell, TOML, Markdown | shellcheck, shfmt, taplo, markdownlint |

- A pull request does one thing. Its commits say what they do: `chain: count frames that cross a cut link`.
- What a part does has a test in `tests/`. A fault you fix has one that fails without it.
- No file of DJI's, no firmware, no flight logs, nothing copied from a project that states no licence.
- Pictures: [docs/art](docs/art/README.md).

Your work is under AGPL-3.0-or-later.
