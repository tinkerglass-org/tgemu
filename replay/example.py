# SPDX-License-Identifier: AGPL-3.0-or-later
"""A made-up flight as a log would have it, with a truth that is known: for the tests, and for a replay without a log of your own."""

import numpy as np

from replay import mahony, pack, rot, truth
from replay.log import ACC_DELAY, Flight, G, Gps

T, HZ = 40.0, 2000


def made_up(seed=3, turn=(1, 1, 1), late=0.05):
    """Dashes, turns and a climb with real noise and biases. `turn` scales the gyro's axes: the deliberate break."""
    rng = np.random.default_rng(seed)
    t = np.arange(0, T, 1 / HZ)
    go = np.clip((t - 3) / 2, 0, 1)
    v = np.stack([6 * np.sin(0.5 * t) + 3 * np.sin(1.3 * t), 7 * np.cos(0.4 * t) - 7 * np.cos(0.4 * 3), 2 * np.sin(0.3 * t)], 1)
    v *= go[:, None]
    a = np.gradient(v, t, axis=0)
    up = a + 0.28 * v * [1, 1, 0] + [0, 0, G]
    up /= np.linalg.norm(up, axis=1, keepdims=True)
    yaw = 1.0 + go * 0.8 * np.sin(0.35 * t)
    nose = np.stack([np.cos(yaw), np.sin(yaw), 0 * t], 1)
    left = np.cross(up, nose)
    left /= np.linalg.norm(left, axis=1, keepdims=True)
    R = np.stack([np.cross(left, up), left, up], 2)
    w = rot.log(np.swapaxes(R[:-1], 1, 2) @ R[1:]) * HZ
    w = np.vstack([w, w[-1:]])
    raw = w * turn + np.radians([0.1, -0.1, 0.2]) + rng.normal(size=w.shape) * np.radians(6)
    felt = np.einsum("nji,nj->ni", R, a + truth.UP) + [0.2, -0.1, -0.1] + rng.normal(size=a.shape) * 0.6
    at = np.arange(1, T - 1, 0.1)
    p = np.cumsum(v, 0) / HZ
    gps = Gps(
        at + late,
        at + late + rng.exponential(0.008, len(at)),
        truth.at(t, p, at) + rng.normal(size=(len(at), 3)) * 0.2,
        truth.at(t, v, at) + rng.normal(size=(len(at), 3)) * [0.06, 0.06, 0.12],
        np.full(len(at), 15),
    )
    none, mag = np.zeros((len(t), 4)), np.einsum("nji,j->ni", R, pack.FIELD)
    f = Flight(t, raw, raw, truth.at(t, felt, t - ACC_DELAY), R, none, p[:, 2], mag, gps)
    when, f_R = mahony.run(f)
    f.R = rot.exp(np.array([0, 0, np.radians(60)])) @ f_R[np.clip(np.searchsorted(when, t), 0, len(when) - 1)]
    return f, R
