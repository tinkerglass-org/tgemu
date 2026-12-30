# SPDX-License-Identifier: AGPL-3.0-or-later
"""A flight as one file for flight = "replay", in metres from its own takeoff. The files are as private as the logs: they stay in work/."""

import numpy as np

from chain.paths import WORK
from replay import rot

PACKED = WORK / "replay"
HZ = 500
FIELD = np.array([2046.8, -71.5, -3547.2])  # the earth's field in Betaflight's sitl.c, north west up


def onto(a, b):
    """The shortest turn that brings each direction b onto the one direction a."""
    axis = np.cross(b, a)
    angle = np.arctan2(np.linalg.norm(axis, axis=1), b @ a)
    return rot.exp(axis / np.maximum(np.linalg.norm(axis, axis=1, keepdims=True), 1e-9) * angle[:, None])


def means(t, x, edges):
    """Of all samples in each step, so that a slower gyro still turns as far."""
    total = np.vstack([np.zeros(x.shape[1]), np.cumsum((x[1:] + x[:-1]) / 2 * np.diff(t)[:, None], 0)])
    at = np.stack([np.interp(edges, t, c) for c in total.T], 1)
    return np.diff(at, axis=0) * HZ


def pack(name, f, s, declination=0.0):
    """name: of the file. f: the flight as logged, s: as it was (truth.smooth). declination: degrees, as it was set on the drone."""
    PACKED.mkdir(parents=True, exist_ok=True)
    start = max(s.t[0], f.t[0])
    edges = np.arange(start, min(s.t[-1], f.t[-1]), 1 / HZ)
    t = edges[:-1]
    k = np.clip(((t - s.t[0]) / (s.t[1] - s.t[0])).astype(int), 0, len(s.t) - 2)
    u = ((t - s.t[k]) / (s.t[1] - s.t[0]))[:, None]
    step = rot.log(np.swapaxes(s.R[:-1], 1, 2) @ s.R[1:])
    true = s.R[k] @ rot.exp(step[k] * u)
    pos = s.pos[k] * (1 - u) + s.pos[k + 1] * u
    home = pos[0]
    mag = means(f.t, f.mag, edges)
    logged = f.gps.logged > start
    # When it armed, its heading had not come to what the compass said: standing, SITL gets the compass that agrees with its attitude
    level, turned = np.hypot(*FIELD[:2]), np.radians(-declination)
    agreed = f.R[np.searchsorted(f.t, t[0])].T @ np.array([level * np.cos(turned), level * np.sin(turned), FIELD[2]])
    np.savez(
        PACKED / f"{name}.npz",
        t=t - start,
        gyro=means(f.t, f.raw, edges),
        acc=means(f.t, f.acc, edges),
        field=rot.quat(onto(FIELD / np.linalg.norm(FIELD), mag / np.linalg.norm(mag, axis=1, keepdims=True))),
        # the accelerometer as logged: late by its filter, as Betaflight had it
        standing=rot.quat(onto(FIELD / np.linalg.norm(FIELD), agreed[None] / np.linalg.norm(agreed)))[0],
        baro=np.interp(t, f.t, f.baro) - f.baro[:200].mean(),
        sticks=np.stack([np.interp(t, f.t, c) for c in f.sticks.T], 1),
        gps_t=f.gps.logged[logged] - start,
        gps_pos=f.gps.pos[logged] - home,
        gps_vel=f.gps.vel[logged],
        true=rot.quat(true),
        pos=pos - home,
        vel=s.vel[k] * (1 - u) + s.vel[k + 1] * u,
        said=rot.quat(f.R[np.clip(np.searchsorted(f.t, t), 0, len(f.t) - 1)]),
        declination=declination,
        sigma_lean=np.interp(t, s.t, s.sigma_lean()),
        sigma_heading=np.interp(t, s.t, s.sigma_heading()),
    )
    print(f"{name}: {t[-1] - t[0]:.1f} s, {logged.sum()} GPS reports, farthest {np.linalg.norm(pos - home, axis=1).max():.0f} m")
