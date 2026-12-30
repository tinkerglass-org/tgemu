/* SPDX-License-Identifier: AGPL-3.0-or-later */
/* Gaussian noise, eight at a time: the same for the same seed, whatever the block sizes are not. */
#ifndef TGEMU_NOISE_H
#define TGEMU_NOISE_H
#include <math.h>
#include <stdint.h>

#define LANES 8
typedef struct {
    uint32_t s[4][LANES];
} hisser;

static inline void noise_seed(hisser *r, uint64_t seed) {
    for (int k = 0; k < 4; k++)
        for (int i = 0; i < LANES; i++) {
            seed += 0x9e3779b97f4a7c15ull;
            uint64_t z = seed;
            z = (z ^ z >> 30) * 0xbf58476d1ce4e5b9ull, z = (z ^ z >> 27) * 0x94d049bb133111ebull;
            r->s[k][i] = (uint32_t)(z ^ z >> 31) | 1;
        }
}

static inline void noise_bits(hisser *r, uint32_t out[LANES]) { /* xoshiro128+ in each lane */
    for (int i = 0; i < LANES; i++) {
        const uint32_t t = r->s[1][i] << 9;
        out[i] = r->s[0][i] + r->s[3][i];
        r->s[2][i] ^= r->s[0][i], r->s[3][i] ^= r->s[1][i], r->s[1][i] ^= r->s[2][i], r->s[0][i] ^= r->s[3][i];
        r->s[2][i] ^= t, r->s[3][i] = r->s[3][i] << 11 | r->s[3][i] >> 21;
    }
}

/* Sine and cosine to 1e-6, without a call or a branch so that eight go at a time. |x| up to some hundred turns */
static inline void turn_of(float x, float *s, float *c) {
    const float n = x * 0.63661977f, k = __builtin_floorf(n + 0.5f), r = (x - k * 1.5703125f) - k * 4.8382679e-4f, r2 = r * r;
    const int q = (int)k;
    const float a = r * (1 + r2 * (-0.16666655f + r2 * (0.0083321609f - r2 * 1.9515296e-4f)));
    const float b = 1 + r2 * (-0.5f + r2 * (0.041666646f + r2 * (-0.0013887316f + r2 * 2.4433157e-5f)));
    const float u = q & 1 ? b : a, v = q & 1 ? a : b;
    *s = q & 2 ? -u : u, *c = (q + 1) & 2 ? -v : v;
}

static inline float log_of(float x) { /* natural, x > 0, to 1e-5 */
    union {
        float f;
        int32_t i;
    } w = { x };
    const int32_t e = (w.i - 0x3f3504f3) >> 23;
    w.i -= e << 23;
    const float t = (w.f - 1) / (w.f + 1), t2 = t * t;
    return (float)e * 0.69314718f + 2 * t * (1 + t2 * (0.33333333f + t2 * (0.2f + t2 * 0.142857f)));
}

/* n is a multiple of 2 * LANES; each has a spread of 1 */
static inline void noise_fill(hisser *r, float *to, int n) {
    for (int k = 0; k < n; k += 2 * LANES) {
        uint32_t a[LANES], b[LANES];
        float s[LANES], c[LANES], m[LANES];
        noise_bits(r, a), noise_bits(r, b);
#pragma GCC ivdep
        for (int i = 0; i < LANES; i++) {
            m[i] = sqrtf(-2 * log_of(((float)(int32_t)(a[i] >> 9) + 0.5f) * (1.0f / 8388608)));
            turn_of((float)(int32_t)b[i] * (float)(M_PI / 2147483648.0), &s[i], &c[i]);
        }
#pragma GCC ivdep
        for (int i = 0; i < LANES; i++) to[k + i] = m[i] * c[i], to[k + LANES + i] = m[i] * s[i];
    }
}

static inline float noise_one(uint32_t *s) { /* 0..1 */
    *s ^= *s << 13, *s ^= *s >> 17, *s ^= *s << 5;
    return (float)(*s >> 8) * (1.0f / 16777216);
}
#endif
