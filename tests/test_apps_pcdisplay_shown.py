# SPDX-License-Identifier: AGPL-3.0-or-later
"""Which pictures of a PC the goggles' panel shows, whatever PC Display's bridge reports: its own bridge with our display and decoder.

The bridge is that of [source.pcdisplay], or a build that TGEMU_PCDISPLAY names. Skips if the apps are not built (`./tgemu setup apps`).
"""

import itertools
import pathlib
import shutil
import tempfile

from apps.clips import clip
from apps.display import Display
from apps.pcdisplay import NEWER, REFRESH, PCBridge, Trace, client
from apps.wifi_link import Link
from chain.alone import isolate

STALL_MS = 600
TOO_SLOW = 77  # tests/all.py: skipped
wrong = []


def check(name, good, detail=""):
    print(f"{'ok  ' if good else 'FAIL'} {name}{': ' + str(detail) if detail != '' else ''}", flush=True)
    if not good:
        wrong.append(name)


class Shown:
    """A stream through link, bridge, decoder and display, and what was on the panel."""

    def __init__(self, root, film, *words, seconds=5, fps=100, **air):
        display = Display(root / "display")
        bridge = PCBridge(root / "bridge", ["-1"], display=display, program=NEWER).start()
        link = Link(bridge.port, **air)
        try:
            words = (f"--clip={film}", f"--fps={fps}", f"--seconds={seconds}", f"--trace={root / 'trace.json'}", *words)
            self.said = client(link.port, *words, timeout=seconds + 20)
            if not self.said.get("ok"):
                raise SystemExit(f"FAIL the client: {self.said} {bridge.log()[-500:]}")
            self.turns = display.turns()
            self.off_colour = display.colours_wrong(tolerance=12)
            self.drops = display.counters()[1]
            pictures, slow = (int(word.split("=")[1]) for word in display.text("decoder").split())
        finally:
            link.close()
            bridge.stop()
            display.close()
            shutil.rmtree(root / "bridge")
            shutil.rmtree(root / "display")
        self.pictures = Trace(root / "trace.json")
        taken = [one[1] for one in self.pictures.pictures]
        paused = sum(b - a > 1.4e6 / fps for a, b in itertools.pairwise(taken))
        if slow > pictures / 50 or paused > len(taken) / 50:
            print(f"too slow to judge: this PC decoded {slow} of {pictures} pictures too late, and took {paused} of {len(taken)} too late")
            raise SystemExit(TOO_SLOW)
        self.timed = bool(self.said["info"]["flags"] & REFRESH)
        fresh = [turn for turn in self.turns if turn.fresh]
        self.numbers = [turn.number for turn in fresh]
        self.sent = {taken - self.pictures.start: number for number, taken, *_ in self.pictures.pictures}
        self.lost = [pts for pts in self.sent if pts not in {turn.pts for turn in fresh}]
        self.right = all(self.sent.get(turn.pts) == turn.number for turn in fresh)  # the picture in it is the one that was sent
        self.ordered = all(a.pts < b.pts for a, b in itertools.pairwise(fresh))
        self.ages = [(turn.sync_us - self.pictures.start - turn.pts) / 1e3 for turn in fresh]

    def share_lost(self):
        return len(self.lost) / len(self.sent)

    def behind_ms(self, stall_ms):
        """How long after a stall the panel still has pictures that are over 45 ms old, new ones or the last one again. The stall has to be
        seen on the panel: without it this would be 0 for the wrong reason."""
        fresh = [turn.sync_us for turn in self.turns if turn.fresh]
        gap, began = max((b - a, a) for a, b in itertools.pairwise(fresh))
        if not stall_ms - 30 < gap / 1e3 < stall_ms + 60:
            raise SystemExit(f"FAIL no stall of {stall_ms} ms on the panel: the longest time without a new picture was {gap / 1e3:.0f} ms")
        ended, last = began + gap, self.pictures.pictures[-1][1]
        late = [
            turn.sync_us for turn in self.turns if ended <= turn.sync_us < last and turn.sync_us - self.pictures.start - turn.pts > 45_000
        ]
        return (max(late, default=ended) - ended) / 1e3


def main():
    root = pathlib.Path(tempfile.mkdtemp(prefix="tgemu-pcdisplay-shown-"))
    try:
        film = clip(root / "film.h264")
        one = Shown(root, film, seconds=26, stalls=None)
        check("every picture on the panel is the one that was sent, in order", one.right and one.ordered, f"{len(one.numbers)} pictures")
        check("its colours are right", not one.off_colour, one.off_colour or "")
        share, told = one.share_lost(), one.said["unseen"] + one.said["delay"]["dropped"]
        check("a PC at 100.000 a second loses pictures on a panel at 100.079", 0.02 < share < 0.10, f"{share:.1%}")
        beat = 1 / (100.079187 - 100)  # s until the PC's clock is a whole refresh behind
        within = [sum((pts / 1e6 - at) % beat < beat / 2 for pts in one.lost) for at in range(13)]
        check(
            f"they come in bursts, one in {beat:.1f} s", max(within) > 0.75 * len(one.lost), f"{max(within)} of {len(one.lost)} in one half"
        )
        if one.timed:
            check("this bridge says how many", abs(told - len(one.lost)) <= 3 and not one.drops, f"{told} of {len(one.lost)}")
            lock = Shown(root, film, "--lock=7", seconds=20, stalls=None)
            check("a PC that follows the panel loses less than half of that", lock.share_lost() < share / 2, f"{lock.share_lost():.1%}")
        else:
            check(
                "this bridge does not know: it reports each as shown",
                told == 0 and one.drops >= len(one.lost) - 3,
                f"{told} of {len(one.lost)}",
            )

        hold = {"stalls": None, "once": [(2.0, STALL_MS)]}
        behind = {}
        for limit in (0, 5):
            run = Shown(root, film, f"--limit={limit}", **hold)
            behind[limit] = run.behind_ms(STALL_MS)
        check("a stall of 600 ms, no limit: long until the panel is up to date again", behind[0] > 100, f"{behind[0]:.0f} ms")
        check("at most 5 on their way: soon", behind[5] < 100, f"{behind[5]:.0f} ms")

        slow = Shown(root, film, fps=60, stalls=None)
        again = sum(not turn.fresh for turn in slow.turns) / len(slow.turns)
        check(
            "60 pictures a second: 40 % of the refreshes show one again, and none is lost",
            0.37 < again < 0.45 and len(slow.lost) <= 3,
            f"{again:.0%}",
        )
        late = Shown(root, film, "--late=10,8", stalls=None)
        check(
            "a source that is 8 ms late now and then loses more, and keeps the order",
            late.ordered and late.share_lost() > 0.04,
            f"{late.share_lost():.1%}",
        )

        dark = Shown(root, clip(root / "black.h264", count=100, black=True), seconds=2, stalls=None)
        check("a black stream is found out, though all of it is reported", set(dark.numbers) == {None} and len(dark.off_colour) == 3)
    finally:
        shutil.rmtree(root, ignore_errors=True)
    print("all good" if not wrong else "FAILED")
    return 1 if wrong else 0


if __name__ == "__main__":
    isolate()  # some computers have a program that calls every new port: the link would take it for a PC
    raise SystemExit(main())
