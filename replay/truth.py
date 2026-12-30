# SPDX-License-Identifier: AGPL-3.0-or-later
"""What was true: the most likely flight given everything the log holds, before and after each moment, and how sure that is.

One least squares problem over the whole flight, solved by Gauss-Newton. A node every 20 ms has attitude, velocity, place, gyro
bias, accelerometer bias and gyro scale; the gyro and accelerometer samples between two nodes tie them together, GPS pulls on
velocity and place. Gravity is told apart from acceleration by the GPS velocity alone. Neither Betaflight's attitude nor the
compass is used: both are only compared with the result.
"""

import dataclasses

import numpy as np

from replay import rot
from replay.log import ACC_DELAY, G

DT, M = 0.02, 40  # a node, and gyro samples in it
N = 18
TH, V, P, BG, BA, SG = (slice(i, i + 3) for i in range(0, N, 3))
UP = np.array([0.0, 0.0, G])


@dataclasses.dataclass
class Noise:
    """1 sigma. Measured once where it could be, on one five inch quad whose logs are not here; the rest is what a sensor
    of this kind may do."""

    turn: float = np.radians(0.15)  # rad per root second, gyro
    skewed: float = 0.003  # of each turn: axes that are not square, and the scale's change
    push: float = 0.05  # m/s per root second, accelerometer
    shake: float = 0.01  # of each push
    gyro_bias: float = np.radians(1.0)
    gyro_drift: float = np.radians(0.02)  # per root second
    acc_bias: float = 0.3
    acc_drift: float = 0.03
    scale: float = 0.01
    vel: tuple = (0.06, 0.06, 0.12)
    vel_acc: float = 0.05  # s: a GPS velocity is this much worse for each m/s2
    pos: tuple = (1.0, 1.0, 1.5)
    trust: float = 3.0  # sigmas: a GPS report farther off than this loses its pull, receivers slip in hard turns


@dataclasses.dataclass
class Truth:
    t: np.ndarray
    R: np.ndarray
    vel: np.ndarray
    pos: np.ndarray
    acc: np.ndarray  # of the drone in the world
    gyro_bias: np.ndarray
    acc_bias: np.ndarray
    scale: np.ndarray
    cov: np.ndarray  # (K, 18, 18); attitude in the body frame
    vel_left: np.ndarray  # GPS velocity less this one, in sigmas and in m/s
    vel_error: np.ndarray
    pos_error: np.ndarray
    cost: float

    def sigma_lean(self):
        """Degrees: root of the mean square of the two directions in which up can be off."""
        up = self.R[:, 2, :]
        C = self.cov[:, TH, TH]
        return np.degrees(np.sqrt(np.maximum(np.trace(C, axis1=1, axis2=2) - np.einsum("ki,kij,kj->k", up, C, up), 0) / 2))

    def sigma_heading(self):
        up = self.R[:, 2, :]
        return np.degrees(np.sqrt(np.einsum("ki,kij,kj->k", up, self.cov[:, TH, TH], up)))


def between(w, a, bg, ba, sg, h):
    """The samples (K, M, 3) between two nodes as one turn and one push, and how both change with the biases."""
    K = len(w)
    dR, dv = np.broadcast_to(np.eye(3), (K, 3, 3)).copy(), np.zeros((K, 3))
    Jg, Js, Va, Vg, Vs = (np.zeros((K, 3, 3)) for _ in range(5))
    eye = np.eye(3)
    for i in range(w.shape[1]):
        rate = w[:, i] * (1 + sg) - bg
        half = dR @ rot.exp(rate * h / 2)
        f = a[:, i] - ba
        dv += np.einsum("kij,kj->ki", half, f) * h
        Va += half * h
        F = half @ rot.skew(f)
        Vg += F @ Jg * h
        Vs += F @ Js * h
        step = rot.exp(rate * h)
        back = np.swapaxes(step, 1, 2)
        dR = dR @ step
        Jg = back @ Jg + eye * h
        Js = back @ Js - eye * (w[:, i, :, None] * h)
    return dR, dv, Jg, Js, Va, Vg, Vs


def solve(D, B, g):
    """Block tridiagonal: D (K,n,n) on the diagonal, B (K-1,n,n) above it. Returns the step and each node's covariance."""
    K = len(g)
    S_inv, y = np.empty_like(D), np.empty_like(g)
    S, r = D[0], g[0]
    for k in range(K):
        S_inv[k] = np.linalg.inv(S)
        y[k] = r
        if k < K - 1:
            W = B[k].T @ S_inv[k]
            S = D[k + 1] - W @ B[k]
            r = g[k + 1] - W @ y[k]
    x, cov = np.empty_like(g), np.empty_like(D)
    x[-1], cov[-1] = S_inv[-1] @ y[-1], S_inv[-1]
    for k in range(K - 2, -1, -1):
        U = S_inv[k] @ B[k]
        x[k] = S_inv[k] @ y[k] - U @ x[k + 1]
        cov[k] = S_inv[k] + U @ cov[k + 1] @ U.T
    return x, cov


def at(t, x, when):
    return np.stack([np.interp(when, t, c) for c in x.T], 1)


def smooth(flight, delay=0.0, noise=None, keep=None, iterations=12, tol=1e-5, use_gps=True, extra=None, start=None):
    """`delay`: s from a GPS measurement to its quickest arrival. `keep`: which GPS reports to use. `extra` gives more pulls: D, g, cost."""
    noise = noise or Noise()
    h = DT / M
    K = int((flight.t[-1] - flight.t[0] - 0.05) / DT)
    nodes = flight.t[0] + 0.02 + np.arange(K) * DT
    fine = (nodes[:-1, None] + (np.arange(M) + 0.5) * h).ravel()
    w = at(flight.t, flight.raw, fine).reshape(K - 1, M, 3)
    a = at(flight.t - ACC_DELAY, flight.acc, fine).reshape(K - 1, M, 3)
    hole = np.interp(nodes[:-1] + DT / 2, flight.t[:-1], np.diff(flight.t)) > 0.003

    first = np.clip(np.searchsorted(flight.t, nodes), 0, len(flight.t) - 1)
    R = flight.R[first].copy() if start is None else start.R.copy()
    v, p, bg, ba, sg = (np.zeros((K, 3)) for _ in range(5))
    if use_gps:
        gt = flight.gps.t - delay
        ok = (gt > nodes[0]) & (gt < nodes[-1] - DT)
        if keep is not None:
            ok &= keep
        gt, gv, gp = gt[ok], flight.gps.vel[ok], flight.gps.pos[ok]
        j = ((gt - nodes[0]) / DT).astype(int)
        u = ((gt - nodes[j]) / DT)[:, None]
        v, p = at(gt, gv, nodes), at(gt, gp, nodes)
    if start is not None:
        v, p, bg, ba, sg = start.vel.copy(), start.pos.copy(), start.gyro_bias.copy(), start.acc_bias.copy(), start.scale.copy()

    size = np.abs(w).mean(1) * DT
    turned = np.sqrt(noise.turn**2 * DT + (noise.skewed * np.linalg.norm(size, axis=1)) ** 2 + (hole * np.radians(1.0)) ** 2)
    pushed = np.sqrt(noise.push**2 * DT + (noise.shake * np.linalg.norm(a.mean(1), axis=1) * DT) ** 2 + (hole * 0.1) ** 2)
    drift = np.sqrt(DT)
    before = None
    for _ in range(iterations):
        dR, dv, Jg, Js, Va, Vg, Vs = between(w, a, bg[:-1], ba[:-1], sg[:-1], h)
        Rt = np.swapaxes(R[:-1], 1, 2)
        r_th = rot.log(np.swapaxes(dR, 1, 2) @ Rt @ R[1:])
        seen = np.einsum("kij,kj->ki", Rt, v[1:] - v[:-1] + UP * DT)
        r_v = seen - dv
        r_p = p[1:] - p[:-1] - (v[1:] + v[:-1]) * DT / 2
        rows = 18
        J0, J1, r = np.zeros((K - 1, rows, N)), np.zeros((K - 1, rows, N)), np.zeros((K - 1, rows))
        eye = np.eye(3)
        J0[:, 0:3, TH], J1[:, 0:3, TH] = -np.swapaxes(R[1:], 1, 2) @ R[:-1], eye + rot.skew(r_th) / 2
        J0[:, 0:3, BG], J0[:, 0:3, SG] = Jg, Js
        J0[:, 3:6, TH], J0[:, 3:6, V], J1[:, 3:6, V] = rot.skew(seen), -Rt, Rt
        J0[:, 3:6, BA], J0[:, 3:6, BG], J0[:, 3:6, SG] = Va, -Vg, -Vs
        J0[:, 6:9, P], J1[:, 6:9, P], J0[:, 6:9, V], J1[:, 6:9, V] = -eye, eye, -eye * DT / 2, -eye * DT / 2
        r[:, 0:3], r[:, 3:6], r[:, 6:9] = r_th, r_v, r_p
        W = np.zeros((K - 1, rows))
        W[:, 0:3], W[:, 3:6], W[:, 6:9] = 1 / turned[:, None] ** 2, 1 / pushed[:, None] ** 2, 1 / 0.002**2
        for n, (block, x, s) in enumerate(((BG, bg, noise.gyro_drift), (BA, ba, noise.acc_drift), (SG, sg, 1e-5))):
            at_ = slice(9 + 3 * n, 12 + 3 * n)
            J0[:, at_, block], J1[:, at_, block], r[:, at_] = -eye, eye, x[1:] - x[:-1]
            W[:, at_] = 1 / (s * drift) ** 2
        D, B, g = np.zeros((K, N, N)), np.einsum("kri,kr,krj->kij", J0, W, J1), np.zeros((K, N))
        D[:-1] += np.einsum("kri,kr,krj->kij", J0, W, J0)
        D[1:] += np.einsum("kri,kr,krj->kij", J1, W, J1)
        g[:-1] -= np.einsum("kri,kr,kr->ki", J0, W, r)
        g[1:] -= np.einsum("kri,kr,kr->ki", J1, W, r)
        cost = (W * r**2).sum()
        for block, x, s in ((BG, bg, noise.gyro_bias), (BA, ba, noise.acc_bias), (SG, sg, noise.scale)):
            D[0, block, block] += eye / s**2
            g[0, block] -= x[0] / s**2
            cost += (x[0] ** 2).sum() / s**2
        D[0, TH, TH] += eye / np.radians(180) ** 2
        D[0, P, P] += eye / 100**2
        D[0, V, V] += eye / 10**2
        if use_gps:
            hard = np.linalg.norm(at(nodes[:-1], np.einsum("kij,kj->ki", R[:-1], a.mean(1) - ba[:-1]) - UP, gt), axis=1)
            left = []
            for block, x, y, s in (
                (V, v, gv, np.sqrt(np.array(noise.vel) ** 2 + (noise.vel_acc * hard[:, None]) ** 2)),
                (P, p, gp, np.broadcast_to(noise.pos, gp.shape)),
            ):
                e = x[j] * (1 - u) + x[j + 1] * u - y
                z = e / s
                far = np.linalg.norm(z, axis=1) / np.sqrt(3)
                k = np.minimum(1, noise.trust / np.maximum(far, 1e-9))[:, None] ** 2 / s**2
                for which, mine in ((j, 1 - u), (j + 1, u)):
                    np.add.at(D, (which[:, None], np.arange(N)[block], np.arange(N)[block]), k * mine**2)
                    np.add.at(g, (which[:, None], np.arange(N)[block]), -k * mine * e)
                np.add.at(B, (j[:, None], np.arange(N)[block], np.arange(N)[block]), k * u * (1 - u))
                cost += (k * e**2).sum()
                left.append((-e, -z))
        if extra is not None:
            more_D, more_g, more = extra(nodes, R, v, p, bg, ba, a)
            D, g, cost = D + more_D, g + more_g, cost + more
        x, cov = solve(D, B, g)
        R = R @ rot.exp(x[:, TH])
        v, p, bg, ba, sg = v + x[:, V], p + x[:, P], bg + x[:, BG], ba + x[:, BA], sg + x[:, SG]
        if before is not None and abs(before - cost) < tol * cost:
            break
        before = cost
    acc = np.einsum("kij,kj->ki", R[:-1], a.mean(1) - ba[:-1]) - UP
    none = np.zeros((0, 3))
    vel_error, vel_left, pos_error = (*left[0], left[1][0]) if use_gps else (none, none, none)
    return Truth(nodes, R, v, p, np.vstack([acc, acc[-1:]]), bg, ba, sg, cov, vel_left, vel_error, pos_error, float(cost))
