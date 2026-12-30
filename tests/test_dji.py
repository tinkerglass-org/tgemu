# SPDX-License-Identifier: AGPL-3.0-or-later
"""`./tgemu dji --copy-firmware` with an adb of ours and a made-up firmware: does it copy all of it, and notice what is not the same?"""

import os
import pathlib
import subprocess
import sys
import tempfile

ADB = r"""#!/usr/bin/env python3
import base64, os, re, subprocess, sys
top, words = os.environ["GOGGLES"], sys.argv[1:]
if words[:2] == ["shell", "getprop"]:
    print(os.environ.get("BUILD", "38460"))
elif words[1] == "tar":
    at = words.index("-C") + 1
    words[at] = top + words[at]
    sys.exit(subprocess.run(["tar", *sorted(words[2:], key=lambda word: not word.startswith("--"))]).returncode)
else:
    script = base64.b64decode(re.search(r"echo (\S+)", words[-1])[1]).decode()
    script = script.replace("find /system /vendor", f"find {top}/system {top}/vendor").replace("in /vendor", f"in {top}/vendor")
    script = script.replace("|/vendor/tinkerglass/*", f"|{top}/vendor/tinkerglass/*")
    print(subprocess.run(["sh", "-c", script], capture_output=True, text=True).stdout.replace("|" + top, "|"), end="")
    if os.environ.get("ALSO"):
        print("F|3|00|/system/only on the goggles")
"""


def copy(work, *words, **more):
    env = {**os.environ, "TGEMU_WORK": str(work / "work"), "GOGGLES": str(work / "goggles"), "PATH": f"{work}:{os.environ['PATH']}", **more}
    code = "import sys; from dji import firmware as f; f.local = dict; sys.exit(f.copy(again='--force' in sys.argv))"
    done = subprocess.run([sys.executable, "-c", code, *words], env=env, capture_output=True, text=True, check=False)
    return done.returncode, done.stdout + done.stderr


def main():
    with tempfile.TemporaryDirectory(prefix="tgemu-dji-") as name:
        work = pathlib.Path(name)
        (work / "adb").write_text(ADB)
        (work / "adb").chmod(0o755)
        for file in ("system/bin/dji_glasses", "system/build.prop", "system/etc/with space", "vendor/etc/a", "vendor/tinkerglass/ours"):
            (path := work / "goggles" / file).parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f"{file}\nro.build.version.incremental=38460\n")
        (work / "goggles/system/link").symlink_to("bin/dji_glasses")
        code, said = copy(work, BUILD="12345")
        assert code and "Nothing was copied" in said and not (work / "work/firmware").exists(), said
        code, said = copy(work, ALSO="1")
        assert code == 1 and "only on the goggles" in said and not (work / "work/firmware/1600").exists(), said
        code, said = copy(work)
        copied = work / "work/firmware/1600"
        assert code == 0 and " 0 differences" in said, said
        assert (copied / "sysroot/etc/with space").exists() and (copied / "sysroot/link").is_symlink(), said
        assert not (copied / "vendor-root/tinkerglass").exists(), "TinkerGlass was copied too"
        assert not (copied / "sysroot/build.prop").stat().st_mode & 0o222, "the copy can be written to"
        (work / "goggles/vendor/etc/a").write_text("another")
        code, said = copy(work)
        assert code == 1 and "/vendor/etc/a" in said, said
        code, said = copy(work, "--force")
        assert code == 0 and (copied / "vendor-root/etc/a").read_text() == "another", said
        subprocess.run(["chmod", "-R", "u+w", copied], check=True)
    print("all good")


if __name__ == "__main__":
    main()
