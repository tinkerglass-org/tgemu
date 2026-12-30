#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""A pre-commit hook: every source file says its licence, and nothing of DJI's or of a flight gets in. --write adds the missing lines."""

import pathlib
import sys

OURS = "AGPL-3.0-or-later"
OTHERS = {"parts/edgetx/tgemu_radio.cpp": "GPL-2.0-only"}  # becomes part of EdgeTX
COMMENT = {
    ".py": "# {}",
    ".sh": "# {}",
    ".c": "/* {} */",
    ".h": "/* {} */",
    ".cpp": "/* {} */",
    ".css": "/* {} */",
    ".js": "// {}",
    ".mjs": "// {}",
    ".mts": "// {}",
}
SKIP = ("third_party/",)
# blackbox logs, firmware and what is unpacked from it, recordings
NEVER = {".bbl", ".bfl", ".bin", ".img", ".sig", ".so", ".elf", ".mp4", ".npz", ".dat", ".uf2"}


def main(words):
    write, bad = "--write" in words, 0
    for name in (word for word in words if not word.startswith("--")):
        file = pathlib.Path(name)
        if file.suffix.lower() in NEVER:
            print(f"{name}: files of this kind stay out of the repository")
            bad = 1
        kind = COMMENT.get(file.suffix)
        if not kind or name.startswith(SKIP):
            continue
        text = file.read_text()
        line = kind.format(f"SPDX-License-Identifier: {OTHERS.get(name, OURS)}")
        if line in text[:300]:
            continue
        bad = 1
        if write:
            first, rest = text.split("\n", 1) if text.startswith("#!") else ("", text)
            file.write_text((first + "\n" if first else "") + line + "\n" + rest)
        print(f"{name}: {'licence added' if write else 'has no line ' + line}")
    return bad


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
