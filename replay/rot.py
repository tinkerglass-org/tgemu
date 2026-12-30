# SPDX-License-Identifier: AGPL-3.0-or-later
"""Rotations for arrays of many at once. Body: x forward, y left, z up, as in Betaflight. World: north, west, up."""

import numpy as np


def skew(v):
    x, y, z = np.moveaxis(v, -1, 0)
    o = np.zeros_like(x)
    return np.stack([np.stack([o, -z, y], -1), np.stack([z, o, -x], -1), np.stack([-y, x, o], -1)], -2)


def exp(v):
    """Rotation matrix of a rotation vector."""
    a = np.linalg.norm(v, axis=-1)[..., None, None]
    K = skew(v)
    small = a < 1e-6
    b = np.where(small, 1.0, a)
    return np.eye(3) + np.where(small, 1.0, np.sin(b) / b) * K + np.where(small, 0.5, (1 - np.cos(b)) / b**2) * (K @ K)


def log(R):
    """Rotation vector of a rotation matrix, through its quaternion: good near 180 degrees too."""
    q = quat(R)
    n = np.linalg.norm(q[..., 1:], axis=-1)
    k = np.where(n < 1e-9, 2.0, 2 * np.arctan2(n, q[..., 0]) / np.where(n < 1e-9, 1.0, n))
    return q[..., 1:] * k[..., None]


def matrix(q):
    w, x, y, z = np.moveaxis(q, -1, 0)
    return np.stack(
        [
            np.stack([1 - 2 * (y * y + z * z), 2 * (x * y - w * z), 2 * (x * z + w * y)], -1),
            np.stack([2 * (x * y + w * z), 1 - 2 * (x * x + z * z), 2 * (y * z - w * x)], -1),
            np.stack([2 * (x * z - w * y), 2 * (y * z + w * x), 1 - 2 * (x * x + y * y)], -1),
        ],
        -2,
    )


def quat(R):
    """w, x, y, z with w >= 0."""
    m = np.moveaxis(R, (-2, -1), (0, 1))
    four = np.stack(
        [
            1 + m[0, 0] + m[1, 1] + m[2, 2],
            1 + m[0, 0] - m[1, 1] - m[2, 2],
            1 - m[0, 0] + m[1, 1] - m[2, 2],
            1 - m[0, 0] - m[1, 1] + m[2, 2],
        ],
        -1,
    )
    a, b, c = m[2, 1] - m[1, 2], m[0, 2] - m[2, 0], m[1, 0] - m[0, 1]
    d, e, f = m[0, 1] + m[1, 0], m[0, 2] + m[2, 0], m[1, 2] + m[2, 1]
    rows = np.stack(
        [
            np.stack([four[..., 0], a, b, c], -1),
            np.stack([a, four[..., 1], d, e], -1),
            np.stack([b, d, four[..., 2], f], -1),
            np.stack([c, e, f, four[..., 3]], -1),
        ],
        -2,
    )
    q = np.take_along_axis(rows, np.argmax(four, -1)[..., None, None], -2)[..., 0, :]
    q = q / np.linalg.norm(q, axis=-1, keepdims=True)
    return np.where(q[..., :1] < 0, -q, q)


def euler(R):
    """Roll (right), pitch (nose down), yaw (clockwise from north) as Betaflight's attitude has them, imu.c:imuUpdateEulerAngles."""
    return np.stack(
        [np.arctan2(R[..., 2, 1], R[..., 2, 2]), np.arcsin(np.clip(-R[..., 2, 0], -1, 1)), -np.arctan2(R[..., 1, 0], R[..., 0, 0])], -1
    )


def wrap(a):
    return (a + np.pi) % (2 * np.pi) - np.pi


def apart(estimate, truth):
    """Error of `estimate` (N,3,3) in degrees: lean (angle between the two ups), its part to the right and forward, and heading.

    Heading is the turn about up that is left when the lean is taken out, so it stays defined at any tilt."""
    E = estimate @ np.swapaxes(truth, -1, -2)  # world to world
    up = E[..., :, 2]
    lean = np.degrees(np.arccos(np.clip(up[..., 2], -1, 1)))
    turn = -np.degrees(2 * np.arctan2(quat(E)[..., 3], quat(E)[..., 0]))
    # the true up, in the true body frame, against the up the estimate has there
    body = np.swapaxes(estimate, -1, -2)[..., :, 2]
    true = np.swapaxes(truth, -1, -2)[..., :, 2]
    cross = np.degrees(np.cross(body, true))
    return {"lean": lean, "about_x": cross[..., 0], "about_y": cross[..., 1], "heading": np.degrees(wrap(np.radians(turn)))}
