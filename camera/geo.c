/* SPDX-License-Identifier: AGPL-3.0-or-later */
#include "geo.h"

hh_q hh_att_q(float pitch_down, float roll, float yaw) {
    const hh_q z = hh_q_exp((hh_v3){ 0, 0, yaw }), y = hh_q_exp((hh_v3){ 0, -pitch_down, 0 }), x = hh_q_exp((hh_v3){ roll, 0, 0 });
    /* north-east-down to east-north-up is half a turn about the line between north and east */
    static const hh_q ENU_NED = { 0, 0.70710678f, 0.70710678f, 0 };
    return hh_q_norm(hh_q_mul(ENU_NED, hh_q_mul(z, hh_q_mul(y, x))));
}

void hh_att_angles(hh_q q, float *pitch_down, float *roll, float *yaw) {
    const hh_v3 forward = hh_q_rot(q, (hh_v3){ 1, 0, 0 }), right = hh_q_rot(q, (hh_v3){ 0, 1, 0 }), down = hh_q_rot(q, (hh_v3){ 0, 0, 1 });
    *pitch_down = -asinf(fmaxf(-1, fminf(1, forward.z)));
    *roll = atan2f(-right.z, -down.z);
    *yaw = atan2f(forward.x, forward.y);
}

hh_q hh_cam_q(float up) {
    static const hh_q BODY_CAM = { 0.5f, 0.5f, 0.5f, 0.5f }; /* z forward, x right, y down */
    return hh_q_norm(hh_q_mul(hh_q_exp((hh_v3){ 0, up, 0 }), BODY_CAM));
}

static float curve(const hh_lens *l, float a) {
    const float s = a * a;
    return a * (1 + s * (l->k[0] + s * (l->k[1] + s * (l->k[2] + s * l->k[3]))));
}

static float curve_slope(const hh_lens *l, float a) {
    const float s = a * a;
    return 1 + s * (3 * l->k[0] + s * (5 * l->k[1] + s * (7 * l->k[2] + s * 9 * l->k[3])));
}

/* Newton's divided differences through seven Chebyshev points: within 0.1 % over the picture. */
static void fit_g(hh_lens *l) {
    enum { N = 7 };
    double s[N], c[N];
    for (int i = 0; i < N; i++) {
        s[i] = 0.5 - 0.5 * cos((2 * i + 1) * M_PI / (2 * N));
        const float a = acosf(1.0f - (float)s[i]);
        c[i] = curve(l, a) / sinf(a);
    }
    for (int j = 1; j < N; j++)
        for (int i = N - 1; i >= j; i--) c[i] = (c[i] - c[i - 1]) / (s[i] - s[i - j]);
    double p[N] = { c[N - 1] };
    for (int i = N - 2; i >= 0; i--) {
        for (int j = N - 1; j > 0; j--) p[j] = p[j - 1] - s[i] * p[j];
        p[0] = c[i] - s[i] * p[0];
    }
    for (int i = 0; i < N; i++) l->g[i] = (float)p[i];
}

void hh_lens_fit(hh_lens *l, float hfov, float aspect) {
    l->aspect = aspect;
    l->f = 0.5f / curve(l, hfov * 0.5f);
    for (l->a_max = 0; l->a_max < 3.1f && curve_slope(l, l->a_max) > 0.3f; l->a_max += 0.02f) {}
    fit_g(l);
}

void hh_lens_init(hh_lens *l, float hfov, float aspect) {
    /* The live view as a Gyroflow user calibrated it ("Goggles2 From Avata_O3 air Unit", 1080p, 125 x 78 degrees). On
     * four recordings out of one pair of goggles, which are not here, the tracker's differences are smallest with this curve. */
    *l = (hh_lens){ .k = { 0.256f, 0.010f, -0.075f, 0.023f } };
    hh_lens_fit(l, hfov, aspect);
}

float hh_lens_project(const hh_lens *l, hh_v3 d, float *x, float *y) {
    const float rho = sqrtf(d.x * d.x + d.y * d.y), a = atan2f(rho, d.z);
    const float r = a <= l->a_max ? curve(l, a) : curve(l, l->a_max) + (a - l->a_max);
    const float k = rho > 1e-9f ? l->f * r / rho : 0;
    *x = 0.5f + k * d.x;
    *y = 0.5f + k * d.y * l->aspect;
    return a;
}

hh_v3 hh_lens_ray(const hh_lens *l, float x, float y) {
    const float u = x - 0.5f, v = (y - 0.5f) / l->aspect, r = sqrtf(u * u + v * v), want = r / l->f;
    float a = want;
    for (int i = 0; i < 8; i++) {
        const float slope = curve_slope(l, a);
        a -= (curve(l, a) - want) / (slope > 0.3f ? slope : 0.3f);
    }
    const float k = r > 1e-9f ? sinf(a) / r : 0;
    return (hh_v3){ u * k, v * k, cosf(a) };
}
