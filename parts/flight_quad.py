# SPDX-License-Identifier: AGPL-3.0-or-later
"""The quad's flight and sensors, fed to Betaflight's own SITL.

Physics: rigid body with thrust along body up, quadratic drag, motor lag, mean wind and first-order gusts,
and ground contact. The accelerometer measures the specific force from the same thrust, drag and ground normal.
Sensors follow blackbox logs of a real five inch quad and the ICM-42688-P / u-blox M10 specs:
gyro bias, drift, scale/misalignment and motor vibration; accelerometer offset, vibration and clipping; GPS
delay, wander, velocity noise, satellite loss and low-speed course noise; barometer noise and prop wash. A compass if `compass` is set.
Settings: seed, yaw0_deg, gps_hz, motor_tau_s, drag_k, wind_mps, wind_from_deg, gust_mps, gust_tau_s, and the
sensor settings named in Sensors.SETTINGS. compass = [degrees off, iron, degrees]: always so far off, and iron beside it, as a part of the
earth's level field, that lies in this direction from the nose: its error swings by asin(iron) as the drone turns.
"""

import collections
import json
import math
import random
import struct
import time

from chain.field import HOME, degrees
from chain.part import HOST, Part, every, udp

G = 9.80665
STEP = 0.005  # 200 Hz
MASS = 0.65
HOVER_MOTOR = 0.30
T_PER_MOTOR = MASS * G / (4 * HOVER_MOTOR)
ARM = 0.08
YAW_ARM = 0.06
IXX, IYY, IZZ = 0.0045, 0.0045, 0.0080
RATE_DAMP = 0.06
# A few logs of one quad, which are not here, fit 0.24 to 0.37 1/s. 0.33 tilts it by 26.8 deg in level flight at 15 m/s.
DRAG_1S = 0.33
K_RZ_NEG90 = (math.sqrt(0.5), 0.0, 0.0, -math.sqrt(0.5))
ENU_NED = (0.0, math.sqrt(0.5), math.sqrt(0.5), 0.0)
FLU_TO_FRD = (0.0, 1.0, 0.0, 0.0)
VIB_BASE_HZ = 260.0


def clamp(value, lo, hi):
    return max(lo, min(hi, value))


def quat_mul(a, b):
    aw, ax, ay, az = a
    bw, bx, by, bz = b
    return (
        aw * bw - ax * bx - ay * by - az * bz,
        aw * bx + ax * bw + ay * bz - az * by,
        aw * by - ax * bz + ay * bw + az * bx,
        aw * bz + ax * by - ay * bx + az * bw,
    )


def quat_conj(q):
    return q[0], -q[1], -q[2], -q[3]


def quat_norm(q):
    size = math.sqrt(sum(v * v for v in q))
    return tuple(v / size for v in q)


def quat_exp(omega, dt):
    angle = math.sqrt(sum(v * v for v in omega)) * dt
    if angle < 1e-9:
        return (1.0, omega[0] * dt / 2, omega[1] * dt / 2, omega[2] * dt / 2)
    k = math.sin(angle / 2) / (angle / dt)
    return math.cos(angle / 2), omega[0] * k, omega[1] * k, omega[2] * k


def quat_rotate(q, v):
    p = quat_mul(quat_mul(q, (0.0, *v)), quat_conj(q))
    return p[1], p[2], p[3]


def quat_rotate_inv(q, v):
    p = quat_mul(quat_mul(quat_conj(q), (0.0, *v)), q)
    return p[1], p[2], p[3]


def quat_from_euler(roll, pitch, yaw):
    """Body FLU to ENU: roll right, pitch nose down, yaw clockwise from north."""
    z = (math.cos((math.pi / 2 - yaw) / 2), 0.0, 0.0, math.sin((math.pi / 2 - yaw) / 2))
    y = (math.cos(pitch / 2), 0.0, math.sin(pitch / 2), 0.0)
    x = (math.cos(roll / 2), math.sin(roll / 2), 0.0, 0.0)
    return quat_norm(quat_mul(z, quat_mul(y, x)))


def euler(q):
    w, x, y, z = q
    r00 = 1 - 2 * (y * y + z * z)
    r10 = 2 * (x * y + w * z)
    r20 = 2 * (x * z - w * y)
    r21 = 2 * (y * z + w * x)
    r22 = 1 - 2 * (x * x + y * y)
    return (math.atan2(r21, r22), -math.asin(clamp(r20, -1.0, 1.0)), math.atan2(r00, r10))


def sight_quat(q_flu_enu):
    """Body FRD to NED, the frame camera_world and camera/camera.c read (they apply ENU_NED themselves)."""
    return quat_mul(quat_conj(ENU_NED), quat_mul(q_flu_enu, FLU_TO_FRD))


def quat_conj_x180(q):
    return q[0], q[1], -q[2], -q[3]


def pressure_at_altitude(alt):
    return 101325.0 * (1.0 - 2.25577e-5 * alt) ** 5.25588


class Sensors:
    SETTINGS = {
        "gyro_noise_dps": 0.8,
        "gyro_bias_dps": 0.06,
        "gyro_drift_dps": 0.01,
        "gyro_scale": 0.004,
        "gyro_misalign_deg": 0.05,
        "gyro_vib_dps": 15.0,
        "accel_bias_forward_mps2": 0.25,
        "accel_bias_left_mps2": -0.1,
        "accel_bias_up_mps2": -0.1,
        "accel_offset_mps2": 0.06,
        "accel_noise_mps2": 0.5,
        "accel_noise_up_factor": 5.0,
        "accel_vib_mps2": 7.0,
        "accel_limit_g": 16.0,
        "accel_delay_s": 0.008,
        "baro_noise_m": 0.8,
        "baro_propwash_m": 1.8,
        "baro_tau_s": 4.0,
        "gps_delay_s": 0.06,
        "gps_pos_m": 0.15,
        "gps_pos_tau_s": 20.0,
        "gps_alt_m": 0.35,
        "gps_vel_mps": 0.08,
        "gps_vel_hard_mps": 1.2,
        "gps_slip_mps": 4.5,
        "gps_slip_s": 1.0,
        "gps_slip_prob": 0.01,
        "gps_course_noise_deg": 15.0,
        "gps_sat_loss_after_s": 0.0,
        "gps_sat_loss_s": 5.0,
    }

    def __init__(self, settings, seed):
        self.set = settings
        self.rng = random.Random(seed * 9973 + 31)
        self.get = lambda name: float(settings.get(name, self.SETTINGS[name]))
        bias = math.radians(self.get("gyro_bias_dps"))
        self.gyro_bias = [self.rng.gauss(0.0, bias), self.rng.gauss(0.0, bias), self.rng.gauss(0.0, 2.0 * bias)]
        self.gyro_drift = [0.0, 0.0, 0.0]
        self.gyro_scale = [1.0 + self.rng.gauss(0.0, self.get("gyro_scale")) for _ in range(3)]
        misalign = math.radians(self.get("gyro_misalign_deg"))
        self.gyro_matrix = [
            [self.gyro_scale[0], self.rng.uniform(-misalign, misalign), self.rng.uniform(-misalign, misalign)],
            [self.rng.uniform(-misalign, misalign), self.gyro_scale[1], self.rng.uniform(-misalign, misalign)],
            [self.rng.uniform(-misalign, misalign), self.rng.uniform(-misalign, misalign), self.gyro_scale[2]],
        ]
        self.vib_phase = self.rng.uniform(0.0, math.tau)
        self.gyro_offsets = [self.rng.uniform(0.0, math.tau) for _ in range(3)]
        base_offset = (self.get("accel_bias_forward_mps2"), self.get("accel_bias_left_mps2"), self.get("accel_bias_up_mps2"))
        scatter = (self.get("accel_offset_mps2"), self.get("accel_offset_mps2"), 0.5 * self.get("accel_offset_mps2"))
        self.accel_offset = [base_offset[i] + self.rng.gauss(0.0, scatter[i]) for i in range(3)]
        self.acc_phase = self.rng.uniform(0.0, math.tau)
        self.acc_offsets = [self.rng.uniform(0.0, math.tau) for _ in range(3)]
        self.acc_time = 0.0
        self.acc_history = collections.deque()
        self.g_load = 1.0
        self.baro_error = 0.0
        self.wash_error = 0.0
        self.gps_pos_error = [0.0, 0.0, 0.0]
        self.gps_queue = collections.deque()
        self.gps_slip = [0.0, 0.0]
        self.gps_slip_until = -1e9

    def _noise(self, sigma):
        return 0.0 if sigma <= 0.0 else self.rng.gauss(0.0, sigma)

    def gyro(self, rates, motor_mean, dt):
        dt = max(0.0, dt)
        drift = math.radians(self.get("gyro_drift_dps")) * math.sqrt(dt)
        for i in range(3):
            self.gyro_drift[i] += self._noise(drift)
        freq = VIB_BASE_HZ * max(0.0, motor_mean)
        self.vib_phase = (self.vib_phase + math.tau * freq * dt) % math.tau
        out = []
        amplitude = math.radians(self.get("gyro_vib_dps") * max(0.0, motor_mean))
        noise = math.radians(self.get("gyro_noise_dps"))
        for i in range(3):
            value = sum(self.gyro_matrix[i][j] * rates[j] for j in range(3))
            phase = self.vib_phase + self.gyro_offsets[i]
            value += self.gyro_bias[i] + self.gyro_drift[i]
            value += amplitude * (math.sin(phase) + 0.5 * math.sin(2.0 * phase))
            value += self._noise(noise)
            out.append(value)
        return out

    def accel(self, specific_body, motor_mean, dt):
        dt = max(0.0, dt)
        self.g_load = math.sqrt(sum(v * v for v in specific_body)) / G
        self.acc_time += dt
        freq = VIB_BASE_HZ * max(0.0, motor_mean)
        self.acc_phase = (self.acc_phase + math.tau * freq * dt) % math.tau
        amplitude = self.get("accel_vib_mps2") * max(0.0, motor_mean) ** 2
        noise = self.get("accel_noise_mps2")
        noise_up = self.get("accel_noise_up_factor") * noise
        limit = self.get("accel_limit_g") * G
        out = []
        for i in range(3):
            phase = self.acc_phase + self.acc_offsets[i]
            value = specific_body[i] + self.accel_offset[i]
            value += amplitude * (math.sin(phase) + 0.5 * math.sin(2.0 * phase + 0.7 * i))
            value += self._noise(noise_up if i == 2 else noise)
            out.append(clamp(value, -limit, limit))
        delay = self.get("accel_delay_s")
        if delay <= 0.0:
            return out
        self.acc_history.append((self.acc_time, out))
        while len(self.acc_history) > 1 and self.acc_history[1][0] <= self.acc_time - delay:
            self.acc_history.popleft()
        return self.acc_history[0][1]

    def baro_pressure(self, alt, motor_mean, vz, dt):
        dt = max(0.0, dt)
        if dt > 0.0:
            tau = max(0.02, self.get("baro_tau_s"))
            decay = math.exp(-dt / tau)
            spread = math.sqrt(max(0.0, 1.0 - decay * decay))
            self.baro_error = self.baro_error * decay + self._noise(self.get("baro_noise_m")) * spread
            wash_sigma = self.get("baro_propwash_m") * max(0.0, motor_mean)
            wash_sigma *= 1.0 + 0.5 * clamp(-vz / 5.0, 0.0, 2.0)
            wash_tau = 0.25
            decay = math.exp(-dt / wash_tau)
            spread = math.sqrt(max(0.0, 1.0 - decay * decay))
            self.wash_error = self.wash_error * decay + self._noise(wash_sigma) * spread
        return pressure_at_altitude(alt + self.baro_error + self.wash_error)

    def gps(self, t, dt, east, north, alt, vel):
        dt = max(0.0, dt)
        tau = max(0.1, self.get("gps_pos_tau_s"))
        decay = math.exp(-dt / tau)
        spread = math.sqrt(max(0.0, 1.0 - decay * decay))
        sigma = (self.get("gps_pos_m"), self.get("gps_pos_m"), self.get("gps_alt_m"))
        for i in range(3):
            self.gps_pos_error[i] = self.gps_pos_error[i] * decay + self._noise(sigma[i]) * spread
        base_noise = self.get("gps_vel_mps")
        hard = clamp((self.g_load - 1.0) / 0.5, 0.0, 1.0)
        noise = base_noise + hard * (self.get("gps_vel_hard_mps") - base_noise)
        if self.g_load > 1.0 and t >= self.gps_slip_until and self.rng.random() < self.get("gps_slip_prob"):
            angle = self.rng.uniform(0.0, math.tau)
            magnitude = self.get("gps_slip_mps")
            self.gps_slip = [magnitude * math.sin(angle), magnitude * math.cos(angle)]
            self.gps_slip_until = t + self.get("gps_slip_s")
        slip_e, slip_n = self.gps_slip if t < self.gps_slip_until else (0.0, 0.0)
        ve = vel[0] + self._noise(noise) + slip_e
        vn = vel[1] + self._noise(noise) + slip_n
        vu = vel[2] + self._noise(2.0 * base_noise)
        speed = math.hypot(vel[0], vel[1])
        if speed > 0.05:
            angle = math.radians(self.get("gps_course_noise_deg")) * max(0.0, 1.0 - speed / 2.0)
            turn = self._noise(angle)
            ve, vn = ve * math.cos(turn) - vn * math.sin(turn), ve * math.sin(turn) + vn * math.cos(turn)
        sample = (t, east + self.gps_pos_error[0], north + self.gps_pos_error[1], alt + self.gps_pos_error[2], [ve, vn, vu])
        self.gps_queue.append(sample)
        threshold = t - self.get("gps_delay_s")
        while len(self.gps_queue) > 1 and self.gps_queue[1][0] <= threshold:
            self.gps_queue.popleft()
        chosen = self.gps_queue[0]
        after = self.get("gps_sat_loss_after_s")
        fix = not (after > 0.0 and after <= t < after + self.get("gps_sat_loss_s"))
        return chosen[1], chosen[2], chosen[3], chosen[4], fix


class Quad:
    """A 5-inch camera quad in ENU; body axes FLU, angular velocity in the body frame in rad/s."""

    def __init__(self, settings):
        self.set = settings
        self.seed = int(settings.get("seed", 7))
        self.rng = random.Random(self.seed * 7919 + 123)
        yaw = math.radians(float(settings.get("yaw0_deg", 0.0)))
        self.q = quat_from_euler(0.0, 0.0, yaw)
        self.pos = [0.0, 0.0, 0.0]
        self.vel = [0.0, 0.0, 0.0]
        self.omega = [0.0, 0.0, 0.0]
        self.motors = [0.0, 0.0, 0.0, 0.0]
        self.grounded = True
        self.gust = [0.0, 0.0, 0.0]
        self.wind = [0.0, 0.0, 0.0]
        self.specific_world = [0.0, 0.0, G]

    def on_ground(self):
        return self.grounded

    def body_rates(self):
        """Betaflight convention: roll right, pitch nose down, yaw clockwise."""
        return self.omega[0], self.omega[1], -self.omega[2]

    def mean_wind(self):
        speed = float(self.set.get("wind_mps", 3.0))
        direction = math.radians(float(self.set.get("wind_from_deg", 0.0)) + 180.0)
        return speed * math.sin(direction), speed * math.cos(direction), 0.0

    def update_wind(self, dt):
        mean = self.mean_wind()
        sigma = float(self.set.get("gust_mps", 0.08))
        tau = max(0.05, float(self.set.get("gust_tau_s", 3.0)))
        decay = math.exp(-dt / tau)
        spread = math.sqrt(max(0.0, 1.0 - decay * decay))
        for i in range(3):
            axis_sigma = sigma * (0.5 if i == 2 else 1.0)
            self.gust[i] = self.gust[i] * decay + axis_sigma * spread * self.rng.gauss(0.0, 1.0)
        self.wind = [mean[i] + self.gust[i] for i in range(3)]

    def step(self, dt, commands):
        if dt <= 0.0:
            return
        self.update_wind(dt)
        tau = max(0.0, float(self.set.get("motor_tau_s", 0.03)))
        alpha = 1.0 if tau <= 0.0 else 1.0 - math.exp(-dt / tau)
        for i in range(4):
            wanted = clamp(float(commands[i]), 0.0, 1.0)
            self.motors[i] += (wanted - self.motors[i]) * alpha

        forces = [T_PER_MOTOR * m for m in self.motors]
        thrust = sum(forces)
        up = quat_rotate(self.q, (0.0, 0.0, 1.0))
        a_thrust = [up[i] * thrust / MASS for i in range(3)]
        air = [self.vel[i] - self.wind[i] for i in range(3)]
        drag_1s = float(self.set.get("drag_1s", DRAG_1S))
        drag = [-drag_1s * air[i] for i in range(3)]
        non_grav = [a_thrust[i] + drag[i] for i in range(3)]
        old_vel = list(self.vel)

        if self.grounded:
            if non_grav[2] <= G + 1e-4:
                self.vel = [0.0, 0.0, 0.0]
                self.pos[2] = 0.0
                self.omega = [0.0, 0.0, 0.0]
                self.specific_world = [0.0, 0.0, G]
                return
            self.grounded = False

        left, right = forces[2] + forces[3], forces[0] + forces[1]
        rear, front = forces[0] + forces[2], forces[1] + forces[3]
        ccw, cw = forces[1] + forces[2], forces[0] + forces[3]
        torque = [ARM * (left - right), ARM * (rear - front), -YAW_ARM * (ccw - cw)]
        torque = [torque[i] - RATE_DAMP * self.omega[i] for i in range(3)]
        inertia = (IXX, IYY, IZZ)
        for i in range(3):
            self.omega[i] += torque[i] / inertia[i] * dt
        self.q = quat_norm(quat_mul(self.q, quat_exp(self.omega, dt)))

        acc = [non_grav[0], non_grav[1], non_grav[2] - G]
        self.vel = [self.vel[i] + acc[i] * dt for i in range(3)]
        self.pos = [self.pos[i] + self.vel[i] * dt for i in range(3)]
        if self.pos[2] <= 0.0:
            self.pos[2] = 0.0
            ground_vel = [self.vel[0] * max(0.0, 1.0 - 10.0 * dt), self.vel[1] * max(0.0, 1.0 - 10.0 * dt), 0.0]
            actual = [(ground_vel[i] - old_vel[i]) / dt for i in range(3)]
            self.vel = ground_vel
            self.grounded = True
            self.omega = [0.0, 0.0, 0.0]
            self.specific_world = [actual[0], actual[1], actual[2] + G]
        else:
            self.specific_world = non_grav


class Flight:
    def __init__(self, settings, start):
        self.set = settings
        self.quad = Quad(settings)
        self.sensors = Sensors(settings, int(settings.get("seed", 7)))
        self.motors = [0.0, 0.0, 0.0, 0.0]
        self.t0 = start
        self.last_gps = -1e9
        self.last_gps_t = None
        self.gyro_body = [0.0, 0.0, 0.0]
        self.accel_body = [0.0, 0.0, G]
        self.measured_accel = [0.0, 0.0, G]
        self.pressure = pressure_at_altitude(HOME[2])
        self.gps_vel = [0.0, 0.0, 0.0]
        self.gps_alt = HOME[2]

    def got_motor(self, data):
        if len(data) >= 16:
            values = struct.unpack("<4f", data[:16])
            if all(math.isfinite(v) for v in values):
                self.motors = list(values)

    def step(self, dt):
        self.quad.step(dt, self.motors)
        quad = self.quad
        motor_mean = sum(quad.motors) / 4.0
        gyro = self.sensors.gyro(list(quad.body_rates()), motor_mean, dt)
        q_nwu = quat_mul(K_RZ_NEG90, quad.q)
        f_world = (quad.specific_world[1], -quad.specific_world[0], quad.specific_world[2])
        f_body = quat_rotate_inv(q_nwu, f_world)
        accel = self.sensors.accel(list(f_body), motor_mean, dt)
        self.measured_accel = list(accel)
        self.gyro_body = [gyro[0], -gyro[1], -gyro[2]]
        self.accel_body = [-accel[0], -accel[1], -accel[2]]
        self.pressure = self.sensors.baro_pressure(HOME[2] + quad.pos[2], motor_mean, quad.vel[2], dt)

    def compass_error(self):
        """By how much the heading it shows is too large now, radians."""
        off, iron, at = self.set["compass"]
        turn = euler(self.quad.q)[2] + math.radians(at)
        return math.radians(off) + math.atan2(iron * math.sin(turn), 1.0 + iron * math.cos(turn))

    def place(self):
        lat, lon = degrees(self.quad.pos[0], self.quad.pos[1])
        return HOME[0] + lat, HOME[1] + lon, HOME[2] + self.quad.pos[2]

    def sight_packet(self, t):
        lat, lon, alt = self.place()
        q = sight_quat(self.quad.q)
        return struct.pack("<18d", t, 0.0, 0.0, 0.0, 0.0, 0.0, -G, *q, *self.quad.vel, lon, lat, alt, 101325.0)

    def packet(self, now):
        t = now - self.t0
        quad = self.quad
        q_nwu = quat_mul(K_RZ_NEG90, quad.q)
        vel_gps = quad.vel
        alt_pkt = HOME[2] + quad.pos[2]
        if now - self.last_gps >= 1.0 / float(self.set.get("gps_hz", 10)):
            dt = 0.0 if self.last_gps_t is None else max(t - self.last_gps_t, 0.0)
            altitude = HOME[2] + quad.pos[2]
            east, north, gps_alt, vel_gps, fix = self.sensors.gps(t, dt, quad.pos[0], quad.pos[1], altitude, quad.vel)
            self.gps_vel = vel_gps
            self.gps_alt = gps_alt
            if fix:
                dlat, dlon = degrees(east, north)
                lat_gps, lon_gps = HOME[0] + dlat, HOME[1] + dlon
                lon_pkt = 2.0 * HOME[1] - lon_gps
                lat_pkt = 2.0 * HOME[0] - lat_gps
            else:
                lon_pkt, lat_pkt = 0.0, 91.0
            alt_pkt = gps_alt
            self.last_gps, self.last_gps_t = now, t
        else:
            lon_pkt = lat_pkt = 999.0
            vel_gps = self.gps_vel
            alt_pkt = self.gps_alt
        if self.set.get("compass"):  # the quaternion is only the compass here: sitl.c turns the earth's field with it
            half = -0.5 * self.compass_error()
            q_nwu = quat_mul(K_RZ_NEG90, quat_mul((math.cos(half), 0.0, 0.0, math.sin(half)), quad.q))
        q = quat_conj_x180(quat_mul(K_RZ_NEG90, q_nwu))
        return struct.pack(
            "<18d",
            t,
            *self.gyro_body,
            *self.accel_body,
            q[0],
            q[1],
            q[2],
            q[3],
            vel_gps[0],
            vel_gps[1],
            vel_gps[2],
            lon_pkt,
            lat_pkt,
            alt_pkt,
            self.pressure,
        )

    def truth(self):
        quad = self.quad
        lat, lon, alt = self.place()
        roll, pitch, yaw = euler(quad.q)
        return json.dumps(
            {
                "lat": round(lat, 7),
                "lon": round(lon, 7),
                "alt": round(alt, 2),
                "home": HOME[:2],
                "yaw": round(math.remainder(yaw, math.tau), 4),
                "armed": bool(self.set.get("armed", True)),
                "roll": round(roll, 4),
                "pitch": round(pitch, 4),
                "vel": [round(v, 3) for v in quad.vel],
                "quat": [round(v, 6) for v in quad.q],
                "motor": round(sum(quad.motors) / 4, 3),
                "motor_cmd": round(sum(self.motors) / 4, 3),
                "motors": [round(v, 3) for v in quad.motors],
                "rates": [round(v, 2) for v in quad.body_rates()],
                "acc_raw_g": round(math.sqrt(sum(v * v for v in self.measured_accel)) / G, 3),
                "acc_bias": [round(v, 3) for v in self.sensors.accel_offset],
                "on_ground": bool(quad.on_ground()),
            }
        ).encode()


async def serve(part):
    flight = Flight(part.set, part.set["start"])
    out, truth_out = await udp(), await udp()
    await udp(flight.got_motor, part.ports["motor"])
    ticks = 0
    last = time.monotonic()

    def tick():
        nonlocal ticks, last
        now = time.monotonic()
        flight.step(min(0.05, max(0.0, now - last)))
        last = now
        out.sendto(flight.packet(now), (HOST, part.ports["fdm"]))
        out.sendto(flight.sight_packet(now - flight.t0), (HOST, part.ports["sight"]))
        if ticks % 20 == 0:
            truth_out.sendto(flight.truth(), (HOST, part.ports["truth"]))
        if part.set.get("log_attitude") and ticks % 2 == 0:
            part.say(
                ev="attitude_truth",
                t=round(now - part.set["start"], 5),
                quat=[round(v, 6) for v in flight.quad.q],
                rates=[round(v, 3) for v in flight.quad.body_rates()],
            )
        ticks += 1

    await every(STEP, tick)


if __name__ == "__main__":
    instance = Part()
    instance.run(lambda: serve(instance))
