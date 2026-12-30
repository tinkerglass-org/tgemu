/* SPDX-License-Identifier: AGPL-3.0-or-later */
#include "camera/world.h"

#include <string.h>

float sim_rand(uint32_t *r) {
    *r ^= *r << 13, *r ^= *r >> 17, *r ^= *r << 5;
    return (float)(*r >> 8) / 16777216.0f;
}
float sim_gauss(uint32_t *r) {
    const float u = sim_rand(r) + 1e-7f, v = sim_rand(r);
    return sqrtf(-2 * logf(u)) * cosf(6.2831853f * v);
}

/* ---- the world ------------------------------------------------------------ */

static float hash(int x, int y, int k) {
    uint32_t h = (uint32_t)x * 374761393u + (uint32_t)y * 668265263u + (uint32_t)k * 2147483647u;
    h = (h ^ h >> 13) * 1274126177u;
    return (float)((h ^ h >> 16) >> 8) / 16777216.0f;
}
static float noise(float x, float y, int k) {
    const float fx = floorf(x), fy = floorf(y), ax = x - fx, ay = y - fy;
    const float sx = ax * ax * (3 - 2 * ax), sy = ay * ay * (3 - 2 * ay);
    const int ix = (int)fx, iy = (int)fy;
    const float a = hash(ix, iy, k), b = hash(ix + 1, iy, k), c = hash(ix, iy + 1, k), d = hash(ix + 1, iy + 1, k);
    return a + sx * (b - a) + sy * (c - a + sx * (a - b - c + d));
}

static void ground(float x, float y, float far, float *o) {
    /* Detail that is smaller than a pixel would only sparkle: it goes with the distance. */
    const float d0 = fminf(1, 25 / far), d1 = fminf(1, 90 / far), d2 = fminf(1, 500 / far);
    const float big = noise(x / 90, y / 90, 1), mid = noise(x / 17, y / 17, 2), fine = noise(x / 3.1f, y / 3.1f, 3),
                grit = noise(x / 0.7f, y / 0.7f, 4);
    const int fx = (int)floorf((x + 0.3f * y) / 70), fy = (int)floorf((y - 0.2f * x) / 95);
    const float field = hash(fx, fy, 5);
    float v = 0.30f + 0.22f * (field - 0.5f) * d2 + 0.14f * (big - 0.5f) + 0.20f * (mid - 0.5f) * d2 + 0.16f * (fine - 0.5f) * d1 +
              0.14f * (grit - 0.5f) * d0;
    const float road = fminf(fabsf(remainderf(x + 12 * sinf(y / 60), 160)), fabsf(remainderf(y + 25, 210)));
    o[0] = v * (0.75f + 0.5f * hash(fx, fy, 6)), o[1] = v * 1.12f, o[2] = v * 0.55f;
    if (road < 3) o[0] = o[1] = o[2] = 0.52f + 0.1f * (fine - 0.5f) * d1;
    /* the takeoff mat */
    const float mat = x * x + y * y;
    if (mat < 16) o[0] = 0.95f, o[1] = 0.45f, o[2] = 0.1f;
    if (mat > 7 && mat < 12) o[0] = o[1] = o[2] = 0.95f;
}

#define CELL 24.0f
static uint8_t empty[256][256]; /* cells without an object: the quad flies through there */

void sim_clear_path(const sim_state *s, int n) {
    memset(empty, 0, sizeof empty);
    for (int i = 0; i < n; i += 50) {
        if (s[i].pz > 16) continue;
        for (int k = 0; k < 9; k++) {
            const int x = (int)floorf((s[i].px + (float)(k % 3 - 1) * 5) / CELL),
                      y = (int)floorf((s[i].py + (float)(k / 3 - 1) * 5) / CELL);
            empty[y & 255][x & 255] = 1;
        }
    }
}

/* The nearest hit in one cell's object, a tree or a house. */
static float object(int cx, int cy, hh_v3 o, hh_v3 d, float *rgb) {
    const float kind = hash(cx, cy, 11), px = ((float)cx + 0.3f + 0.4f * hash(cx, cy, 12)) * CELL,
                py = ((float)cy + 0.3f + 0.4f * hash(cx, cy, 13)) * CELL;
    if (kind > 0.45f || empty[cy & 255][cx & 255] || px * px + py * py < 18 * 18) return 1e9f;
    if (kind > 0.10f) {
        const float r = 1.8f + 2.8f * hash(cx, cy, 14), hz = 1.5f + r;
        const float ox = o.x - px, oy = o.y - py, oz = (o.z - hz) * 0.75f, dz = d.z * 0.75f;
        const float a = d.x * d.x + d.y * d.y + dz * dz, b = ox * d.x + oy * d.y + oz * dz, c = ox * ox + oy * oy + oz * oz - r * r;
        const float disc = b * b - a * c;
        if (disc < 0) return 1e9f;
        const float t = (-b - sqrtf(disc)) / a;
        if (t < 0.3f) return 1e9f;
        const float x = o.x + t * d.x, y = o.y + t * d.y, z = o.z + t * d.z;
        const float v = 0.10f + 0.16f * noise(x * 1.1f + z, y * 1.1f - z, 15) + 0.08f * (z / (2 * r)) + 0.05f * hash(cx, cy, 16);
        rgb[0] = v * 0.75f, rgb[1] = v * 1.2f, rgb[2] = v * 0.5f;
        return t;
    }
    const float hx = 4 + 4 * hash(cx, cy, 17), hy = 4 + 4 * hash(cx, cy, 18), hz = 4 + 8 * hash(cx, cy, 19);
    const float lo[3] = { px - hx, py - hy, 0 }, hi[3] = { px + hx, py + hy, hz }, oo[3] = { o.x, o.y, o.z }, dd[3] = { d.x, d.y, d.z };
    float t0 = 0.3f, t1 = 1e9f;
    int face = 0;
    for (int i = 0; i < 3; i++) {
        const float inv = 1 / (fabsf(dd[i]) > 1e-9f ? dd[i] : 1e-9f), a = (lo[i] - oo[i]) * inv, b = (hi[i] - oo[i]) * inv;
        const float n = fminf(a, b), f = fmaxf(a, b);
        if (n > t0) t0 = n, face = i + 1;
        t1 = fminf(t1, f);
    }
    if (t0 > t1 || !face) return 1e9f;
    const float x = o.x + t0 * d.x, y = o.y + t0 * d.y, z = o.z + t0 * d.z, base = 0.45f + 0.4f * hash(cx, cy, 20);
    float v = face == 3 ? 0.35f + 0.1f * noise(x, y, 21) : base * (face == 1 ? 0.9f : 0.65f);
    if (face != 3 && fmodf(z, 3) > 1.2f && fmodf(z, 3) < 2.4f && fmodf((face == 1 ? y : x) + 1000, 3) < 1.3f) v *= 0.35f;
    rgb[0] = v * (face == 3 ? 1.2f : 1), rgb[1] = v * 0.95f, rgb[2] = v * 0.85f;
    return t0;
}

void sim_look(hh_v3 o, hh_v3 d, float rgb[3]) {
    float best = d.z < -1e-4f ? -o.z / d.z : 1e9f;
    if (best < 5000) {
        ground(o.x + best * d.x, o.y + best * d.y, best, rgb);
    } else {
        /* Sky, clouds, and hills at the horizon */
        const float up = d.z, az = atan2f(d.x, d.y);
        const float hill = 0.015f + 0.05f * noise(az * 4 + 40, 0, 31) + 0.02f * noise(az * 17 + 90, 0, 32);
        const float cloud = fmaxf(0, noise(d.x / (up + 0.12f) * 1.3f + 50, d.y / (up + 0.12f) * 1.3f + 50, 33) - 0.45f);
        const float s = 0.72f + 0.2f * cloud - 0.22f * up;
        rgb[0] = s * (0.80f + 0.3f * cloud), rgb[1] = s * 0.93f, rgb[2] = s * 1.12f;
        if (up < hill) rgb[0] = 0.30f, rgb[1] = 0.38f, rgb[2] = 0.42f;
        best = 1e9f;
    }
    /* Objects: walk the cells while the ray is low enough to meet one. */
    const float top = 13;
    float t = 0;
    if (o.z > top) {
        if (d.z >= -1e-5f) return;
        t = (o.z - top) / -d.z;
    }
    float end = fminf(best, 700);
    if (d.z > 1e-5f) end = fminf(end, (top - o.z) / d.z);
    int cx = (int)floorf((o.x + t * d.x) / CELL), cy = (int)floorf((o.y + t * d.y) / CELL);
    const int sx = d.x > 0 ? 1 : -1, sy = d.y > 0 ? 1 : -1;
    const float ix = 1 / (fabsf(d.x) > 1e-6f ? d.x : 1e-6f), iy = 1 / (fabsf(d.y) > 1e-6f ? d.y : 1e-6f);
    float tx = ((float)(cx + (sx > 0)) * CELL - o.x) * ix, ty = ((float)(cy + (sy > 0)) * CELL - o.y) * iy;
    for (int i = 0; i < 80 && t < end; i++) {
        float c[3];
        const float hit = object(cx, cy, o, d, c);
        if (hit < best) {
            best = hit;
            memcpy(rgb, c, sizeof c);
        }
        if (best < fminf(tx, ty)) break;
        if (tx < ty) t = tx, tx += CELL * fabsf(ix), cx += sx;
        else t = ty, ty += CELL * fabsf(iy), cy += sy;
    }
    if (best < 1e8f) { /* haze */
        const float h = 1 - expf(-best / 1500);
        rgb[0] += h * (0.70f - rgb[0]), rgb[1] += h * (0.76f - rgb[1]), rgb[2] += h * (0.84f - rgb[2]);
    }
}
