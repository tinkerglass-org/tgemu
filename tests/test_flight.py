#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Checks for parts/flight_quad.py, with one deliberate break per model part."""

import math
import struct
from unittest import mock

from chain.paths import ROOT
from parts import flight_quad as fq

G = 9.80665


def near(a, b, tol=1e-3):
    return abs(a - b) <= tol


def require(cond, text):
    if not cond:
        raise AssertionError(text)


def check_case(name, good, broken):
    good()
    try:
        broken()
    except AssertionError as error:
        print(f"ok   {name}: deliberate break caught ({error})")
        return
    raise AssertionError(f"{name}: deliberate break was not caught")


def freefall():
    quad = fq.Quad({"gust_mps": 0.0, "drag_1s": 0.0, "wind_mps": 0.0, "motor_tau_s": 0.0})
    quad.pos = [0.0, 0.0, 100.0]
    quad.vel = [0.0, 0.0, 0.0]
    quad.grounded = False
    quad.step(0.01, [0.0, 0.0, 0.0, 0.0])
    require(nearly_zero(quad.specific_world), "free fall specific force is not zero")
    require(near(quad.vel[2], -G * 0.01, 1e-4), "free fall velocity")
    require(quad.specific_world[2] == 0.0 or abs(quad.specific_world[2]) < 1e-9, "free fall z")


def nearly_zero(v):
    return math.sqrt(sum(x * x for x in v)) < 1e-9


def hover(settings=None, patch=None):
    settings = {"gust_mps": 0.0, "drag_1s": 0.0, "wind_mps": 0.0, "motor_tau_s": 0.0, **(settings or {})}
    quad = fq.Quad(settings)
    quad.pos = [0.0, 0.0, 100.0]
    quad.grounded = False
    quad.motors = [fq.HOVER_MOTOR] * 4
    if patch:
        with patch:
            quad.step(0.01, [fq.HOVER_MOTOR] * 4)
    else:
        quad.step(0.01, [fq.HOVER_MOTOR] * 4)
    return quad


def test_freefall():
    def broken():
        with mock.patch.object(fq, "G", 0.0):
            freefall()

    check_case("free fall 0 g", freefall, broken)


def test_hover():
    def good():
        quad = hover()
        force = math.sqrt(sum(v * v for v in quad.specific_world))
        require(near(force, G, 0.02), f"hover specific force {force}")

    def broken():
        quad = hover(patch=mock.patch.object(fq, "T_PER_MOTOR", fq.T_PER_MOTOR * 0.88))
        force = math.sqrt(sum(v * v for v in quad.specific_world))
        require(near(force, G, 0.02), f"hover specific force {force}")

    check_case("hover 1 g", good, broken)


def test_banked_turn():
    def good():
        roll = math.radians(45.0)
        quad = fq.Quad({"gust_mps": 0.0, "drag_1s": 0.0, "wind_mps": 0.0, "motor_tau_s": 0.0})
        quad.pos = [0.0, 0.0, 100.0]
        quad.grounded = False
        quad.q = fq.quat_from_euler(roll, 0.0, 0.0)
        quad.motors = [fq.HOVER_MOTOR * math.sqrt(2.0)] * 4
        quad.step(0.001, [quad.motors[0]] * 4)
        body = fq.quat_rotate_inv(quad.q, quad.specific_world)
        require(near(math.degrees(roll), 45.0), "roll setup")
        require(body[0] < 1e-6 and body[1] < 1e-6, f"specific force is off body z: {body}")
        require(near(body[2], G * math.sqrt(2.0), 0.05), f"45 deg turn g {body[2]}")

    def broken():
        with mock.patch.object(fq, "quat_rotate", lambda q, v: v):
            good()

    check_case("steady 45 deg turn 1.41 g along body axis", good, broken)


def test_thrust_axis():
    def good():
        quad = fq.Quad({"gust_mps": 0.0, "drag_1s": 0.0, "wind_mps": 0.0, "motor_tau_s": 0.0})
        quad.pos = [0.0, 0.0, 100.0]
        quad.grounded = False
        quad.q = fq.quat_from_euler(0.0, math.radians(30.0), math.pi / 2)
        quad.motors = [fq.HOVER_MOTOR / math.cos(math.radians(30.0))] * 4
        quad.step(0.001, [quad.motors[0]] * 4)
        require(quad.specific_world[0] > 0.2 * G, "tilted thrust does not push forward")
        require(near(quad.specific_world[2], G, 0.05), "vertical thrust not derived from body axis")

    def broken():
        quad = fq.Quad({"gust_mps": 0.0, "drag_1s": 0.0, "wind_mps": 0.0, "motor_tau_s": 0.0})
        quad.pos = [0.0, 0.0, 100.0]
        quad.grounded = False
        quad.q = fq.quat_from_euler(0.0, math.radians(30.0), math.pi / 2)
        quad.motors = [fq.HOVER_MOTOR] * 4
        quad.step(0.001, [quad.motors[0]] * 4)
        require(near(quad.specific_world[2], G, 0.05), "vertical thrust not derived from body axis")

    check_case("thrust along body axis", good, broken)


def test_drag():
    def good():
        v = 15.0
        tilt = math.degrees(math.atan2(fq.DRAG_1S * v, G))
        require(25.0 <= tilt <= 35.0, f"15 m/s level tilt {tilt:.1f} deg")
        quad = fq.Quad({"gust_mps": 0.0, "drag_1s": fq.DRAG_1S, "wind_mps": 0.0, "motor_tau_s": 0.0})
        quad.pos = [0.0, 0.0, 100.0]
        quad.grounded = False
        quad.vel = [0.0, v, 0.0]
        quad.motors = [fq.HOVER_MOTOR * 1.2] * 4
        quad.step(0.001, [quad.motors[0]] * 4)
        require(quad.specific_world[1] < -4.0, f"no drag force at {v} m/s: {quad.specific_world}")

    def broken():
        with mock.patch.object(fq, "DRAG_1S", 0.08):
            good()

    check_case("drag at 15 m/s gives 25-35 deg level tilt", good, broken)


def test_motor_lag():
    def good():
        quad = fq.Quad({"gust_mps": 0.0, "drag_1s": 0.0, "wind_mps": 0.0, "motor_tau_s": 0.05})
        quad.pos = [0.0, 0.0, 100.0]
        quad.grounded = False
        quad.step(0.05, [1.0, 1.0, 1.0, 1.0])
        require(0.5 < quad.motors[0] < 0.72, f"motor lag one tau: {quad.motors[0]}")
        require(quad.motors[0] < 0.99, "motor jumped to command")

    def broken():
        quad = fq.Quad({"gust_mps": 0.0, "drag_1s": 0.0, "wind_mps": 0.0, "motor_tau_s": 0.0})
        quad.pos = [0.0, 0.0, 100.0]
        quad.grounded = False
        quad.step(0.05, [1.0, 1.0, 1.0, 1.0])
        require(0.5 < quad.motors[0] < 0.72, f"motor lag one tau: {quad.motors[0]}")

    check_case("motor lag", good, broken)


def test_wind_and_gusts():
    def good():
        quad = fq.Quad({"wind_mps": 6.0, "wind_from_deg": 180.0, "gust_mps": 0.0})
        quad.update_wind(0.01)
        require(near(quad.wind[0], 0.0, 1e-9) and near(quad.wind[1], 6.0, 1e-9), f"mean wind {quad.wind}")
        gust = fq.Quad({"wind_mps": 0.0, "gust_mps": 1.0, "gust_tau_s": 0.2, "seed": 3})
        seen = []
        for _ in range(200):
            gust.update_wind(0.01)
            seen.append(list(gust.gust))
        rms = math.sqrt(sum(sum(x * x for x in v) for v in seen) / len(seen))
        require(rms > 0.15, f"no gust: rms {rms}")
        again = fq.Quad({"wind_mps": 0.0, "gust_mps": 1.0, "gust_tau_s": 0.2, "seed": 3})
        replay = []
        for _ in range(200):
            again.update_wind(0.01)
            replay.append(list(again.gust))
        require(seen == replay, "seed does not repeat gusts")

    def broken():
        with mock.patch.object(fq.random.Random, "gauss", return_value=0.0):
            good()

    check_case("wind mean and first-order gusts", good, broken)


def test_ground():
    def good():
        quad = fq.Quad({"gust_mps": 0.0, "drag_1s": 0.0, "wind_mps": 0.0, "motor_tau_s": 0.0})
        quad.step(0.01, [0.0, 0.0, 0.0, 0.0])
        require(quad.on_ground() and quad.pos[2] == 0.0, "ground clamp")
        require(near(quad.specific_world[2], G, 1e-6), f"ground specific force {quad.specific_world}")
        quad.step(0.01, [0.9, 0.9, 0.9, 0.9])
        require(not quad.on_ground() and quad.pos[2] > 0.0, "lift off")
        held = fq.Quad({"gust_mps": 0.0, "drag_1s": 0.0, "wind_mps": 0.0, "motor_tau_s": 0.0})
        before = list(held.q)
        held.step(0.01, [0.45, 0.45, 0.1, 0.1])
        require(held.on_ground() and list(held.q) == before, "ground let the quad rotate")

    def broken():
        with mock.patch.object(fq, "G", 0.0):
            good()

    check_case("ground contact and normal force", good, broken)


def old_sight_q(roll, pitch, yaw):
    cr, sr = math.cos(roll / 2), math.sin(roll / 2)
    cp, sp = math.cos(-pitch / 2), math.sin(-pitch / 2)
    cy, sy = math.cos(yaw / 2), math.sin(yaw / 2)
    return (cr * cp * cy + sr * sp * sy, sr * cp * cy - cr * sp * sy, cr * sp * cy + sr * cp * sy, cr * cp * sy - sr * sp * cy)


def test_sight_quat():
    def good():
        for roll, pitch, yaw in ((0.0, 0.0, 0.0), (0.2, -0.1, 1.0), (-1.2, 0.4, -2.1)):
            q = fq.sight_quat(fq.quat_from_euler(roll, pitch, yaw))
            old = old_sight_q(roll, pitch, yaw)
            require(all(near(a, b, 2e-6) for a, b in zip(q, old, strict=True)), f"sight quaternion {roll, pitch, yaw}: {q} vs {old}")
            back = fq.euler(fq.quat_from_euler(roll, pitch, yaw))
            require(
                near(back[0], roll, 1e-6)
                and near(back[1], pitch, 1e-6)
                and near(math.remainder(back[2] - yaw + math.pi, math.tau) - math.pi, 0.0, 1e-6),
                f"euler round trip {roll, pitch, yaw} -> {back}",
            )
        upright = fq.quat_rotate(fq.sight_quat(fq.quat_from_euler(0.0, 0.0, 0.0)), (0.0, 0.0, -1.0))
        inverted = fq.quat_rotate(fq.sight_quat(fq.quat_from_euler(math.pi, 0.0, 0.0)), (0.0, 0.0, -1.0))
        require(
            near(upright[2], -1.0, 1e-6) and near(inverted[2], 1.0, 1e-6), f"camera body-up in NED upright {upright}, inverted {inverted}"
        )

    def broken():
        with mock.patch.object(fq, "ENU_NED", (1.0, 0.0, 0.0, 0.0)):
            good()

    check_case("sight quaternion and Euler round trip", good, broken)


def sensor(seed=7, **overrides):
    settings = {"seed": seed, **overrides}
    return fq.Sensors(settings, seed)


def rms(values):
    return math.sqrt(sum(v * v for v in values) / max(1, len(values)))


def test_gyro_bias_drift():
    def good():
        s = sensor(gyro_bias_dps=1.0, gyro_noise_dps=0.0, gyro_vib_dps=0.0, gyro_drift_dps=0.0, gyro_scale=0.0, gyro_misalign_deg=0.0)
        out = s.gyro([0.0, 0.0, 0.0], 0.0, 0.01)
        require(math.sqrt(sum(v * v for v in out)) > 0.005, f"no gyro bias: {out}")
        d = sensor(gyro_bias_dps=0.0, gyro_noise_dps=0.0, gyro_vib_dps=0.0, gyro_drift_dps=5.0, gyro_scale=0.0, gyro_misalign_deg=0.0)
        values = [d.gyro([0.0, 0.0, 0.0], 0.0, 0.1)[0] for _ in range(100)]
        require(max(abs(v) for v in values) > 0.02, "no gyro drift")
        require(len({round(v, 5) for v in values}) > 5, "gyro drift does not walk")

    def broken():
        s = sensor(gyro_bias_dps=0.0, gyro_noise_dps=0.0, gyro_vib_dps=0.0, gyro_drift_dps=0.0, gyro_scale=0.0, gyro_misalign_deg=0.0)
        out = s.gyro([0.0, 0.0, 0.0], 0.0, 0.01)
        require(math.sqrt(sum(v * v for v in out)) > 0.005, f"no gyro bias: {out}")

    check_case("gyro bias and drift", good, broken)


def test_gyro_scale_misalign():
    def good():
        s = sensor(gyro_bias_dps=0.0, gyro_noise_dps=0.0, gyro_vib_dps=0.0, gyro_drift_dps=0.0, gyro_scale=0.2, gyro_misalign_deg=0.0)
        out = s.gyro([1.0, 0.0, 0.0], 0.0, 0.01)
        require(max(abs(out[i] - [1.0, 0.0, 0.0][i]) for i in range(3)) > 0.01, f"no gyro scale error: {out}")
        m = sensor(gyro_bias_dps=0.0, gyro_noise_dps=0.0, gyro_vib_dps=0.0, gyro_drift_dps=0.0, gyro_scale=0.0, gyro_misalign_deg=20.0)
        out = m.gyro([0.0, 0.0, 1.0], 0.0, 0.01)
        require(abs(out[0]) + abs(out[1]) > 0.05, f"no gyro misalignment: {out}")

    def broken():
        s = sensor(gyro_bias_dps=0.0, gyro_noise_dps=0.0, gyro_vib_dps=0.0, gyro_drift_dps=0.0, gyro_scale=0.0, gyro_misalign_deg=0.0)
        out = s.gyro([1.0, 0.0, 0.0], 0.0, 0.01)
        require(max(abs(out[i] - [1.0, 0.0, 0.0][i]) for i in range(3)) > 0.01, f"no gyro scale error: {out}")

    check_case("gyro scale and misalignment", good, broken)


def test_gyro_vibration():
    def good():
        s = sensor(gyro_bias_dps=0.0, gyro_noise_dps=0.0, gyro_drift_dps=0.0, gyro_scale=0.0, gyro_misalign_deg=0.0, gyro_vib_dps=8.0)
        idle = [s.gyro([0.0, 0.0, 0.0], 0.0, 0.005)[0] for _ in range(100)]
        full = [s.gyro([0.0, 0.0, 0.0], 1.0, 0.005)[0] for _ in range(100)]
        half = [s.gyro([0.0, 0.0, 0.0], 0.5, 0.005)[0] for _ in range(100)]
        require(rms(idle) < 1e-9, "vibration at zero motor")
        require(rms(full) > 0.02, f"no motor-speed gyro vibration: rms {rms(full)}")
        require(rms(half) < rms(full) * 1.1, "vibration does not follow motor speed")

    def broken():
        s = sensor(gyro_bias_dps=0.0, gyro_noise_dps=0.0, gyro_drift_dps=0.0, gyro_scale=0.0, gyro_misalign_deg=0.0, gyro_vib_dps=0.0)
        full = [s.gyro([0.0, 0.0, 0.0], 1.0, 0.005)[0] for _ in range(100)]
        require(rms(full) > 0.02, f"no motor-speed gyro vibration: rms {rms(full)}")

    check_case("gyro motor-speed vibration", good, broken)


def test_accel_offset_vibration_clip():
    base = {"accel_bias_forward_mps2": 0.0, "accel_bias_left_mps2": 0.0, "accel_bias_up_mps2": 0.0, "accel_delay_s": 0.0}

    def good():
        s = sensor(accel_offset_mps2=1.0, accel_noise_mps2=0.0, accel_vib_mps2=0.0, **base)
        out = s.accel([0.0, 0.0, 0.0], 0.0, 0.01)
        require(math.sqrt(sum(v * v for v in out)) > 0.1, f"no accelerometer offset: {out}")
        d = fq.Sensors({}, 1)
        require(
            0.15 < d.accel_offset[0] < 0.45 and d.accel_offset[1] < 0.0 and d.accel_offset[2] < 0.0,
            f"default forward/left/up accelerometer bias {d.accel_offset}",
        )
        v = sensor(accel_offset_mps2=0.0, accel_noise_mps2=0.0, accel_vib_mps2=2.0, **base)
        idle = [v.accel([0.0, 0.0, 0.0], 0.0, 0.005)[0] for _ in range(100)]
        full = [v.accel([0.0, 0.0, 0.0], 1.0, 0.005)[0] for _ in range(100)]
        require(rms(idle) < 1e-9 and rms(full) > 0.02, f"no accelerometer vibration: {rms(full)}")
        c = sensor(accel_offset_mps2=0.0, accel_noise_mps2=0.0, accel_vib_mps2=0.0, accel_limit_g=2.0, **base)
        clipped = c.accel([100.0, 0.0, -100.0], 0.0, 0.01)
        require(near(clipped[0], 2.0 * G, 1e-6) and near(clipped[2], -2.0 * G, 1e-6), f"accelerometer clipping: {clipped}")

    def broken():
        c = sensor(accel_offset_mps2=0.0, accel_noise_mps2=0.0, accel_vib_mps2=0.0, accel_limit_g=1000.0, **base)
        clipped = c.accel([100.0, 0.0, -100.0], 0.0, 0.01)
        require(near(clipped[0], 2.0 * G, 1e-6) and near(clipped[2], -2.0 * G, 1e-6), f"accelerometer clipping: {clipped}")

    check_case("accelerometer offset, vibration and clipping", good, broken)


def test_gps_delay():
    def good():
        s = sensor(gps_pos_m=0.0, gps_alt_m=0.0, gps_vel_mps=0.0, gps_course_noise_deg=0.0, gps_delay_s=0.5)
        s.gps(0.0, 0.0, 0.0, 0.0, 0.0, [0.0, 0.0, 0.0])
        first = s.gps(1.0, 1.0, 10.0, 0.0, 0.0, [0.0, 0.0, 0.0])
        require(near(first[0], 0.0, 1e-6), f"gps delay did not hold position: {first}")
        immediate = sensor(gps_pos_m=0.0, gps_alt_m=0.0, gps_vel_mps=0.0, gps_course_noise_deg=0.0, gps_delay_s=0.0)
        immediate.gps(0.0, 0.0, 0.0, 0.0, 0.0, [0.0, 0.0, 0.0])
        require(near(immediate.gps(1.0, 1.0, 10.0, 0.0, 0.0, [0.0, 0.0, 0.0])[0], 10.0, 1e-6), "zero delay is not immediate")

    def broken():
        s = sensor(gps_pos_m=0.0, gps_alt_m=0.0, gps_vel_mps=0.0, gps_course_noise_deg=0.0, gps_delay_s=0.0)
        s.gps(0.0, 0.0, 0.0, 0.0, 0.0, [0.0, 0.0, 0.0])
        first = s.gps(1.0, 1.0, 10.0, 0.0, 0.0, [0.0, 0.0, 0.0])
        require(near(first[0], 0.0, 1e-6), f"gps delay did not hold position: {first}")

    check_case("GPS delay", good, broken)


def test_gps_wander_noise():
    def good():
        s = sensor(gps_pos_m=0.8, gps_alt_m=0.3, gps_vel_mps=0.2, gps_course_noise_deg=0.0, gps_pos_tau_s=2.0, gps_delay_s=0.0)
        errors = []
        for i in range(100):
            out = s.gps(i * 0.1, 0.1, 100.0, 20.0, 5.0, [1.0, 2.0, 0.0])
            errors.append(out[0] - 100.0)
        require(rms(errors) > 0.1 and rms(errors) < 4.0, f"gps wander rms {rms(errors)}")
        v = sensor(gps_pos_m=0.0, gps_alt_m=0.0, gps_vel_mps=0.3, gps_course_noise_deg=0.0, gps_delay_s=0.0)
        vels = []
        for i in range(100):
            out = v.gps(i * 0.1, 0.1, 0.0, 0.0, 0.0, [1.0, 2.0, 0.0])
            vels.append(out[3][0] - 1.0)
        require(rms(vels) > 0.1, f"gps velocity noise rms {rms(vels)}")

    def broken():
        s = sensor(gps_pos_m=0.0, gps_alt_m=0.0, gps_vel_mps=0.0, gps_course_noise_deg=0.0, gps_delay_s=0.0)
        errors = [s.gps(i * 0.1, 0.1, 100.0, 20.0, 5.0, [1.0, 2.0, 0.0])[0] - 100.0 for i in range(20)]
        require(rms(errors) > 0.1, f"gps wander rms {rms(errors)}")

    check_case("GPS wander and velocity noise", good, broken)


def test_gps_satellite_loss():
    def good():
        s = sensor(gps_pos_m=0.0, gps_alt_m=0.0, gps_vel_mps=0.0, gps_delay_s=0.0, gps_sat_loss_after_s=5.0, gps_sat_loss_s=2.0)
        require(s.gps(0.0, 0.0, 0.0, 0.0, 0.0, [0.0, 0.0, 0.0])[4], "fix missing before loss")
        require(not s.gps(5.0, 1.0, 0.0, 0.0, 0.0, [0.0, 0.0, 0.0])[4], "fix during satellite loss")
        require(s.gps(7.5, 1.0, 0.0, 0.0, 0.0, [0.0, 0.0, 0.0])[4], "fix after satellite loss")

    def broken():
        s = sensor(gps_pos_m=0.0, gps_alt_m=0.0, gps_vel_mps=0.0, gps_delay_s=0.0, gps_sat_loss_after_s=0.0, gps_sat_loss_s=2.0)
        require(not s.gps(5.0, 1.0, 0.0, 0.0, 0.0, [0.0, 0.0, 0.0])[4], "fix during satellite loss")

    check_case("GPS satellite loss", good, broken)


def test_gps_course_noise():
    def good():
        def spread(speed):
            s = sensor(gps_pos_m=0.0, gps_alt_m=0.0, gps_vel_mps=0.0, gps_delay_s=0.0, gps_course_noise_deg=30.0)
            angles = []
            for i in range(200):
                out = s.gps(i * 0.05, 0.05, 0.0, 0.0, 0.0, [speed, 0.0, 0.0])
                vx, vy = out[3][0], out[3][1]
                angles.append(math.atan2(vy, vx))
            return rms(angles)

        low, high = spread(0.3), spread(10.0)
        require(low > 0.05, f"no low-speed GPS course noise: {low}")
        require(high < 1e-6, f"high-speed GPS course still noisy: {high}")

    def broken():
        s = sensor(gps_pos_m=0.0, gps_alt_m=0.0, gps_vel_mps=0.0, gps_delay_s=0.0, gps_course_noise_deg=0.0)
        angles = []
        for i in range(20):
            out = s.gps(i * 0.05, 0.05, 0.0, 0.0, 0.0, [0.3, 0.0, 0.0])
            angles.append(math.atan2(out[3][1], out[3][0]))
        require(rms(angles) > 0.05, f"no low-speed GPS course noise: {rms(angles)}")

    check_case("GPS course noise at low speed", good, broken)


def test_accel_delay():
    def good():
        s = sensor(
            accel_bias_forward_mps2=0.0,
            accel_bias_left_mps2=0.0,
            accel_bias_up_mps2=0.0,
            accel_offset_mps2=0.0,
            accel_noise_mps2=0.0,
            accel_vib_mps2=0.0,
            accel_delay_s=0.05,
        )
        require(near(s.accel([0.0, 0.0, 0.0], 0.0, 0.01)[0], 0.0, 1e-9), "delay initial")
        early = [s.accel([10.0, 0.0, 0.0], 0.0, 0.01)[0] for _ in range(3)]
        require(all(near(v, 0.0, 1e-9) for v in early), f"accelerometer was not delayed: {early}")
        late = [s.accel([10.0, 0.0, 0.0], 0.0, 0.01)[0] for _ in range(4)]
        require(near(late[-1], 10.0, 1e-9), f"accelerometer never arrived: {late}")

    def broken():
        s = sensor(
            accel_bias_forward_mps2=0.0,
            accel_bias_left_mps2=0.0,
            accel_bias_up_mps2=0.0,
            accel_offset_mps2=0.0,
            accel_noise_mps2=0.0,
            accel_vib_mps2=0.0,
            accel_delay_s=0.0,
        )
        s.accel([0.0, 0.0, 0.0], 0.0, 0.01)
        early = s.accel([10.0, 0.0, 0.0], 0.0, 0.01)[0]
        require(near(early, 0.0, 1e-9), f"accelerometer was not delayed: {early}")

    check_case("accelerometer delay", good, broken)


def test_gps_slip():
    def good():
        s = sensor(
            gps_pos_m=0.0,
            gps_alt_m=0.0,
            gps_vel_mps=0.05,
            gps_course_noise_deg=0.0,
            gps_delay_s=0.0,
            gps_vel_hard_mps=1.5,
            gps_slip_mps=4.5,
            gps_slip_s=1.0,
            gps_slip_prob=0.2,
            seed=7,
        )
        s.accel([0.0, 0.0, 3.0 * G], 0.0, 0.01)
        speeds = []
        for i in range(80):
            out = s.gps(i * 0.1, 0.1, 0.0, 0.0, 0.0, [0.0, 0.0, 0.0])
            speeds.append(math.hypot(out[3][0], out[3][1]))
        require(rms(speeds) > 1.0, f"no hard-turn GPS velocity noise: rms {rms(speeds)}")
        require(max(speeds) > 3.0, f"no GPS velocity slip: max {max(speeds)}")

    def broken():
        s = sensor(
            gps_pos_m=0.0,
            gps_alt_m=0.0,
            gps_vel_mps=0.05,
            gps_course_noise_deg=0.0,
            gps_delay_s=0.0,
            gps_vel_hard_mps=0.05,
            gps_slip_mps=4.5,
            gps_slip_s=1.0,
            gps_slip_prob=0.0,
            seed=7,
        )
        s.accel([0.0, 0.0, 3.0 * G], 0.0, 0.01)
        speeds = [math.hypot(*(s.gps(i * 0.1, 0.1, 0.0, 0.0, 0.0, [0.0, 0.0, 0.0])[3][:2])) for i in range(80)]
        require(rms(speeds) > 1.0, f"no hard-turn GPS velocity noise: rms {rms(speeds)}")

    check_case("GPS hard-turn velocity noise and slips", good, broken)


def test_baro_propwash():
    def good():
        clean = sensor(baro_noise_m=0.0, baro_propwash_m=2.0)
        for _ in range(50):
            clean.baro_pressure(100.0, 0.0, 0.0, 0.1)
        require(near(clean.baro_pressure(100.0, 0.0, 0.0, 0.1), fq.pressure_at_altitude(100.0), 1e-6), "baro noise without motors")
        wash = sensor(baro_noise_m=0.0, baro_propwash_m=2.0)
        values = []
        for _ in range(100):
            pressure = wash.baro_pressure(100.0, 0.6, -2.0, 0.05)
            values.append(abs(pressure - fq.pressure_at_altitude(100.0)))
        require(max(values) > 0.5 and rms(values) > 0.1, f"no baro prop wash: {rms(values)}")
        noisy = sensor(baro_noise_m=0.8, baro_propwash_m=0.0)
        pressures = [noisy.baro_pressure(100.0, 0.0, 0.0, 0.1) for _ in range(100)]
        require(
            len({round(v, 6) for v in pressures}) > 5 and rms([p - fq.pressure_at_altitude(100.0) for p in pressures]) > 0.05,
            "no baro noise",
        )

    def broken():
        wash = sensor(baro_noise_m=0.0, baro_propwash_m=0.0)
        values = [abs(wash.baro_pressure(100.0, 0.6, -2.0, 0.05) - fq.pressure_at_altitude(100.0)) for _ in range(100)]
        require(max(values) > 0.5 and rms(values) > 0.1, f"no baro prop wash: {rms(values)}")

    check_case("barometer noise and prop wash", good, broken)


def test_compass():
    """The heading in the packet, which is all Betaflight's compass has, against the true one all the way round."""

    def errors(settings):
        out = []
        for heading in range(0, 360, 10):
            flight = fq.Flight({"seed": 3, "yaw0_deg": heading, **settings}, 0.0)
            w, x, y, z = (struct.unpack("<18d", flight.packet(1.0))[k] for k in range(7, 11))
            plain = struct.unpack("<18d", fq.Flight({"seed": 3, "yaw0_deg": heading}, 0.0).packet(1.0))[7:11]
            turn = 2 * math.acos(min(1.0, abs(w * plain[0] + x * plain[1] + y * plain[2] + z * plain[3])))
            require(near(turn, abs(flight.compass_error()) if settings else 0.0, 1e-5), "the packet does not turn by the compass's error")
            out.append(math.degrees(flight.compass_error()) if settings else 0.0)
        return out

    def good():
        got = errors({"compass": [12, 0.3, 40]})
        swing = math.degrees(math.asin(0.3))
        require(near(max(got), 12 + swing, 0.4) and near(min(got), 12 - swing, 0.4), f"{min(got):.1f} to {max(got):.1f} degrees")
        require(max(map(abs, errors({}))) == 0.0, "an error without the setting")

    def broken():
        with mock.patch.object(fq.Flight, "compass_error", lambda self: math.radians(self.set["compass"][0])):
            good()

    check_case("a compass with iron beside it swings", good, broken)


def test_sensor_defaults():
    def good():
        settings = fq.Sensors.SETTINGS
        require(0.04 <= settings["gyro_bias_dps"] <= 0.1, f"default gyro bias {settings['gyro_bias_dps']}")
        require(0.002 <= settings["gyro_scale"] <= 0.006, f"default gyro scale {settings['gyro_scale']}")
        require(0.04 <= settings["gps_delay_s"] <= 0.08, f"default GPS delay {settings['gps_delay_s']}")
        require(0.2 <= settings["accel_bias_forward_mps2"] <= 0.3, "default forward accelerometer bias")
        require(-0.15 <= settings["accel_bias_left_mps2"] <= -0.05, "default left accelerometer bias")
        require(-0.15 <= settings["accel_bias_up_mps2"] <= -0.05, "default up accelerometer bias")
        require(0.24 <= fq.DRAG_1S <= 0.37, f"default drag {fq.DRAG_1S}")
        wind = fq.Quad({}).mean_wind()
        require(2.4 <= math.hypot(wind[0], wind[1]) <= 3.8, "default wind")
        require("gps_sat_loss_after_s" in settings and "gps_slip_mps" in settings, "satellite loss or slips missing")
        cli = (ROOT / "parts/betaflight.cli").read_text()
        require("set mag_hardware = NONE" in cli, "compass not disabled")
        require("set acc_lpf_hz = 125" in cli, "accelerometer filter not matched to FDM rate")

    def broken():
        with mock.patch.dict(fq.Sensors.SETTINGS, {"gps_delay_s": 0.0}):
            good()

    check_case("measured sensor defaults and no compass", good, broken)


def test_acro_recovery():
    from chain import pilot as pilots

    class Radio:
        born, heard, flight_armed = 0.0, 1.0, True

    def rates(channels):
        return math.radians(70.0 * channels[0] + 600.0 * channels[0] * abs(channels[0])), math.radians(
            70.0 * channels[1] + 600.0 * channels[1] * abs(channels[1])
        )

    def good():
        for roll, pitch in ((0.0, math.pi / 2), (math.pi / 2, 0.0), (math.pi, 0.0), (-1.2, 0.9)):
            q = fq.quat_from_euler(roll, pitch, 0.0)
            pilot = pilots.Pilot(Radio(), lambda **kw: None, settings={"pilot": "freestyle"})
            pilot.quat = list(q)
            pilot.truth = {"roll": roll, "pitch": pitch, "yaw": 0.0, "alt": 35, "on_ground": False}
            pilot.pos = [0.0, 0.0]
            pilot.heading = 0.0
            pilot.alt, pilot.ground_alt, pilot.since, pilot.last_t = 35.0, 0.0, 0.0, 0.0
            before = pilot.body_up_world()[2]
            roll_rate, pitch_rate = rates(pilot.acro_level_channels(0.0, 0.0, 35.0))
            pilot.quat = list(fq.quat_norm(fq.quat_mul(q, fq.quat_exp([roll_rate, pitch_rate, 0.0], 0.05))))
            after = pilot.body_up_world()[2]
            require(after > before, f"recovery did not right roll {roll:.2f} pitch {pitch:.2f}: {before} -> {after}")

    def broken():
        with mock.patch.object(pilots, "stick_for_rate", lambda dps: 0.0):
            good()

    check_case("ACRO recovery rights vertical and inverted attitudes", good, broken)


def test_pilot_modes():
    from chain import pilot as pilots

    def good():
        require(pilots.pilot_mode({"pilot": True}) == "cruise", "pilot=true is not cruise")
        for name in pilots.PILOTS:
            require(pilots.pilot_mode({"pilot": name}) == name, f"pilot mode {name}")
            require(pilots.pilot_mode({"pilot": True, "pilot_mode": name}) == name, f"pilot_mode {name}")

        class Radio:
            born, heard, flight_armed = 0.0, 1.0, True

        p = pilots.made({"pilot": True, "pilot_mode": "long", "wind_mps": 6.0}, Radio(), lambda **kw: None, ground_cycles=2)
        require(
            p.mode == "long" and p.ground_cycles == 2 and p.settings.get("wind_mps") == 6.0, "made did not pass settings or ground cycles"
        )
        recorded = pilots.made({"pilot": "recorded"}, Radio(), lambda **kw: None)
        require(
            isinstance(recorded, pilots.Recorded) and recorded.settings.get("pilot") == "recorded",
            "made did not build Recorded with its settings",
        )
        require(pilots.stick_for_rate(600.0) > 0.9, "600 dps stick fraction")
        try:
            pilots.pilot_mode({"pilot": "warp"})
        except ValueError:
            return
        raise AssertionError("unknown pilot accepted")

    def broken():
        with mock.patch.object(pilots, "stick_for_rate", lambda dps: 0.5):
            require(pilots.stick_for_rate(600.0) > 0.9, "600 dps stick fraction")

    check_case("pilot modes and rate curve", good, broken)


def main():
    test_freefall()
    test_hover()
    test_banked_turn()
    test_thrust_axis()
    test_drag()
    test_motor_lag()
    test_wind_and_gusts()
    test_ground()
    test_sight_quat()
    test_gyro_bias_drift()
    test_gyro_scale_misalign()
    test_gyro_vibration()
    test_accel_offset_vibration_clip()
    test_gps_delay()
    test_gps_wander_noise()
    test_gps_satellite_loss()
    test_gps_course_noise()
    test_accel_delay()
    test_gps_slip()
    test_baro_propwash()
    test_pilot_modes()
    test_acro_recovery()
    test_sensor_defaults()
    test_compass()
    print("all good")


if __name__ == "__main__":
    main()
