/* SPDX-License-Identifier: AGPL-3.0-or-later */
/* What stands between the drone and the pilot, from the same houses and trees the camera draws (camera/world.c). */
#include "camera/world.c"

#include "camera/field.h"
#include "walls.h"

#define WAVE 0.0517f

void walls_ready(void) { clear_field(); }

/* world.c's object(), but the thing itself: 0 none, 1 tree (middle, radius), 2 house (middle, half sizes, height) */
static int thing(int cx, int cy, float o[6]) {
    const float kind = hash(cx, cy, 11), px = ((float)cx + 0.3f + 0.4f * hash(cx, cy, 12)) * CELL,
                py = ((float)cy + 0.3f + 0.4f * hash(cx, cy, 13)) * CELL;
    if (kind > 0.45f || empty[cy & 255][cx & 255] || px * px + py * py < 18 * 18) return 0;
    o[0] = px, o[1] = py;
    if (kind > 0.10f) {
        o[3] = 1.8f + 2.8f * hash(cx, cy, 14), o[2] = 1.5f + o[3];
        return 1;
    }
    o[3] = 4 + 4 * hash(cx, cy, 17), o[4] = 4 + 4 * hash(cx, cy, 18), o[5] = 4 + 8 * hash(cx, cy, 19);
    return 2;
}

/* A knife edge `in` m into the way (under 0: beside it), d1 and d2 m from the ends */
static float edge(float in, float d1, float d2) {
    const float v = in * sqrtf(2 / WAVE * (1 / fmaxf(d1, 1) + 1 / fmaxf(d2, 1)));
    return v < -0.78f ? 0 : 6.9f + 20 * log10f(sqrtf((v - 0.1f) * (v - 0.1f) + 1) + v - 0.1f);
}

float walls_loss(const float a[3], const float b[3]) {
    const float d[3] = { b[0] - a[0], b[1] - a[1], b[2] - a[2] }, flat = hypotf(d[0], d[1]), all = sqrtf(flat * flat + d[2] * d[2]);
    float houses = 0, trees = 0;
    int last_x = 1 << 30, last_y = 0;
    if (flat < 1) return 0;
    for (float s = 0; s < flat; s += CELL / 4) {
        const int cx = (int)floorf((a[0] + d[0] * s / flat) / CELL), cy = (int)floorf((a[1] + d[1] * s / flat) / CELL);
        if (cx == last_x && cy == last_y) continue;
        last_x = cx, last_y = cy;
        float o[6];
        const int what = thing(cx, cy, o);
        if (!what) continue;
        const float along = ((o[0] - a[0]) * d[0] + (o[1] - a[1]) * d[1]) / flat,
                    side = ((o[0] - a[0]) * d[1] - (o[1] - a[1]) * d[0]) / flat;
        if (along < 1 || along > flat - 1) continue;
        const float z = a[2] + d[2] * along / flat, d1 = along / flat * all, d2 = all - d1;
        if (what == 1) {
            const float dz = (z - o[2]) * 0.75f, r2 = o[3] * o[3] - side * side - dz * dz;
            if (r2 > 0) trees += 1.6f * 2 * sqrtf(r2); /* dB: leaves, 1.6 a metre */
            continue;
        }
        const float half = (fabsf(d[1]) * o[3] + fabsf(d[0]) * o[4]) / flat; /* the house's width across the way */
        houses += fminf(edge(o[5] - z, d1, d2), edge(half - fabsf(side), d1, d2));
    }
    return fminf(houses, 32) + fminf(trees, 18);
}

int walls_house(float near, float far, float out[6]) {
    for (int cy = -20; cy <= 20; cy++)
        for (int cx = -20; cx <= 20; cx++) {
            float o[6];
            if (thing(cx, cy, o) != 2 || o[5] < 8) continue;
            const float r = hypotf(o[0], o[1]);
            if (r > near && r < far) {
                memcpy(out, o, sizeof o);
                return 1;
            }
        }
    return 0;
}
