# SPDX-License-Identifier: AGPL-3.0-or-later
"""The replay's solver on a made-up flight whose truth is known. Then the code gets it wrong on purpose."""

import numpy as np

from replay import mahony, rot, truth
from replay.example import T, made_up


def main():
    failed = 0

    def report(what, right, numbers):
        nonlocal failed
        failed += not right
        print("ok  " if right else "FAIL", f"{what:58s}", numbers)

    f, R = made_up()
    s = truth.smooth(f, 0.05)
    real, m = R[np.searchsorted(f.t, s.t)], (s.t > 6) & (s.t < T - 3)
    e = rot.apart(s.R, real)
    lean, heading = e["lean"][m], np.abs(e["heading"][m])
    sigma = np.sqrt((lean**2 / 2).mean() / (s.sigma_lean()[m] ** 2).mean())
    report("the smoother finds the lean", np.percentile(lean, 95) < 0.8, f"{np.median(lean):.2f} / {np.percentile(lean, 95):.2f} deg")
    report("and the heading, from a guess 60 degrees off", np.percentile(heading, 95) < 2.5, f"{np.median(heading):.2f} deg")
    report("its sigma is not too small", sigma < 1.3, f"error {sigma:.2f} sigma")
    bad = mahony.lean(f.R[np.searchsorted(f.t, s.t)], s.R)
    heard = mahony.open_gate(truth.at(f.t, f.acc, s.t))

    def explains(heard):
        left = bad - mahony.from_acceleration(s, heard, True)
        return 1 - (left[m] ** 2).sum() / (bad[m] ** 2).sum()

    share = explains(heard)
    report("Betaflight's filter leans, and the model says how much", share > 0.9, f"{np.abs(bad[m]).max():.1f} deg, {share:.0%}")
    report("broken on purpose, no gate: it no longer does", explains(heard | True) < 0.8, f"{explains(heard | True):.0%}")
    wrong = truth.smooth(made_up(turn=(1, 1, -1))[0], 0.05)
    report("broken on purpose, yaw gyro turned round: does not fit", wrong.cost > 3 * s.cost, f"cost {wrong.cost:.0f} against {s.cost:.0f}")
    raise SystemExit(failed > 0)


if __name__ == "__main__":
    main()
