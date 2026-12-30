/* SPDX-License-Identifier: AGPL-3.0-or-later */
/*
 * geo.h: vectors, rotations and the camera.
 * World: x east, y north, z up. Body: x forward, y right, z down. Camera: x right, y down, z into the picture.
 * A quaternion q_ab turns a vector of frame b into frame a.
 * SPDX-License-Identifier: AGPL-3.0-or-later
 */
#ifndef TGEMU_GEO_H
#define TGEMU_GEO_H

#include <math.h>

#define HH_RAD 0.017453292519943f

typedef struct {
    float x, y, z;
} hh_v3;
typedef struct {
    float w, x, y, z;
} hh_q;

static inline hh_v3 hh_v3_add(hh_v3 a, hh_v3 b) { return (hh_v3){ a.x + b.x, a.y + b.y, a.z + b.z }; }
static inline hh_v3 hh_v3_sub(hh_v3 a, hh_v3 b) { return (hh_v3){ a.x - b.x, a.y - b.y, a.z - b.z }; }
static inline hh_v3 hh_v3_mul(hh_v3 a, float k) { return (hh_v3){ a.x * k, a.y * k, a.z * k }; }
static inline float hh_v3_dot(hh_v3 a, hh_v3 b) { return a.x * b.x + a.y * b.y + a.z * b.z; }
static inline hh_v3 hh_v3_cross(hh_v3 a, hh_v3 b) { return (hh_v3){ a.y * b.z - a.z * b.y, a.z * b.x - a.x * b.z, a.x * b.y - a.y * b.x }; }
static inline float hh_v3_len(hh_v3 a) { return sqrtf(hh_v3_dot(a, a)); }

static inline hh_q hh_q_mul(hh_q a, hh_q b) {
    return (hh_q){ a.w * b.w - a.x * b.x - a.y * b.y - a.z * b.z, a.w * b.x + a.x * b.w + a.y * b.z - a.z * b.y,
                   a.w * b.y - a.x * b.z + a.y * b.w + a.z * b.x, a.w * b.z + a.x * b.y - a.y * b.x + a.z * b.w };
}
static inline hh_q hh_q_inv(hh_q q) { return (hh_q){ q.w, -q.x, -q.y, -q.z }; }
static inline hh_q hh_q_norm(hh_q q) {
    const float k = 1.0f / sqrtf(q.w * q.w + q.x * q.x + q.y * q.y + q.z * q.z);
    return (hh_q){ q.w * k, q.x * k, q.y * k, q.z * k };
}
static inline hh_v3 hh_q_rot(hh_q q, hh_v3 v) {
    const hh_v3 u = { q.x, q.y, q.z };
    const hh_v3 t = hh_v3_mul(hh_v3_cross(u, v), 2.0f);
    return hh_v3_add(hh_v3_add(v, hh_v3_mul(t, q.w)), hh_v3_cross(u, t));
}
/* Rotation vector (radians) to quaternion and back, the short way round. */
static inline hh_q hh_q_exp(hh_v3 r) {
    const float a = hh_v3_len(r), k = a > 1e-5f ? sinf(a * 0.5f) / a : 0.5f;
    return (hh_q){ cosf(a * 0.5f), r.x * k, r.y * k, r.z * k };
}
static inline hh_v3 hh_q_log(hh_q q) {
    if (q.w < 0.0f) q = (hh_q){ -q.w, -q.x, -q.y, -q.z };
    const float s = sqrtf(q.x * q.x + q.y * q.y + q.z * q.z);
    const float k = s > 1e-5f ? 2.0f * atan2f(s, q.w) / s : 2.0f;
    return (hh_v3){ q.x * k, q.y * k, q.z * k };
}
static inline hh_q hh_q_slerp(hh_q a, hh_q b, float t) {
    return hh_q_norm(hh_q_mul(a, hh_q_exp(hh_v3_mul(hh_q_log(hh_q_mul(hh_q_inv(a), b)), t))));
}
static inline void hh_q_mat(hh_q q, float m[9]) {
    const float xx = q.x * q.x, yy = q.y * q.y, zz = q.z * q.z;
    const float xy = q.x * q.y, xz = q.x * q.z, yz = q.y * q.z, wx = q.w * q.x, wy = q.w * q.y, wz = q.w * q.z;
    m[0] = 1 - 2 * (yy + zz), m[1] = 2 * (xy - wz), m[2] = 2 * (xz + wy);
    m[3] = 2 * (xy + wz), m[4] = 1 - 2 * (xx + zz), m[5] = 2 * (yz - wx);
    m[6] = 2 * (xz - wy), m[7] = 2 * (yz + wx), m[8] = 1 - 2 * (xx + yy);
}

/* World from body, from Betaflight's and INAV's CRSF attitude: ZYX Euler angles in radians with pitch positive nose
 * down, roll positive to the right, yaw clockwise from north. */
hh_q hh_att_q(float pitch_down, float roll, float yaw);
/* And back: each angle in -pi..pi. */
void hh_att_angles(hh_q q, float *pitch_down, float *roll, float *yaw);
/* Body from camera, for a camera tilted up by `up` radians. */
hh_q hh_cam_q(float up);

/* The lens: an angle a from the axis lands at f (a + k1 a^3 + k2 a^5 + k3 a^7 + k4 a^9) from the middle, in widths of
 * the picture. All k zero is an equidistant fisheye. */
typedef struct {
    float f, k[4];
    float aspect; /* width / height */
    float a_max;  /* the curve's end: it need not rise for ever */
    float g[7];   /* radius / (f sin a) as a polynomial in 1 - cos a, for hh_track */
} hh_lens;

#define HH_VIEW_DEFAULT_DEG 124.0f

/* The lens of DJI's O3 and O4 air units; `hfov` in radians from edge to edge. */
void hh_lens_init(hh_lens *l, float hfov, float aspect);
/* The same with k already set. */
void hh_lens_fit(hh_lens *l, float hfov, float aspect);
/* Direction `d` (camera frame, any length) to 0..1 of the picture; outside it for what is not in view, up to straight
 * behind. Returns the angle from the axis. */
float hh_lens_project(const hh_lens *l, hh_v3 d, float *x, float *y);
hh_v3 hh_lens_ray(const hh_lens *l, float x, float y);

#endif
