# SPDX-License-Identifier: AGPL-3.0-or-later
"""The stick pilot shared by the stand-in radio and EdgeTX: reads truth from the run log and flies.

Modes (setting `pilot` = true/"cruise"/"long"/"freestyle"/"cinematic"/"proximity", or `pilot_mode`):
cruise keeps the old tour, long flies 600 m out and home against wind, freestyle uses ACRO with truth-based
attitude recovery, cinematic is slow sideways/backwards and an orbit with the nose in, proximity is low and
brakes at quick turns. Each takes off in ANGLE, except freestyle's maneuvers, and lands at home.
"""

import asyncio
import contextlib
import json
import math
import pathlib
import time
from typing import Any

from chain.field import metres

G = 9.80665
HOVER = 0.30  # motor fraction where the quad's thrust balances gravity (parts/flight_quad.py)
DRAG_1S = 0.33  # linear drag, 1/s (parts/flight_quad.py); settings drag_1s overrides
VEL_KP = 1.8
VEL_KI = 0.8
VEL_KD = 0.3
ACCEL_MAX = 16.5
# Betaflight PWM mixer: motor fraction = 0.055 + 0.945 * throttle command, and CRSF us maps to
# throttle command (us - 1050) / 950 for the default mincheck (pg/rx.h: rcUsToNorm has a 2.0 range,
# mincheck 1050 -> -0.9; fc/rc.c:727).
MOTOR_MIN = 0.055
MOTOR_SPAN = 0.945
THROTTLE_MIN_US = 1050.0
THROTTLE_SPAN_US = 950.0
MID, LOW, HIGH = 992, 172, 1811
PILOTS = ("cruise", "long", "freestyle", "cinematic", "proximity")


def clamp(value, lo, hi):
    return max(lo, min(hi, value))


def raw(fraction):
    """Stick fraction -1..1 to a CRSF channel value (172..1811, centre 992)."""
    return round(MID + fraction * (819 if fraction >= 0 else 820))


def throttle_raw(us):
    return round(clamp((us - 881) / 0.624771, 172, 1811))


def throttle_for_motor(fraction):
    x = clamp((fraction - MOTOR_MIN) / MOTOR_SPAN, 0.0, 1.0)
    return throttle_raw(THROTTLE_MIN_US + THROTTLE_SPAN_US * x)


def stick_for_rate(dps):
    """Inverse of Betaflight's default ACTUAL rate curve (70 f + 600 f |f| deg/s, rc.c:226) for a yaw rate."""
    sign = 1.0 if dps >= 0 else -1.0
    r = min(abs(dps), 670.0)
    return sign * (-70.0 + math.sqrt(4900.0 + 2400.0 * r)) / 1200.0


def stick_for_angle(angle):
    """Inverse of pidLevel's angle target: full stick is angle_limit (60 deg) through the same rate curve."""
    return stick_for_rate(clamp(math.degrees(angle), -60.0, 60.0) / 60.0 * 670.0)


def wrap(angle):
    return math.remainder(angle, 2.0 * math.pi)


def quat_rotate_inv(q, v):
    w, x, y, z = q
    return (
        (1 - 2 * (y * y + z * z)) * v[0] + 2 * (x * y + w * z) * v[1] + 2 * (x * z - w * y) * v[2],
        2 * (x * y - w * z) * v[0] + (1 - 2 * (x * x + z * z)) * v[1] + 2 * (y * z + w * x) * v[2],
        2 * (x * z + w * y) * v[0] + 2 * (y * z - w * x) * v[1] + (1 - 2 * (x * x + y * y)) * v[2],
    )


def pilot_mode(settings):
    value = settings.get("pilot")
    mode = value if isinstance(value, str) else settings.get("pilot_mode", "cruise")
    if mode not in PILOTS:
        raise ValueError(f"unknown pilot {mode!r}: choose {', '.join(PILOTS)}")
    return mode


class Pilot:
    """Flies the quad from the truth in the log with CRSF sticks."""

    PLAN_NAMES = ("roll_right", "flip_back", "roll_left", "flip_front", "power_loop", "dive")

    def __init__(self, radio, say, arm_delay=3.0, hover_seconds=10.0, ground_cycles=0, settings=None):
        self.radio = radio
        self.say = say
        self.arm_delay = arm_delay
        self.hover_seconds = hover_seconds
        self.settings = settings or {}
        self.ground_cycles = int(ground_cycles)
        self.mode = "recorded" if self.settings.get("pilot") == "recorded" else pilot_mode(self.settings)
        self.drag_1s = float(self.settings.get("drag_1s", DRAG_1S))
        self.vel_kp = VEL_KP
        self.vel_ki = VEL_KI
        self.accel_max = ACCEL_MAX
        if self.mode == "cruise":
            self.accel_max = 8.0
        elif self.mode == "cinematic":
            self.vel_kp, self.vel_ki, self.accel_max = 1.2, 0.4, 4.5
        elif self.mode == "proximity":
            self.accel_max = 12.0
        self.truth: Any = None
        self.home: Any = None
        self.ground_alt: Any = None
        self.initial: Any = None
        self.pos = [0.0, 0.0]
        self.vel = [0.0, 0.0]
        self.vz = 0.0
        self.acc_est = [0.0, 0.0]
        self.last_vel_t: Any = None
        self.rates = [0.0, 0.0, 0.0]
        self.quat: Any = None
        self.last_t = self.last_alt = None
        self.phase = "arming"
        self.since = time.monotonic()
        self.arm_start = None
        self.target = [0.0, 0.0]
        self.alt = 0.0
        self.heading = 0.0
        self.yaw_rate_cap = None
        self.done = False
        self.v_int = [0.0, 0.0]
        self.last_vector: Any = None
        self.long_dir = (0.0, 1.0)
        self.cine_fwd = (0.0, 1.0)
        self.cine_right = (1.0, 0.0)
        self.cine_center = [0.0, 0.0]
        self.prox_points = []
        self.prox_index = 0
        self.prox_target = [0.0, 0.0]
        self.prox_braking = False
        self.prox_brake_since = 0.0
        self.fs_plan = []
        self.fs_index = 0
        self.fs_kind = ""
        self.fs_cmd = (0.0, 0.0, 0.0)
        self.fs_dur = 0.0
        self.fs_stage = "act"
        self.fs_stage_since = 0.0
        self.fs_sub = 0

    def set_phase(self, name):
        self.phase = name
        self.since = time.monotonic()
        self.v_int = [0.0, 0.0]
        self.last_vector = None
        self.say(ev="pilot", phase=name)

    def observe(self, event):
        if self.home is None:
            self.home = event["home"]
            self.ground_alt = event["alt"]
            self.initial = wrap(event["yaw"])
        t = event.get("t")
        if t is None:
            t = self.last_t
        east, north = metres(event["lat"], event["lon"])
        if "vel" in event:
            new_vel = [float(event["vel"][0]), float(event["vel"][1]), float(event["vel"][2])]
            if self.last_vel_t is not None and t is not None and t > self.last_vel_t:
                dt = t - self.last_vel_t
                self.acc_est = [(new_vel[0] - self.vel[0]) / dt, (new_vel[1] - self.vel[1]) / dt]
            self.last_vel_t = t
            self.vel = [new_vel[0], new_vel[1]]
            self.vz = new_vel[2]
        elif self.last_t is not None and t is not None and t > self.last_t:
            dt = t - self.last_t
            vx, vy = (east - self.pos[0]) / dt, (north - self.pos[1]) / dt
            self.vel[0] += (vx - self.vel[0]) * 0.5
            self.vel[1] += (vy - self.vel[1]) * 0.5
            self.vz += ((event["alt"] - self.last_alt) / dt - self.vz) * 0.5
        if "rates" in event:
            self.rates = [float(v) for v in event["rates"]]
        if "quat" in event:
            self.quat = event["quat"]
        self.last_t, self.last_alt = t, event["alt"]
        self.pos = [east, north]
        self.truth = event

    def altitude(self):
        return self.truth["alt"] - self.ground_alt if self.truth else 0.0

    def toward(self, target, speed, slow=1.0):
        dx, dy = target[0] - self.pos[0], target[1] - self.pos[1]
        dist = math.hypot(dx, dy)
        if dist < 0.05:
            return 0.0, 0.0
        return dx / dist * min(speed, dist * slow), dy / dist * min(speed, dist * slow)

    def hold(self, target, speed=1.5):
        dx, dy = target[0] - self.pos[0], target[1] - self.pos[1]
        return clamp(1.2 * dx, -speed, speed), clamp(1.2 * dy, -speed, speed)

    def tilt_target(self, east, north):
        vx, vy = self.vel
        err_e, err_n = east - vx, north - vy
        now = time.monotonic()
        dt = 0.0 if self.last_vector is None else min(0.2, max(0.0, now - self.last_vector))
        self.last_vector = now
        drag_e = self.drag_1s * vx
        drag_n = self.drag_1s * vy
        damp_e = VEL_KD * self.acc_est[0]
        damp_n = VEL_KD * self.acc_est[1]
        a_e = self.vel_kp * err_e + self.v_int[0] + drag_e - damp_e
        a_n = self.vel_kp * err_n + self.v_int[1] + drag_n - damp_n
        if math.hypot(a_e, a_n) <= self.accel_max:
            self.v_int[0] += self.vel_ki * err_e * dt
            self.v_int[1] += self.vel_ki * err_n * dt
            bias = math.hypot(*self.v_int)
            if bias > self.accel_max:
                self.v_int[0] *= self.accel_max / bias
                self.v_int[1] *= self.accel_max / bias
            a_e = self.vel_kp * err_e + self.v_int[0] + drag_e - damp_e
            a_n = self.vel_kp * err_n + self.v_int[1] + drag_n - damp_n
        size = math.hypot(a_e, a_n)
        if size > self.accel_max:
            a_e, a_n = a_e * self.accel_max / size, a_n * self.accel_max / size
        yaw = self.truth["yaw"]
        a_fwd = a_e * math.sin(yaw) + a_n * math.cos(yaw)
        a_right = a_e * math.cos(yaw) - a_n * math.sin(yaw)
        return math.atan2(a_fwd, G), math.atan2(a_right, math.hypot(a_fwd, G))

    def vector(self, east, north):
        pitch, roll = self.tilt_target(east, north)
        return stick_for_angle(pitch), stick_for_angle(roll)

    def yaw_stick(self, target, rate_cap=None, kp=2.5):
        error = wrap(target - self.truth["yaw"])
        rate = clamp(kp * error, -11.0, 11.0)
        if rate_cap is not None:
            rate = clamp(rate, -rate_cap, rate_cap)
        return stick_for_rate(math.degrees(rate))

    def throttle(self, alt_target, max_up=3.0, max_down=1.2):
        roll = self.truth.get("roll", 0.0)
        pitch = self.truth.get("pitch", 0.0)
        tilt = max(0.25, math.cos(pitch) * math.cos(roll))
        vz_target = clamp(1.0 * (alt_target - self.altitude()), -max_down, max_up)
        if alt_target <= 0.0 and self.altitude() < 0.2:
            vz_target = -max_down  # settle onto the ground instead of hovering millimetres above it
        a_z = clamp(2.0 * (vz_target - self.vz), -4.0, 4.5)
        thrust = clamp(HOVER * (G + a_z) / (G * tilt), 0.0, 0.95)
        return throttle_for_motor(thrust)

    def body_up_z(self):
        if self.quat:
            _, x, y, _ = self.quat
            return 1.0 - 2.0 * (x * x + y * y)
        return math.cos(self.truth.get("roll", 0.0)) * math.cos(self.truth.get("pitch", 0.0))

    def body_up_world(self):
        if not self.quat:
            pitch = self.truth.get("pitch", 0.0)
            yaw = self.truth.get("yaw", 0.0)
            return (math.sin(yaw) * math.cos(pitch), math.cos(yaw) * math.cos(pitch), -math.sin(pitch))
        w, x, y, z = self.quat
        return (2 * (x * z + w * y), 2 * (y * z - w * x), 1.0 - 2.0 * (x * x + y * y))

    def acro_attitude_sticks(self, roll_target, pitch_target, yaw_target):
        roll, pitch, yaw = (self.truth.get(k, 0.0) for k in ("roll", "pitch", "yaw"))
        roll_rate, pitch_rate, yaw_rate = self.rates
        dr = clamp(4.5 * wrap(roll_target - roll) - 0.35 * roll_rate, -9.0, 9.0)
        dp = clamp(4.5 * (pitch_target - pitch) - 0.35 * pitch_rate, -9.0, 9.0)
        dy = clamp(2.5 * wrap(yaw_target - yaw) - 0.15 * yaw_rate, -6.0, 6.0)
        return (stick_for_rate(math.degrees(dr)), stick_for_rate(math.degrees(dp)), stick_for_rate(math.degrees(dy)))

    def acro_level_channels(self, east, north, alt_target, max_up=5.0, max_down=2.5):
        up = self.body_up_world()
        if up[2] < 0.5:
            # Shortest rotation that brings the quad's up to world up; not a roll about a bad Euler axis
            # when pitch is near 90 degrees. Then hold heading while the attitude comes back.
            angle = math.acos(clamp(up[2], -1.0, 1.0))
            error = (up[1], -up[0], 0.0)
            size = math.hypot(error[0], error[1])
            if size < 0.05:
                w, x, y, z = self.quat or (1.0, 0.0, 0.0, 0.0)
                axis = (2 * (x * y - w * z), 1 - 2 * (x * x + z * z), 2 * (y * z + w * x))
                size = math.sqrt(sum(v * v for v in axis))
                axis = (1.0, 0.0, 0.0) if size < 1e-6 else tuple(v / size for v in axis)
            else:
                axis = (error[0] / size, error[1] / size, 0.0)
            turn = [axis[i] * angle for i in range(3)]
            body = quat_rotate_inv(self.quat, turn) if self.quat else turn
            roll_rate = clamp(4.5 * body[0], -9.0, 9.0)
            pitch_rate = clamp(4.5 * body[1], -9.0, 9.0)
            yaw_rate = clamp(2.5 * wrap(self.heading - self.truth.get("yaw", 0.0)) - 0.15 * self.rates[2], -6.0, 6.0)
            throttle = LOW if up[2] <= 0.15 else self.throttle(alt_target, max_up=max_up, max_down=max_down)
            return (
                stick_for_rate(math.degrees(roll_rate)),
                stick_for_rate(math.degrees(pitch_rate)),
                throttle,
                stick_for_rate(math.degrees(yaw_rate)),
            )
        pitch_target, roll_target = self.tilt_target(east, north)
        roll_f, pitch_f, yaw_f = self.acro_attitude_sticks(roll_target, pitch_target, self.heading)
        return roll_f, pitch_f, self.throttle(alt_target, max_up=max_up, max_down=max_down), yaw_f

    def start_takeoff(self):
        self.target, self.heading = [0.0, 0.0], self.initial
        if self.mode == "cruise":
            self.alt = 10.0
        elif self.mode == "long":
            self.alt = 10.0
            speed = float(self.settings.get("wind_mps", 0.0))
            direction = math.radians(float(self.settings.get("wind_from_deg", 0.0)) + 180.0)
            if speed > 0.5:
                self.long_dir = (math.sin(direction), math.cos(direction))
            else:
                self.long_dir = (math.sin(self.initial), math.cos(self.initial))
        elif self.mode == "freestyle":
            self.alt = 35.0
            self.fs_setup()
        elif self.mode == "cinematic":
            self.alt = 20.0
            right = (math.cos(self.initial), -math.sin(self.initial))
            fwd = (math.sin(self.initial), math.cos(self.initial))
            self.cine_right, self.cine_fwd = right, fwd
            self.cine_center = [4.0 * right[0] - 4.0 * fwd[0], 4.0 * right[1] - 4.0 * fwd[1]]
        elif self.mode == "proximity":
            self.alt = 5.5
            right = (math.cos(self.initial), -math.sin(self.initial))
            fwd = (math.sin(self.initial), math.cos(self.initial))
            local = [(10, 0), (10, 10), (0, 10), (-10, 10), (-10, 0), (-10, -10), (0, -10), (10, -10), (8, 0), (-8, 0), (0, 8), (0, -8)]
            self.prox_points = [[x * right[0] + y * fwd[0], x * right[1] + y * fwd[1]] for x, y in local]
            self.prox_index = 0
            self.prox_target = list(self.prox_points[0])
            self.prox_braking = False
        self.set_phase("takeoff")

    def channels(self, now):
        channels = [MID, MID, LOW, MID] + [LOW] * 12
        channels[6] = HIGH  # AUX3 ANGLE
        if self.done:
            channels[4] = LOW
            return channels
        if self.phase == "arming":
            started = getattr(self.radio, "born", now)
            ready = self.truth is not None and self.radio.heard > 0 and now - started >= self.arm_delay
            if ready:
                if self.arm_start is None:
                    self.arm_start = now
                if self.radio.flight_armed:
                    self.initial = wrap(self.truth["yaw"])
                    self.heading = self.initial
                    self.target = [0.0, 0.0]
                    self.alt = 0.0
                    self.set_phase("ground")
                    channels[4] = HIGH
                    return channels
                channels[4] = HIGH if (now - self.arm_start) % 2.5 >= 0.5 else LOW
            return channels
        channels[4] = HIGH
        if self.truth is None or self.initial is None:
            return channels
        if self.phase == "ground":
            elapsed = now - self.since
            if elapsed < 2.0 * self.ground_cycles:
                k = int(elapsed / 2.0)
                channels[4] = LOW if 0.5 <= elapsed - 2.0 * k < 1.5 else HIGH
                return channels
            if elapsed >= 5.0 + 2.0 * self.ground_cycles and self.radio.flight_armed:
                self.start_takeoff()
            return channels
        if self.mode == "cruise":
            return self.cruise_channels(now, channels)
        if self.mode == "long":
            return self.long_channels(now, channels)
        if self.mode == "freestyle":
            return self.freestyle_channels(now, channels)
        if self.mode == "cinematic":
            return self.cinematic_channels(now, channels)
        return self.proximity_channels(now, channels)

    def angle_channels(self, channels, east, north, alt_target, max_up=3.0, max_down=1.2, heading=None):
        pitch, roll = self.vector(east, north)
        channels[0] = raw(roll)
        channels[1] = raw(pitch)
        channels[2] = self.throttle(alt_target, max_up=max_up, max_down=max_down)
        channels[3] = raw(self.yaw_stick(self.heading if heading is None else heading, self.yaw_rate_cap))
        return channels

    def land_check(self, now, channels):
        if self.truth.get("on_ground") and now - self.since > 0.5:
            channels[4] = LOW
            channels[2] = LOW
            if not self.radio.flight_armed:
                self.set_phase("done")
                self.done = True
            return True
        return False

    def cruise_channels(self, now, channels):
        if self.phase == "takeoff":
            east, north = self.hold(self.target, 1.0)
            if self.altitude() > 8.5:
                self.target = [100.0 * math.sin(self.initial), 100.0 * math.cos(self.initial)]
                self.set_phase("out")
        elif self.phase == "out":
            east, north = self.toward(self.target, 9.0, 0.8)
            if math.hypot(self.pos[0] - self.target[0], self.pos[1] - self.target[1]) < 8.0:
                self.heading = self.initial + math.pi
                self.yaw_rate_cap = 0.5
                self.set_phase("wide1")
        elif self.phase in ("wide1", "wide2"):
            east = 6.0 * math.sin(self.truth["yaw"])
            north = 6.0 * math.cos(self.truth["yaw"])
            if abs(wrap(self.heading - self.truth["yaw"])) < 0.08:
                if self.phase == "wide1":
                    self.heading = self.initial + 2 * math.pi
                    self.set_phase("wide2")
                else:
                    self.target = list(self.pos)
                    self.heading = self.initial + 3 * math.pi
                    self.yaw_rate_cap = None
                    self.set_phase("quick1")
        elif self.phase in ("quick1", "quick2"):
            east, north = self.hold(self.target, 1.0)
            if abs(wrap(self.heading - self.truth["yaw"])) < 0.08:
                if self.phase == "quick1":
                    self.heading = self.initial + 4 * math.pi
                    self.set_phase("quick2")
                else:
                    self.set_phase("hover")
        elif self.phase == "hover":
            east, north = self.hold(self.target, 1.0)
            self.heading = self.initial + 4 * math.pi
            if now - self.since >= self.hover_seconds:
                self.target, self.heading = [0.0, 0.0], math.atan2(-self.pos[0], -self.pos[1])
                self.yaw_rate_cap = None
                self.set_phase("home")
        elif self.phase == "home":
            east, north = self.toward(self.target, 9.0, 0.8)
            self.heading = math.atan2(-self.pos[0], -self.pos[1])
            if math.hypot(*self.pos) < 4.0:
                self.alt = 0.0
                self.set_phase("land")
        elif self.phase == "land":
            east, north = self.hold(self.target, 1.0)
            if self.land_check(now, channels):
                return channels
        else:
            east, north = 0.0, 0.0
        return self.angle_channels(channels, east, north, self.alt)

    def long_channels(self, now, channels):
        d_e, d_n = self.long_dir
        max_up, max_down = 3.0, 1.2
        if self.phase == "takeoff":
            east, north = self.hold(self.target, 1.0)
            max_up = 6.0
            if self.altitude() > 8.5:
                self.target = [600.0 * d_e, 600.0 * d_n]
                self.alt, self.heading = 60.0, math.atan2(d_e, d_n)
                self.set_phase("long_out")
        elif self.phase == "long_out":
            east, north = self.toward(self.target, 16.667, 0.6)
            self.heading = math.atan2(d_e, d_n)
            max_up, max_down = 6.0, 3.0
            if math.hypot(self.pos[0] - self.target[0], self.pos[1] - self.target[1]) < 5.0:
                self.target = [0.0, 0.0]
                self.heading = math.atan2(-d_e, -d_n)
                self.set_phase("long_home")
        elif self.phase == "long_home":
            dist = math.hypot(*self.pos)
            if dist < 4.0:
                self.alt = 0.0
                east, north = 0.0, 0.0
                self.set_phase("land")
            else:
                east, north = self.toward([0.0, 0.0], 16.667, 0.5)
                self.heading = math.atan2(-self.pos[0], -self.pos[1])
                self.alt = clamp(dist * 0.1, 0.0, 60.0)
                max_up, max_down = 6.0, 3.0
        elif self.phase == "land":
            east, north = self.hold([0.0, 0.0], 1.0)
            if self.land_check(now, channels):
                return channels
        else:
            east, north = 0.0, 0.0
        return self.angle_channels(channels, east, north, self.alt, max_up=max_up, max_down=max_down)

    def cinematic_channels(self, now, channels):
        max_up, max_down = 3.0, 1.5
        if self.phase == "takeoff":
            east, north = self.hold([0.0, 0.0], 1.0)
            self.heading = self.initial
            if self.altitude() > 18.0:
                self.target = [18.0 * self.cine_right[0], 18.0 * self.cine_right[1]]
                self.heading = self.initial
                self.set_phase("cine_side")
        elif self.phase == "cine_side":
            east, north = self.toward(self.target, 2.2, 0.8)
            self.heading = self.initial
            if math.hypot(self.pos[0] - self.target[0], self.pos[1] - self.target[1]) < 2.0:
                self.target = [18.0 * self.cine_right[0] - 18.0 * self.cine_fwd[0], 18.0 * self.cine_right[1] - 18.0 * self.cine_fwd[1]]
                self.set_phase("cine_back")
        elif self.phase == "cine_back":
            east, north = self.toward(self.target, 2.2, 0.8)
            self.heading = self.initial
            if math.hypot(self.pos[0] - self.target[0], self.pos[1] - self.target[1]) < 2.0:
                self.set_phase("cine_orbit")
        elif self.phase == "cine_orbit":
            radius = 20.0
            r_e, r_n = self.pos[0] - self.cine_center[0], self.pos[1] - self.cine_center[1]
            rho = math.hypot(r_e, r_n)
            if rho < 0.5:
                east, north = 1.5, 0.0
                self.heading = math.atan2(-self.pos[0], -self.pos[1])
            else:
                u_e, u_n = r_e / rho, r_n / rho
                radial = clamp(-0.8 * (rho - radius), -1.5, 1.5)
                east = u_n * 1.5 + u_e * radial
                north = -u_e * 1.5 + u_n * radial
                self.heading = math.atan2(-u_e, -u_n)
            if now - self.since >= 30.0:
                self.set_phase("cine_home")
        elif self.phase == "cine_home":
            dist = math.hypot(*self.pos)
            if dist < 3.0:
                self.alt = 0.0
                east, north = 0.0, 0.0
                self.set_phase("land")
            else:
                east, north = self.toward([0.0, 0.0], 2.4, 0.8)
                self.heading = math.atan2(-self.pos[0], -self.pos[1])
                self.alt = clamp(dist * 0.8, 0.0, 20.0)
        elif self.phase == "land":
            east, north = self.hold([0.0, 0.0], 1.0)
            if self.land_check(now, channels):
                return channels
        else:
            east, north = 0.0, 0.0
        return self.angle_channels(channels, east, north, self.alt, max_up=max_up, max_down=max_down)

    def proximity_channels(self, now, channels):
        max_up, max_down = 3.0, 1.5
        if self.phase == "takeoff":
            east, north = self.hold([0.0, 0.0], 1.0)
            self.heading = self.initial
            if self.altitude() > 5.0:
                self.set_phase("prox")
        elif self.phase == "prox":
            if now - self.since >= 60.0:
                self.target = [0.0, 0.0]
                self.heading = math.atan2(-self.pos[0], -self.pos[1])
                east, north = 0.0, 0.0
                self.set_phase("home")
            elif not self.prox_braking:
                dx, dy = self.prox_target[0] - self.pos[0], self.prox_target[1] - self.pos[1]
                dist = math.hypot(dx, dy)
                speed = min(12.0, math.sqrt(2.0 * 8.0 * dist))
                east, north = self.toward(self.prox_target, speed, 2.5)
                self.heading = math.atan2(dx, dy)
                if dist < 1.5:
                    self.prox_braking = True
                    self.prox_brake_since = now
            else:
                east, north = 0.0, 0.0
                speed = math.hypot(*self.vel)
                if speed < 1.2 or now - self.prox_brake_since >= 0.9:
                    self.prox_index = (self.prox_index + 1) % len(self.prox_points)
                    self.prox_target = list(self.prox_points[self.prox_index])
                    self.prox_braking = False
                    self.v_int = [0.0, 0.0]
                    self.last_vector = None
        elif self.phase == "home":
            dist = math.hypot(*self.pos)
            if dist < 3.0:
                self.alt = 0.0
                east, north = 0.0, 0.0
                self.set_phase("land")
            else:
                east, north = self.toward([0.0, 0.0], 9.0, 0.8)
                self.heading = math.atan2(-self.pos[0], -self.pos[1])
                self.alt = clamp(dist * 0.8, 0.0, 5.5)
        elif self.phase == "land":
            east, north = self.hold([0.0, 0.0], 1.0)
            if self.land_check(now, channels):
                return channels
        else:
            east, north = 0.0, 0.0
        return self.angle_channels(channels, east, north, self.alt, max_up=max_up, max_down=max_down)

    def fs_setup(self):
        cycle = [
            ("roll_right", "rate", 600.0, 0.0, 0.0, 0.60),
            ("flip_back", "rate", 0.0, -600.0, 0.0, 0.60),
            ("roll_left", "rate", -600.0, 0.0, 0.0, 0.60),
            ("flip_front", "rate", 0.0, 600.0, 0.0, 0.60),
            ("power_loop", "loop", 0.0, -600.0, 0.0, 0.62),
            ("dive", "dive", 0.0, 0.0, 0.0, 1.20),
        ]
        self.fs_plan = cycle * 3 + [
            ("inverted", "invert", 300.0, 0.0, 0.0, 1.00),
            ("split_s", "split", 300.0, 400.0, 0.0, 0.55),
        ]
        self.fs_index = 0
        self.fs_stage = "act"
        self.fs_sub = 0

    def begin_fs_item(self, index, now):
        if index >= len(self.fs_plan):
            self.heading = math.atan2(-self.pos[0], -self.pos[1])
            self.set_phase("fs_cool")
            return
        name, kind, roll_dps, pitch_dps, yaw_dps, duration = self.fs_plan[index]
        self.fs_index, self.fs_kind, self.fs_cmd, self.fs_dur = index, kind, (roll_dps, pitch_dps, yaw_dps), duration
        self.fs_stage, self.fs_stage_since, self.fs_sub = "act", now, 0
        self.set_phase(f"fs_{index:02d}_{name}")

    def write_acro(self, channels, roll_f, pitch_f, throttle, yaw_f):
        channels[0] = raw(roll_f)
        channels[1] = raw(pitch_f)
        channels[2] = throttle
        channels[3] = raw(yaw_f)
        return channels

    def freestyle_channels(self, now, channels):
        if self.phase == "takeoff":
            east, north = self.hold([0.0, 0.0], 1.0)
            self.heading = self.initial
            if self.altitude() > 30.0:
                self.begin_fs_item(0, now)
                return channels
            return self.angle_channels(channels, east, north, self.alt, max_up=6.0, max_down=3.0)
        channels[6] = LOW  # ACRO on AUX3
        if self.phase == "fs_cool":
            east, north = self.hold([0.0, 0.0], 1.0)
            roll_f, pitch_f, throttle, yaw_f = self.acro_level_channels(east, north, 35.0)
            if now - self.since >= 5.0:
                self.heading = math.atan2(-self.pos[0], -self.pos[1])
                self.set_phase("fs_home")
            return self.write_acro(channels, roll_f, pitch_f, throttle, yaw_f)
        if self.phase == "fs_home":
            east, north = self.hold([0.0, 0.0], 1.0)
            if math.hypot(*self.pos) > 0.5:
                self.heading = math.atan2(-self.pos[0], -self.pos[1])
            if self.truth.get("on_ground") and now - self.since > 0.5:
                channels[4] = LOW
                channels[2] = LOW
                if not self.radio.flight_armed:
                    self.set_phase("done")
                    self.done = True
                return channels
            roll_f, pitch_f, throttle, yaw_f = self.acro_level_channels(east, north, 0.0, max_down=4.5)
            return self.write_acro(channels, roll_f, pitch_f, throttle, yaw_f)
        return self.fs_maneuver_channels(now, channels)

    def fs_maneuver_channels(self, now, channels):
        elapsed = now - self.fs_stage_since
        if self.fs_stage == "recover":
            east, north = self.hold([0.0, 0.0], 1.0)
            roll_f, pitch_f, throttle, yaw_f = self.acro_level_channels(east, north, 35.0)
            if (
                self.body_up_z() > 0.85
                and abs(self.truth.get("roll", 0.0)) < 0.35
                and abs(self.truth.get("pitch", 0.0)) < 0.35
                and self.altitude() > 27.0
                and elapsed > 1.0
            ) or elapsed > 3.5:
                self.begin_fs_item(self.fs_index + 1, now)
            return self.write_acro(channels, roll_f, pitch_f, throttle, yaw_f)
        if self.fs_kind == "rate":
            if elapsed < self.fs_dur:
                roll_f, pitch_f, yaw_f = (stick_for_rate(v) for v in self.fs_cmd)
                return self.write_acro(channels, roll_f, pitch_f, LOW, yaw_f)
            self.fs_stage, self.fs_stage_since = "recover", now
        elif self.fs_kind == "invert":
            if self.fs_stage == "act":
                if self.body_up_z() < -0.75 or elapsed > 1.0:
                    self.fs_stage, self.fs_stage_since = "hold", now
                    return self.write_acro(channels, 0.0, 0.0, LOW, 0.0)
                roll_f, pitch_f, yaw_f = (stick_for_rate(v) for v in self.fs_cmd)
                return self.write_acro(channels, roll_f, pitch_f, LOW, yaw_f)
            if self.fs_stage == "hold":
                if now - self.fs_stage_since >= self.fs_dur:
                    self.fs_stage, self.fs_stage_since = "recover", now
                else:
                    return self.write_acro(channels, 0.0, 0.0, LOW, 0.0)
        elif self.fs_kind == "split":
            if self.fs_sub == 0:
                if self.body_up_z() < -0.75 or elapsed > 1.0:
                    self.fs_sub, self.fs_stage_since = 1, now
                else:
                    roll_f, pitch_f, yaw_f = (stick_for_rate(v) for v in self.fs_cmd)
                    return self.write_acro(channels, roll_f, pitch_f, LOW, yaw_f)
            if self.fs_sub == 1:
                roll_dps, pitch_dps, yaw_dps = self.fs_cmd
                if elapsed < self.fs_dur and self.altitude() > 12.0:
                    roll_f, pitch_f, yaw_f = (stick_for_rate(v) for v in (0.0, pitch_dps, yaw_dps))
                    return self.write_acro(channels, roll_f, pitch_f, LOW, yaw_f)
                self.fs_stage, self.fs_stage_since = "recover", now
        elif self.fs_kind == "loop":
            roll_dps, pitch_dps, yaw_dps = self.fs_cmd
            if elapsed < self.fs_dur:
                roll_f, pitch_f, yaw_f = (stick_for_rate(v) for v in (roll_dps, pitch_dps, yaw_dps))
                return self.write_acro(channels, roll_f, pitch_f, throttle_for_motor(0.45), yaw_f)
            self.fs_stage, self.fs_stage_since = "recover", now
        elif self.fs_kind == "dive":
            if elapsed < self.fs_dur and self.altitude() > 14.0:
                roll_f, pitch_f, yaw_f = self.acro_attitude_sticks(0.0, 0.75, self.heading)
                return self.write_acro(channels, roll_f, pitch_f, throttle_for_motor(0.15), yaw_f)
            self.fs_stage, self.fs_stage_since = "recover", now
        east, north = self.hold([0.0, 0.0], 1.0)
        roll_f, pitch_f, throttle, yaw_f = self.acro_level_channels(east, north, 35.0)
        return self.write_acro(channels, roll_f, pitch_f, throttle, yaw_f)


class Recorded(Pilot):
    """Arms and lets go: flight = "replay" flies what is in its log, whatever the sticks and motors do. Disarms when the log is over."""

    def channels(self, now):
        if self.phase == "arming" or self.done:
            return super().channels(now)
        over = self.truth.get("over", False)
        if over and not self.radio.flight_armed:
            self.set_phase("done")
            self.done = True
        channels = [MID, MID, LOW, MID] + [LOW] * 12
        channels[4], channels[6] = LOW if over else HIGH, HIGH
        return channels


def made(settings, radio, say, arm_delay=3.0, hover_seconds=10.0, ground_cycles=0):
    cls = Recorded if settings.get("pilot") == "recorded" else Pilot
    return cls(radio, say, arm_delay, hover_seconds, ground_cycles=int(ground_cycles), settings=settings)


def pulse(channel):
    """A CRSF 11-bit channel value (172..1811) as an EdgeTX channelOutputs pulse (-1024..1024)."""
    return round(clamp((channel - MID) * 5.0 / 4.0, -1024, 1024))


async def watch(part, pilot):
    """Tails log.jsonl for where the drone is."""
    path = pathlib.Path(part.folder) / "log.jsonl"
    while not path.exists():
        await asyncio.sleep(0.05)
    file = open(path)
    while True:
        line = file.readline()
        if not line:
            await asyncio.sleep(0.01)
            continue
        if '"ev":"truth"' in line:
            with contextlib.suppress(ValueError, KeyError):
                pilot.observe(json.loads(line))
