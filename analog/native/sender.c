/* SPDX-License-Identifier: AGPL-3.0-or-later */
#include "sender.h"

#include <stdlib.h>
#include <string.h>

#define NTSC_FSC  (315e6 / 88)
#define PAL_FSC   4433618.75
#define COUPLING  4.5e-3 /* s: 4.5 to 4.7 on five recordings of two transmitters, which are not here; as the two below */
#define SOUND_MHZ 6.5
#define SOUND_KHZ 630     /* measured as 340 behind the receiver's filters */
#define LO_MHZ    (-0.54) /* the mean frequency of all five */

double sender_line(const sender *s) { return s->c.pal ? 64e-6 : 227.5 / NTSC_FSC; }
/* Two fields: without interlace each has half a line less */
int sender_lines(const sender *s) {
    const int all = s->c.pal ? 625 : 525;
    return s->c.progressive ? all / 2 * 2 : all;
}

void sender_restart(sender *s) {
    s->at = s->line_at = 0;
    s->line = 0, s->fields = 0;
    s->f = NULL, s->row = -1;
    s->level = 0, s->warm = 0, s->fresh = 1;
    s->em_x = s->em_y = 0;
    memset(s->past, 0, sizeof s->past);
}

void sender_init(sender *s, const sender_conf *c, uint64_t seed) {
    s->c = *c;
    noise_seed(&s->n, seed), noise_seed(&s->specks, seed + 1000003);
    low_pass(s->soft, 15, 6e6 / RING_RATE);
    s->phase = s->sound_phase = 0;
    sender_restart(s);
}

/* The vertical interval in half lines from the first broad pulse: equalizing pulses before and after it */
static int broad(const sender *s) { return s->c.pal ? 5 : 6; }

static void row_begin(sender *s, int line_in_field) {
    const int first = s->c.pal ? 22 : 17, rows = s->c.pal ? 288 : 243;
    s->row = line_in_field >= first && line_in_field < first + rows ? line_in_field - first : -1;
    if (s->row < 0 || !s->f) return;
    const camera_field *f = s->f;
    const int r = s->row;
    const uint8_t *y = f->y[r], *up = f->y[r ? r - 1 : 0], *dn = f->y[r + 1 < rows ? r + 1 : r];
    const float white = s->c.pal ? 100 : 92.5f, black = s->c.pal ? 0 : 7.5f, k = (float)s->c.sharpen,
                bright = white * (float)s->c.light / 219;
    for (int x = 0; x < FIELD_COLS; x++) {
        const int l = x > 1 ? x - 2 : 0, h = x + 2 < FIELD_COLS ? x + 2 : FIELD_COLS - 1;
        const float v = (float)y[x], v2 = v + k * (v - 0.25f * (float)(y[l] + y[h] + up[x] + dn[x]));
        const float ire = black + bright * (v2 - 16);
        s->yr[x + 1] = ire < -8 ? -8 : ire > 107 ? 107 : ire;
    }
    s->yr[0] = s->yr[1], s->yr[FIELD_COLS + 1] = s->yr[FIELD_COLS + 2] = s->yr[FIELD_COLS];
    /* Cb and Cr to U and V, and only as wide as a camera's colour is */
    float u[FIELD_COLS / 2], v[FIELD_COLS / 2];
    for (int x = 0; x < FIELD_COLS / 2; x++) {
        u[x] = white * (float)fmin(1.5, s->c.light) * 0.872f * ((float)f->cb[r][x] - 128) / 224;
        v[x] = white * (float)fmin(1.5, s->c.light) * 1.23f * ((float)f->cr[r][x] - 128) / 224;
    }
    for (int x = 0; x < FIELD_COLS / 2; x++) {
        float a = 0, b = 0;
        for (int j = -3; j <= 3; j++) {
            const int q = x + j < 0 ? 0 : x + j >= FIELD_COLS / 2 ? FIELD_COLS / 2 - 1 : x + j;
            const float w = (float)(4 - abs(j)) / 16;
            a += w * u[q], b += w * v[q];
        }
        s->ur[x + 1] = a, s->vr[x + 1] = b;
    }
    s->ur[0] = s->ur[1], s->vr[0] = s->vr[1];
    s->ur[FIELD_COLS / 2 + 1] = s->ur[FIELD_COLS / 2 + 2] = s->ur[FIELD_COLS / 2],
                           s->vr[FIELD_COLS / 2 + 1] = s->vr[FIELD_COLS / 2 + 2] = s->vr[FIELD_COLS / 2];
}

static inline float ramp(float x) { return x <= 0 ? 0 : x >= 1 ? 1 : x * x * (3 - 2 * x); }
/* 1 between a and b us, edges of 0.2 us from end to end (0.14 from 10 to 90 %) */
static inline float pulse(float us, float a, float b) { return ramp((us - a) * 5 + 0.5f) - ramp((us - b) * 5 + 0.5f); }

static void pulse_add(float *v, int m, float t0, float du, float level, float a, float b) {
    const int i0 = (int)fmaxf(0, (a - 0.2f - t0) / du), i1 = (int)fminf((float)m, (b + 0.2f - t0) / du);
    for (int i = i0; i < i1; i++) v[i] += level * pulse(t0 + du * (float)i, a, b);
}

/* The rest of the line that `at` is in, or `n` samples of it: IRE. Returns how many */
static int line_run(sender *s, float *v, int n) {
    const double dt = (1 + s->c.ppm * 1e-6) / RING_RATE, T = sender_line(s), end = s->line_at + T;
    const int all = sender_lines(s), half = (int)(s->line % (uint64_t)all) * 2, pal = s->c.pal;
    if (s->fresh) {
        const int second = half >= all, in_field = (second ? half - all : half) / 2;
        const int new_field = !s->warm || half == 0 || (second && half - all < 2);
        if (new_field && s->look) s->f = s->look(s->arg, s->fields, s->line_at), s->fields += 1;
        s->warm = 1, s->fresh = 0;
        row_begin(s, in_field);
    }
    int m = (int)ceil((end - s->at) / dt - 1e-9);
    if (m > n) m = n;
    const float t0 = (float)((s->at - s->line_at) * 1e6), du = (float)(dt * 1e6), low = pal ? -43 : -40;
    /* which kind each half of the line is: 0 a line, 1 equalizing, 2 broad */
    int kind[2];
    for (int h = 0; h < 2; h++) {
        const int w = broad(s);
        int d = (half + h) % all;
        if (d > all / 2) d -= all;
        kind[h] = d >= 0 && d < w ? 2 : (d >= -w && d < 2 * w) ? 1 : 0;
    }
    const float H = (float)(T * 5e5);
    memset(v, 0, (size_t)m * sizeof *v);
    pulse_add(v, m, t0, du, low, 2 * H, 2 * H + 1); /* the next one's edge begins in this line */
    if (!kind[0]) pulse_add(v, m, t0, du, low, 0, 4.7f);
    for (int h = 0; h < 2; h++)
        if (kind[h]) pulse_add(v, m, t0, du, low, (float)h * H, (float)h * H + (kind[h] == 2 ? H - 4.7f : 2.35f));
    const double w = 2 * M_PI * (pal ? PAL_FSC : NTSC_FSC), p0 = fmod(w * s->at, 2 * M_PI);
    const float dw = (float)(w * dt), sign = pal && (s->line & 1) ? -1 : 1, burst = (pal ? 21.5f : 20) * (float)s->c.burst;
    if (!kind[0] && !kind[1]) {
        const float b0 = pal ? 5.6f : 5.3f, b1 = b0 + (pal ? 2.25f : 2.51f);
        const float bu = pal ? -0.7071f : -1, bv = pal ? 0.7071f * sign : 0;
        const int i0 = (int)fmaxf(0, (b0 - 0.3f - t0) / du), i1 = (int)fminf((float)m, (b1 + 0.3f - t0) / du);
        for (int i = i0; i < i1; i++) {
            const float us = t0 + du * (float)i, a = (float)p0 + dw * (float)i;
            v[i] += burst * pulse(us, b0, b1) * (bu * sinf(a) + bv * cosf(a));
        }
    }
    if (s->row >= 0 && s->f && !kind[0] && !kind[1]) {
        const float a0 = pal ? 10.5f : 9.2f, width = pal ? 52.0f : 53.2f, k = FIELD_COLS / width, sat = (float)s->c.burst;
        const float *const yr = s->yr, *const ur = s->ur, *const vr = s->vr;
#pragma GCC ivdep
        for (int i = 0; i < m; i++) {
            const float us = t0 + du * (float)i, x = (us - a0) * k + 0.5f, in = x > 0 && x < FIELD_COLS ? 1 : 0, xx = in * x,
                        xc = xx * 0.5f + 0.25f;
            const int j = (int)xx, c = (int)xc;
            const float g = xx - (float)j, q = xc - (float)c, a = (float)p0 + dw * (float)i;
            float sn, cs;
            turn_of(a, &sn, &cs);
            const float y = yr[j] + g * (yr[j + 1] - yr[j]), u = ur[c] + q * (ur[c + 1] - ur[c]), z = vr[c] + q * (vr[c + 1] - vr[c]);
            v[i] += in * (y + sat * (u * sn + sign * z * cs));
        }
        if (s->c.grain > 0) { /* the sensor's own noise: hardly any by day */
            float g[SENDER_ROOM / 8];
            const int some = m < (int)(sizeof g / sizeof *g) ? m : (int)(sizeof g / sizeof *g);
            noise_fill(&s->specks, g, (some + 15) & ~15);
            const float loud = (float)s->c.grain * 3.92f;
            for (int i = 0; i < some; i++) v[i] += loud * g[i];
        }
    }
    s->at += m * dt;
    if (s->at >= end - 1e-12) s->line++, s->line_at = end, s->fresh = 1;
    return m;
}

void sender_where(const sender *s, double back, double *line, double *whole, uint64_t *field) {
    const double t = s->at - back * (1 + s->c.ppm * 1e-6) / RING_RATE, T = sender_line(s), frame = T * sender_lines(s);
    *whole = t / T;
    if (t < 0) {
        *line = -1, *field = 0;
        return;
    }
    const uint64_t frames = (uint64_t)(t / frame);
    double l = (t - (double)frames * frame) / T;
    const double half = sender_lines(s) / 2.0;
    const int second = l >= half;
    *line = l - (second ? half : 0), *field = 2 * frames + (uint64_t)second;
}

void low_pass(float *h, int taps, double cut) {
    double sum = 0;
    for (int i = 0; i < taps; i++) {
        const double x = i - (taps - 1) / 2.0, w = 0.54 + 0.46 * cos(2 * M_PI * x / taps);
        const double y = fabs(x) < 1e-9 ? 2 * cut : sin(2 * M_PI * cut * x) / (M_PI * x);
        sum += h[i] = (float)(y * w);
    }
    for (int i = 0; i < taps; i++) h[i] /= (float)sum;
}

/* y[i] = the sum of h[j] x[i + j], some hundred at a time so that all stays in the nearest cache */
#define SPAN 512
static void filter(float *restrict y, const float *restrict x, int n, const float *h, int taps, int fresh) {
    for (int k = 0; k < n; k += SPAN) {
        const int m = n - k < SPAN ? n - k : SPAN;
        if (fresh) memset(y + k, 0, (size_t)m * sizeof *y);
        for (int j = 0; j < taps; j++) {
            const float w = h[j];
            const float *const from = x + k + j;
#pragma GCC ivdep
            for (int i = 0; i < m; i++) y[k + i] += w * from[i];
        }
    }
}
static void filter2(float *y, const float *even, const float *odd, int n, const float *he, const float *ho, int taps) {
    for (int k = 0; k < n; k += SPAN) {
        const int m = n - k < SPAN ? n - k : SPAN;
        filter(y + k, even + k, m, he, taps, 1), filter(y + k, odd + k, m, ho, taps, 0);
    }
}

void sender_run(sender *s, float *re, float *im, int n, double offset_mhz, const float *rx, int rx_n) {
    static __thread float raw[SENDER_ROOM + 64], v[SENDER_ROOM], hiss[SENDER_ROOM + 16], ph[SENDER_ROOM], half_turn[SENDER_ROOM];
    static __thread float fi[2][SENDER_ROOM + 64], fq[2][SENDER_ROOM + 64];
    memcpy(raw, s->past, 14 * sizeof *raw);
    for (int k = 0; k < n;) k += line_run(s, raw + 14 + k, n - k);
    memcpy(s->past, raw + n, 14 * sizeof *raw);
    filter(v, raw, n, s->soft, 15, 1);
    if (s->c.emphasis) { /* CCIR 405's shape for 525 lines, first order: none of the captures has it */
        const float a = expf(-2 * (float)M_PI * 0.187f / 30.72f), b = expf(-2 * (float)M_PI * 0.875f / 30.72f),
                    g = (1 - b) / (1 - a) * 0.316f;
        for (int i = 0; i < n; i++) {
            const float y = b * s->em_y + g * (v[i] - a * s->em_x) * 1;
            s->em_x = v[i], s->em_y = y, v[i] = y;
        }
    }
    noise_fill(&s->n, hiss, (n + 15) & ~15);
    const double turn = 2 * M_PI / RING_RATE, khz = s->c.khz_per_ire, keep = 1.0 / (COUPLING * RING_RATE);
    const double base = (LO_MHZ + s->c.error_mhz + offset_mhz) * 1e6, grain = s->c.hum * sqrt(RING_RATE / 2e6) * 1e3;
    const double sw = 2 * M_PI * SOUND_MHZ * 1e6 / RING_RATE;
    double p = s->phase, level = s->level;
    const float loud = s->c.sound ? SOUND_KHZ * 1e3f : 0;
    for (int i = 0; i < n; i += 64) {
        const float sp = (float)fmod(s->sound_phase + sw * i, 2 * M_PI);
        const int m = n - i < 64 ? n - i : 64;
#pragma GCC ivdep
        for (int j = 0; j < m; j++) {
            float a, b;
            turn_of(sp + (float)sw * (float)j, &a, &b);
            hiss[i + j] = (float)grain * hiss[i + j] + loud * a;
        }
    }
    for (int i = 0; i < n; i++) {
        level += keep * (v[i] - level);
        const double w = (base + khz * 1e3 * (v[i] - level) + hiss[i]) * turn;
        ph[i] = (float)p, half_turn[i] = (float)(w / 2), p += w;
        p -= 2 * M_PI * rint(p * (0.5 / M_PI)); /* a neighbour far off turns more than once a sample */
    }
    s->phase = p, s->level = level, s->sound_phase = fmod(s->sound_phase + sw * n, 2 * M_PI);
    /* the receiver's channel filter at twice the ring's rate, where a neighbour is not folded yet: even and odd samples apart */
    const int keep_n = rx_n / 2;
    for (int k = 0; k < 2; k++)
        memcpy(fi[k], s->fm[k], (size_t)keep_n * sizeof(float)), memcpy(fq[k], s->fm[2 + k], (size_t)keep_n * sizeof(float));
    const float on = s->c.on ? 1 : 0;
#pragma GCC ivdep
    for (int i = 0; i < n; i++) {
        float a, b, c, d;
        turn_of(ph[i], &a, &b), turn_of(ph[i] + half_turn[i], &c, &d);
        fi[0][keep_n + i] = on * b, fq[0][keep_n + i] = on * a, fi[1][keep_n + i] = on * d, fq[1][keep_n + i] = on * c;
    }
    for (int k = 0; k < 2; k++)
        memcpy(s->fm[k], fi[k] + n, (size_t)keep_n * sizeof(float)), memcpy(s->fm[2 + k], fq[k] + n, (size_t)keep_n * sizeof(float));
    float h[2][32];
    for (int j = 0; j < rx_n; j++) h[j & 1][j / 2] = rx[j];
    filter2(re, fi[0], fi[1], n, h[0], h[1], keep_n), filter2(im, fq[0], fq[1], n, h[0], h[1], keep_n);
}
