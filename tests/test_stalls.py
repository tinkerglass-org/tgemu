# SPDX-License-Identifier: AGPL-3.0-or-later
"""The stalls of chain/stalls.py and the 5 GHz channel of chain/wifi5.py, in virtual time, against what was measured."""

import itertools

from chain.stalls import Stalls, parse
from chain.wifi5 import Channel

PERIOD, POSE_LATER = 0.01, 0.003
PICTURE, POSE = 29000, 60  # bytes: one of 100 a second at 23 Mbit/s, and a head pose
# 12 captures of 1080p100 video, one home, one evening: how late the first picture of each late run was, ms, and from one run to the next, s
LENGTHS = {0.1: 5, 0.5: 8, 0.75: 12, 0.9: 23, 0.95: 41, 0.99: 109}
GAPS = {0.1: 0.02, 0.5: 0.08, 0.9: 0.60, 0.99: 5.4}


def part_of(values, share):
    values = sorted(values)
    return values[min(len(values) - 1, int(share * len(values)))]


def through(stalls, seconds, picture=PICTURE):
    """A picture there and a pose back, 100 times a second: {way: [(sent, ms on the way), ...]}. All come, whole and in order."""
    sizes, later = {"there": picture, "back": POSE}, {"there": 0.0, "back": POSE_LATER}
    channel, count = Channel(stalls), int(seconds / PERIOD)
    came = {way: bytearray() for way in sizes}
    out = {way: [] for way in sizes}

    def take(until):
        for at, way, data in channel.step(until):
            came[way] += data
            while len(came[way]) >= sizes[way]:
                n = len(out[way])
                assert came[way][: sizes[way]] == n.to_bytes(4, "big") * (sizes[way] // 4), f"{way}: number {n} is not whole"
                del came[way][: sizes[way]]
                sent = n * PERIOD + later[way]
                out[way].append((sent, (at - sent) * 1e3))

    for n in range(count):
        for way, size in sizes.items():
            at = n * PERIOD + later[way]
            take(at)
            channel.put(way, at, n.to_bytes(4, "big") * (size // 4))
    take(seconds + 60)
    assert all(len(got) == count for got in out.values()), "something was lost"
    return out


def late_runs(came):
    """As the captures were read: a run is what came more than 5 ms later than the median, as long as its first one was late."""
    middle, runs, inside = part_of([ms for _, ms in came], 0.5), [], False
    for sent, ms in came:
        if ms > middle + 5 and not inside:
            runs.append((sent, ms - middle))
        inside = ms > middle + 5
    return runs


def over(came, ms):
    middle = part_of([one for _, one in came], 0.5)
    return sum(one > middle + ms for _, one in came) / len(came)


def main():
    wrong = []

    def check(name, good, detail=""):
        print(f"{'ok  ' if good else 'FAIL'} {name}{': ' + detail if detail else ''}")
        if not good:
            wrong.append(name)

    bad = through(Stalls("bad"), 1200)  # all of it and in order, or it ends here
    runs = late_runs(bad["there"])
    lengths = {share: round(part_of([ms for _, ms in runs], share), 1) for share in LENGTHS}
    gaps = {share: round(part_of([b[0] - a[0] for a, b in itertools.pairwise(runs)], share), 2) for share in GAPS}
    check(
        "bad: lengths within 60 % of the captures'", all(1 / 1.6 < lengths[s] / LENGTHS[s] < 1.6 for s in LENGTHS), f"{lengths}, {LENGTHS}"
    )
    check("bad: the long ones within 25 %", all(0.75 < lengths[s] / LENGTHS[s] < 1.25 for s in (0.95, 0.99)))
    check("bad: gaps within 60 %, so they come in bunches", all(1 / 1.6 < gaps[s] / GAPS[s] < 1.6 for s in GAPS), f"{gaps}, {GAPS}")
    check("bad: as many a minute, 167", 125 < len(runs) / 20 < 210, f"{len(runs) / 20:.0f}")
    arrived = [sent + ms / 1e3 for sent, ms in bad["there"]]
    holes = [b for a, b in itertools.pairwise(arrived) if b - a > 0.025]
    again = sum(b - a < 2 for a, b in itertools.pairwise(holes)) / len(holes)
    check("bad: after a hole of 25 ms the next comes within 2 s (79 to 99 % in the captures)", again > 0.8, f"{again:.0%}")

    late = over(bad["back"], 20)
    check("bad: 5 to 22 % of the poses over 20 ms late", 0.05 < late < 0.22, f"{late:.1%}")
    check("bad: the way back is worse than the way there", late > 2 * over(bad["there"], 20))

    calm = through(Stalls("calm"), 1200)
    late = over(calm["back"], 20)
    check("calm: 0 to 3 % of the poses over 20 ms late", late < 0.03, f"{late:.1%}")
    middle = part_of([ms for _, ms in calm["there"]], 0.5)
    check("calm: a picture takes 1 to 4 ms", 1 < middle < 4, f"{middle:.1f} ms")
    rest = [ms - middle for _, ms in calm["there"]]
    check(
        "calm: within -0.9 and +1.7 ms of that (p10, p90)",
        -1.2 < part_of(rest, 0.1) < -0.4 and 1.2 < part_of(rest, 0.9) < 2.2,
        f"{part_of(rest, 0.1):.1f}, {part_of(rest, 0.9):.1f}",
    )

    held = through(Stalls(None, once=[(2.0, 300)]), 5)
    for way, came in held.items():
        waited = [(sent, ms) for sent, ms in came if ms > 20]
        ends = [sent + ms / 1e3 for sent, ms in waited]
        check(
            f"a stall of 300 ms, {way}: 30 wait, and come together",
            27 <= len(waited) <= 31 and max(ends) - min(ends) < 0.05,
            f"{len(waited)} within {(max(ends) - min(ends)) * 1e3:.0f} ms",
        )

    channel = Channel(Stalls(None))
    channel.put("there", 0, bytes(20_000_000))
    rate = 20 * 8 / channel.step(1e9)[-1][0]
    check("a full channel carries 240 to 310 Mbit/s", 240 < rate < 310, f"{rate:.0f}")

    one, two, other = (Stalls("bad", seed) for seed in (1, 1, 2))
    at = [n * 0.037 for n in range(5000)]
    first = [one.end("there", t) for t in at]
    for t in at[::7]:
        two.end("back", t)
    check("the same seed gives the same stalls, however they are asked for", first == [two.end("there", t) for t in at])
    check("another seed gives others", first != [other.end("there", t) for t in at])
    check("settings", parse("bad") == parse(list(parse("bad"))) and parse("60,4,0.8") == (60, 4, 0.8) and parse("none") is None)
    print("all good" if not wrong else "FAILED")
    return 1 if wrong else 0


if __name__ == "__main__":
    raise SystemExit(main())
