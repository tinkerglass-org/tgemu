# SPDX-License-Identifier: AGPL-3.0-or-later
"""Betaflight's attitude filter (imu.c, imuMahonyAHRSupdate) as a model, and what of its lean the drone's acceleration explains."""

import numpy as np

from replay import rot, truth
from replay.log import G

KP = 0.25  # imu_dcm_kp = 2500
GATE = (0.9, 1.1)  # g, imuIsAccelerometerHealthy(): outside of it the accelerometer is not heard
HZ = 100  # TASK_ATTITUDE


def open_gate(acc):
    size = np.linalg.norm(acc, axis=-1) / G
    return (size > GATE[0]) & (size < GATE[1])


def run(f, kp=KP):
    """The filter on the log's own gyro and accelerometer, from the logged attitude at the start. Its heading runs free, which the lean
    does not feel."""
    h = 1 / HZ
    t = np.arange(f.t[0] + h, f.t[-1] - 2 * h, h)
    turned = np.vstack([np.zeros(3), np.cumsum((f.gyro[1:] + f.gyro[:-1]) / 2 * np.diff(f.t)[:, None], 0)])
    w = np.diff(truth.at(f.t, turned, t), axis=0) / h
    acc = truth.at(f.t, f.acc, t)
    heard, up = open_gate(acc), acc / np.linalg.norm(acc, axis=1, keepdims=True)
    R = f.R[np.searchsorted(f.t, t[0])]
    out = np.empty((len(t), 3, 3))
    out[0] = R
    for k in range(1, len(t)):
        e = np.cross(up[k], R[2]) if heard[k] else np.zeros(3)
        R = R @ rot.exp((w[k - 1] + kp * e) * h)
        if k % 50 == 0:
            u, _, v = np.linalg.svd(R)
            R = u @ v
        out[k] = R
    return t, out


def lean(estimate, true):
    """Where the estimate's up points in the true world, north and west, degrees."""
    return np.degrees((true @ estimate[:, 2, :, None])[:, :2, 0])


def from_acceleration(s, heard, bias=False, kp=KP):
    """Lean from the drone's true acceleration and from when the filter heard the accelerometer."""
    felt = s.acc + truth.UP
    if bias:
        felt = felt + np.einsum("kij,kj->ki", s.R, s.acc_bias)
    up = np.degrees(felt[:, :2] / np.linalg.norm(felt, axis=1, keepdims=True))
    out = np.zeros((len(s.t), 2))
    for k in range(1, len(s.t)):
        out[k] = out[k - 1] + (kp * truth.DT * (up[k] - out[k - 1]) if heard[k] else 0)
    return out
