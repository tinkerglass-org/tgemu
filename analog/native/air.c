/* SPDX-License-Identifier: AGPL-3.0-or-later */
#include "air.h"

#include <math.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "hook/cp_mrc4.h"
#include "hook/cp_offload.h"
#include "view/antenna.h"
#include "view/fastgain.h"
#include "view/iq_pack.h"
#include "walls.h"

#define ANTS    4
#define PIECE_N (2 * (int)IQP_SMALL_N) /* ring samples in one of the combining core's pieces */
#define BLOCK   (8 * PIECE_N)          /* made at a time: 1.05 ms */
#define TAPS    8
#define RAYS    14
#define SLICE   1008 /* the gains go straight from one to the next, 33 us */
#define WAVE    0.0517f
#define RX_TAPS 32
#define DC_TAU  0.93e-3 /* the receiver's own tracking of its offset: this slow and this much of what it finds, */
#define DC_PART 2.3f    /* as the leak in the sync tips of five recordings (3 to 6 % of the carrier), which are not here */
#define DB0     45      /* hook.c, FG_DB0: the gain table's first step */
#define DB_MAX  36

static const int TAP[TAPS] = { 0, 1, 2, 4, 7, 12, 20, 32 }; /* ring samples, 9.8 m each */
/* Where the antennas are in the head (right, up, front, m), which way they look, how they are polarized (right, up), what they hear beside
 * the quietest one (dB; measured on one pair of goggles). Which way and how sharp: a guess, held against four recordings. None of these are here */
static const struct {
    float at[3], look, sharp, pol[2], noise;
} ANT[ANTS] = {
    { { -0.02f, 0.02f, 0.08f }, 0, 3, { 0.707f, 0.707f }, 0 },
    { { 0.02f, 0.02f, 0.08f }, 0, 3, { -0.707f, 0.707f }, 2.3f },
    { { -0.11f, 0.05f, 0.05f }, -0.9f, 2, { -0.34f, 0.94f }, 3.1f },
    { { 0.11f, 0.05f, 0.05f }, 0.9f, 2, { 0.34f, 0.94f }, 2.1f },
};

typedef struct {
    float re[ANTS][TAPS], im[ANTS][TAPS];
} gains;

static struct {
    air_conf c;
    void (*place)(double, air_place *);
    sender tx, near, seen; /* seen: tx as it was after the block that is in `out` */
    float rx[RX_TAPS], rx_near[RX_TAPS];
    hisser hiss[ANTS], burst;
    uint32_t dice;
    struct {
        float at[3], amp;
    } far[RAYS - 2];
    double tuned, t;  /* t: the ring's time at the end of what was made */
    float yaw, pitch; /* the head */
    gains g, g_near;
    int have_g;
    float *sig[2], *sig_near[2]; /* with the longest delay in front */
    float *out[ANTS];            /* I Q I Q, steps of 16 bits at a gain of 0 dB */
    float dc[ANTS][2];
    double wifi_from, wifi_to;
    float wifi_amp;
    double beacon;
    float wifi_g[ANTS][2];
    int have, at; /* ring samples in out, and taken from it */
    /* the hook */
    uint32_t flags, epoch, lost;
    int gain, next_gain, wait, sent_db;
    fastgain_t fg;
    cp_mrc4_t mrc;
    uint32_t up;
    uint16_t seq;
    antenna_t pick;
    uint32_t mate, shift[2];
    float ms[ANTS];
    int ms_n;
    uint32_t power[ANTS];
    air_state s;
    double next_loss;
    int alone; /* one thread: many of these beside each other */
} A;

void air_defaults(air_conf *c) {
    *c = (air_conf){ .power_mw = 25,
                     .tx_mhz = 5695,
                     .ppm = -8,
                     .on = 1,
                     .sound = 1,
                     .ground = 1,
                     .scatter = 12,
                     .noise_dbm = -97,
                     .head = 1,
                     .grain = 0.3,
                     .light = 1,
                     .deviation = 1,
                     .burst = 1,
                     .seed = 1 };
}

int air_word(air_conf *c, const char *key, const char *v) {
    const double x = atof(v);
    const struct {
        const char *name;
        double *d;
        int *i;
    } K[] = {
        { "power_mw", &c->power_mw, 0 },
        { "tx_mhz", &c->tx_mhz, 0 },
        { "error_khz", &c->error_khz, 0 },
        { "ppm", &c->ppm, 0 },
        { "on", 0, &c->on },
        { "sound", 0, &c->sound },
        { "emphasis", 0, &c->emphasis },
        { "dipole", 0, &c->dipole },
        { "progressive", 0, &c->progressive },
        { "ground", &c->ground, 0 },
        { "scatter", &c->scatter, 0 },
        { "loss", &c->gain_loss, 0 },
        { "near_mhz", &c->near_mhz, 0 },
        { "near_mw", &c->near_mw, 0 },
        { "near_m", &c->near_m, 0 },
        { "wifi_dbm", &c->wifi_dbm, 0 },
        { "wifi_load", &c->wifi_load, 0 },
        { "noise_dbm", &c->noise_dbm, 0 },
        { "lose", &c->lose, 0 },
        { "head", 0, &c->head },
        { "grain", &c->grain, 0 },
        { "light", &c->light, 0 },
        { "begun", &c->begun, 0 },
        { "deviation", &c->deviation, 0 },
        { "burst", &c->burst, 0 },
    };
    if (!strcmp(key, "standard")) return c->standard = !strcmp(v, "PAL"), 0;
    if (!strcmp(key, "seed")) return c->seed = (uint32_t)x, 0;
    for (unsigned i = 0; i < sizeof K / sizeof *K; i++) {
        if (strcmp(key, K[i].name)) continue;
        if (K[i].d) *K[i].d = x;
        else *K[i].i = (int)x;
        return 0;
    }
    return -1;
}

/* The transmitters are a block ahead, on threads of their own: they know nothing of the way */
typedef struct {
    sender *s;
    float *re, *im;
    double off;
    pthread_t th;
    pthread_mutex_t mu;
    pthread_cond_t cv;
    int todo, up;
} ahead;
static ahead AH[2];
static void *sender_thread(void *arg) {
    ahead *h = arg;
    pthread_mutex_lock(&h->mu);
    for (;;) {
        while (!h->todo) pthread_cond_wait(&h->cv, &h->mu);
        pthread_mutex_unlock(&h->mu);
        sender_run(h->s, h->re, h->im, BLOCK, h->off, A.rx, RX_TAPS);
        pthread_mutex_lock(&h->mu);
        h->todo = 0;
        pthread_cond_broadcast(&h->cv);
    }
    return NULL;
}
static void ahead_wait(ahead *h) {
    if (!h->up) return;
    pthread_mutex_lock(&h->mu);
    while (h->todo) pthread_cond_wait(&h->cv, &h->mu);
    pthread_mutex_unlock(&h->mu);
}
static void ahead_start(ahead *h, sender *s, double off) {
    h->s = s, h->off = off;
    if (A.alone) {
        sender_run(s, h->re, h->im, BLOCK, off, A.rx, RX_TAPS);
        return;
    }
    if (!h->up)
        h->up = !pthread_mutex_init(&h->mu, NULL) && !pthread_cond_init(&h->cv, NULL) && !pthread_create(&h->th, NULL, sender_thread, h);
    pthread_mutex_lock(&h->mu);
    h->todo = 1;
    pthread_cond_broadcast(&h->cv);
    pthread_mutex_unlock(&h->mu);
}

static sender_conf sending(const air_conf *c, int near) {
    return (sender_conf){ .pal = near ? 0 : c->standard,
                          .on = near ? 1 : c->on,
                          .sound = c->sound,
                          .emphasis = c->emphasis,
                          .progressive = c->progressive,
                          .ppm = near ? 21 : c->ppm,
                          .khz_per_ire = 52.8 * c->deviation,
                          .burst = 0.83 * c->burst,
                          .error_mhz = near ? 0 : c->error_khz * 1e-3,
                          .hum = 7.5,
                          .sharpen = 0.3,
                          .grain = c->grain,
                          .light = c->light };
}

const air_conf *air_now(void) { return &A.c; }

void air_change(const air_conf *c) {
    const air_conf was = A.c;
    for (int k = 0; k < 2; k++) ahead_wait(&AH[k]); /* then nothing reads what changes here */
    A.c = *c;
    const sender_conf s = sending(c, 0);
    if (was.standard != c->standard || was.progressive != c->progressive || (!was.on && c->on)) {
        A.tx.c = s;
        sender_restart(&A.tx);
    }
    A.tx.c = s;
}

void air_init(const air_conf *c, void (*place)(double, air_place *), const camera_field *(*look)(void *, uint64_t, double), void *arg) {
    memset(&A, 0, sizeof A);
    A.c = *c, A.place = place, A.dice = c->seed * 2654435761u | 1;
    for (int i = 0; i < 9; i++) noise_one(&A.dice);
    const sender_conf s = sending(c, 0), n = sending(c, 1);
    sender_init(&A.tx, &s, c->seed * 977ull + 1), sender_init(&A.near, &n, c->seed * 977ull + 2);
    if (c->begun > 0) { /* in the middle of a line, if need be */
        const double T = sender_line(&A.tx);
        A.tx.line = (uint64_t)(c->begun / T), A.tx.line_at = (double)A.tx.line * T, A.tx.at = c->begun;
        A.tx.fields = (uint64_t)(c->begun / (T * sender_lines(&A.tx) / 2));
    }
    A.tx.look = look, A.tx.arg = arg, A.near.look = look, A.near.arg = arg;
    A.near.at = A.near.line_at = 0;
    for (int a = 0; a < ANTS; a++)
        noise_seed(&A.hiss[a], c->seed * 977ull + 10 + (unsigned)a), A.out[a] = aligned_alloc(64, 2 * BLOCK * sizeof(float));
    noise_seed(&A.burst, c->seed * 977ull + 20);
    for (int k = 0; k < 2; k++) A.sig[k] = calloc(BLOCK + 64, sizeof(float)), A.sig_near[k] = calloc(BLOCK + 64, sizeof(float));
    /* What waves come back from: things around the pilot, some near, some far */
    for (int i = 0; i < RAYS - 2; i++) {
        const float r = 4 * powf(60, noise_one(&A.dice)), w = 2 * (float)M_PI * noise_one(&A.dice);
        A.far[i].at[0] = r * cosf(w), A.far[i].at[1] = r * sinf(w), A.far[i].at[2] = 0.5f + 7 * noise_one(&A.dice);
        A.far[i].amp = 0.4f + 1.2f * noise_one(&A.dice);
    }
    A.alone = getenv("AIR_ALONE") != NULL;
    A.tuned = c->tx_mhz, A.next_loss = 1e18;
    A.beacon = 0.02;
    air_start(IQP_F_FOUR | IQP_F_CP_OFFLOAD | IQP_F_FAST_GAIN | IQP_F_BW(5) | IQP_F_STRIDE(4), 20);
}

void air_tune(double mhz) { A.tuned = mhz; }

static int wide(void) { return (A.flags & IQP_F_BW(15)) == IQP_F_BW(5); }

void air_start(uint32_t flags, int gain) {
    for (int k = 0; k < 2; k++) ahead_wait(&AH[k]);
    A.flags = flags;
    /* the 20 MHz channel's edges, and the 10 MHz one's */
    low_pass(A.rx, RX_TAPS, (wide() ? 9.4e6 : 4.9e6) / (SENDER_OVER * RING_RATE));
    A.gain = A.next_gain = A.sent_db = DB0 - 2 * ((DB0 - gain) / 2);
    A.wait = 0;
    const int k = (DB0 - A.gain) / FG_STEP_DB, up = (DB_MAX - A.gain) / FG_STEP_DB;
    fastgain_init(&A.fg, -(up < k ? up : k), (int)FG_STEPS - 1 - k);
    cp_mrc4_reset(&A.mrc);
    memset(&A.mrc, 0, sizeof A.mrc);
    memset(&A.pick, 0, sizeof A.pick);
    A.up = 0, A.shift[0] = A.shift[1] = 99, A.mate = 4, A.ms_n = 0;
    A.have = A.at = 0;
}

void air_gain(int gain) { A.next_gain = DB0 - 2 * ((DB0 - gain) / 2), A.wait = 2; }

/* ---- geometry */
static void turn(const float q[4], const float v[3], float o[3]) {
    const float w = q[0], x = q[1], y = q[2], z = q[3];
    const float a = 2 * (y * v[2] - z * v[1]), b = 2 * (z * v[0] - x * v[2]), c = 2 * (x * v[1] - y * v[0]);
    o[0] = v[0] + w * a + y * c - z * b, o[1] = v[1] + w * b + z * a - x * c, o[2] = v[2] + w * c + x * b - y * a;
}
static float dot(const float a[3], const float b[3]) { return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]; }
static void cross(const float a[3], const float b[3], float o[3]) {
    o[0] = a[1] * b[2] - a[2] * b[1], o[1] = a[2] * b[0] - a[0] * b[2], o[2] = a[0] * b[1] - a[1] * b[0];
}

/* The drone's antenna stands along its body's up. The field it sends toward d (unit): two real vectors, a quarter turn apart. One of circular
 * polarization has two, a plain dipole one. Both have their null along the antenna, 20 dB down */
static float sent(const float up[3], const float d[3], int dipole, float e[2][3]) {
    float side[3], along[3];
    cross(d, up, side);
    const float sine = sqrtf(dot(side, side)), g = 1.26f * sqrtf(sine * sine + 0.01f), n = 1 / fmaxf(sine, 1e-3f);
    for (int i = 0; i < 3; i++) side[i] *= n;
    cross(side, d, along);
    for (int i = 0; i < 3; i++) e[0][i] = along[i] * g * (dipole ? 1 : 0.7071f), e[1][i] = dipole ? 0 : side[i] * g * 0.7071f;
    return 20 * log10f(g / 1.26f);
}

static float head[3][3]; /* right, up, front */
static void head_turn(void) {
    const float cy = cosf(A.yaw), sy = sinf(A.yaw), cp = cosf(A.pitch), sp = sinf(A.pitch);
    const float right[3] = { cy, -sy, 0 }, front[3] = { sy * cp, cy * cp, sp };
    memcpy(head[0], right, sizeof right), memcpy(head[2], front, sizeof front), cross(right, front, head[1]);
}

/* One wave from direction d (unit, from the antenna to where it comes from), `far` m long, field e */
static void ray(gains *g, float amp, float far, float more, const float d[3], float e[2][3]) {
    for (int a = 0; a < ANTS; a++) {
        const float ca = cosf(ANT[a].look), sa = sinf(ANT[a].look);
        const float f = d[0] * (head[2][0] * ca + head[0][0] * sa) + d[1] * (head[2][1] * ca + head[0][1] * sa) +
                        d[2] * (head[2][2] * ca + head[0][2] * sa);
        const float dir = 1.41f * powf(fmaxf((1 + f) / 2, 0.02f), ANT[a].sharp / 2);
        float pol[3], shift = 0;
        for (int i = 0; i < 3; i++) {
            pol[i] = ANT[a].pol[0] * head[0][i] + ANT[a].pol[1] * head[1][i];
            shift += d[i] * (ANT[a].at[0] * head[0][i] + ANT[a].at[1] * head[1][i] + ANT[a].at[2] * head[2][i]);
        }
        const float r = amp * dir * dot(e[0], pol), i = amp * dir * dot(e[1], pol);
        const double turns = ((double)far - shift) / WAVE, w = -2 * M_PI * (turns - floor(turns));
        const float c = (float)cos(w), s = (float)sin(w), re = r * c - i * s, im = r * s + i * c;
        const float n = more * (RING_RATE / 2.998e8f);
        int k = 0;
        while (k < TAPS - 2 && (float)TAP[k + 1] <= n) k++;
        const float part = fminf(1, fmaxf(0, (n - (float)TAP[k]) / (float)(TAP[k + 1] - TAP[k])));
        g->re[a][k] += re * (1 - part), g->im[a][k] += im * (1 - part), g->re[a][k + 1] += re * part, g->im[a][k + 1] += im * part;
    }
}

/* Amplitudes are of 1 mW into the antenna's cable: 0 dBm */
static void way(gains *g, const air_place *p, double mw, int dipole, int own) {
    static const float EAR[3] = { 0, 0, 1.7f };
    float up[3], e[2][3], d[3], loss = 0;
    memset(g, 0, sizeof *g);
    turn(p->q, (const float[3]){ 0, 0, -1 }, up);
    for (int i = 0; i < 3; i++) d[i] = p->p[i] - EAR[i];
    const float far = fmaxf(1, sqrtf(dot(d, d))), unit = (float)sqrt(mw) * WAVE / (4 * (float)M_PI) * powf(10, (float)-A.c.gain_loss / 20);
    for (int i = 0; i < 3; i++) d[i] /= far;
    const float to[3] = { -d[0], -d[1], -d[2] };
    const float null = sent(up, to, dipole, e);
    if (own) loss = walls_loss(EAR, p->p);
    ray(g, unit / far * powf(10, -loss / 20), far, 0, d, e);
    /* the ground, 5.8 GHz on grass: rough, so less of it the steeper */
    const float z = p->p[2] + EAR[2], flat = hypotf(p->p[0], p->p[1]), long2 = sqrtf(flat * flat + z * z), graze = z / long2;
    if (A.c.ground > 0) {
        const float rough = expf(-2 * powf(2 * (float)M_PI * 0.02f * graze / WAVE * 2, 2)), n = sqrtf(6 - 1 + graze * graze),
                    ro = (graze - n) / (graze + n);
        const float down[3] = { p->p[0] / long2, p->p[1] / long2, -z / long2 },
                    back[3] = { -p->p[0] / long2, -p->p[1] / long2, -z / long2 };
        sent(up, back, dipole, e);
        for (int k = 0; k < 2; k++) e[k][2] = -e[k][2];
        ray(g, (float)A.c.ground * ro * rough * unit / long2 * powf(10, -loss / 20), long2, long2 - far, down, e);
    }
    /* what comes back from things around: always there, also behind a wall */
    const float each = unit / far * powf(10, (float)-A.c.scatter / 20) * sqrtf(1.0f / (RAYS - 2));
    for (int k = 0; k < RAYS - 2; k++) {
        float a[3], b[3];
        for (int i = 0; i < 3; i++) a[i] = A.far[k].at[i] - p->p[i], b[i] = A.far[k].at[i] - EAR[i];
        const float la = fmaxf(1, sqrtf(dot(a, a))), lb = sqrtf(dot(b, b));
        for (int i = 0; i < 3; i++) a[i] /= la, b[i] /= lb;
        sent(up, a, dipole, e);
        ray(g, each * A.far[k].amp * powf(10, -fminf(loss, 12) / 20), la + lb, la + lb - far, b, e);
    }
    if (!own) return;
    A.s.metres = far, A.s.wall_db = loss, A.s.null_db = null;
}

/* ---- the block */
static void gains_at(double t, gains *g, gains *near) {
    air_place p;
    A.place(t, &p);
    if (A.c.head) {
        const float want = atan2f(p.p[0], p.p[1]), high = atan2f(p.p[2] - 1.7f, fmaxf(3, hypotf(p.p[0], p.p[1])));
        const float k = A.have_g ? SLICE / (0.35f * RING_RATE) : 1;
        A.yaw += k * remainderf(want - A.yaw, 2 * (float)M_PI), A.pitch += k * (fminf(high, 0.9f) - A.pitch);
    }
    head_turn();
    way(g, &p, A.c.power_mw, A.c.dipole, 1);
    if (A.c.near_mhz <= 0) return;
    const air_place other = { { (float)A.c.near_m * 0.8f, (float)A.c.near_m * 0.6f, 12 + 2 * sinf((float)t) },
                              { cosf(0.1f), 0, sinf(0.1f), 0 } };
    way(near, &other, A.c.near_mw, 0, 0);
}

static void wifi_plan(double from, double to) {
    if (A.c.wifi_dbm == 0 || A.wifi_to > from) return;
    double at = 1e18, last = 0;
    if (A.beacon < to) at = A.beacon, last = 0.4e-3, A.beacon += 0.1024;
    else if (noise_one(&A.dice) < A.c.wifi_load * (to - from) / 1.5e-3) at = from, last = 1e-3 + 2e-3 * noise_one(&A.dice);
    if (at > 1e17) return;
    A.wifi_from = at, A.wifi_to = at + last, A.wifi_amp = (float)pow(10, A.c.wifi_dbm / 20);
    for (int a = 0; a < ANTS; a++) {
        const float w = 2 * (float)M_PI * noise_one(&A.dice), m = powf(10, -9 * noise_one(&A.dice) / 20);
        A.wifi_g[a][0] = m * cosf(w), A.wifi_g[a][1] = m * sinf(w);
    }
}

#define LEAD 32
/* What one block's antennas share, and the threads that make them. Not OpenMP: the goggles' build of this has none */
static struct {
    gains g[BLOCK / SLICE + 1], near[BLOCK / SLICE + 1];
    float hiss[ANTS][2 * BLOCK], wifi[2 * BLOCK];
    double t0;
    float full, own;
    int heard, other, burst;
} J;

static void antenna(int a) {
    float *const o = A.out[a], *const h = J.hiss[a];
    noise_fill(&A.hiss[a], h, 2 * BLOCK);
    /* the ring has twice the samples: twice the noise, of which the hook's mean takes half */
    const float level = J.own * powf(10, ANT[a].noise / 20);
    for (int i = 0; i < 2 * BLOCK; i++) o[i] = level * h[i];
    for (int k = 0; k < BLOCK / SLICE; k++) {
        float *const x = o + 2 * k * SLICE;
        for (int n = 0; n < (J.other ? 2 : 1); n++) {
            const gains *from = n ? &J.near[k] : &J.g[k], *to = from + 1;
            if (!n && !J.heard) continue;
            const float *const sr = (n ? A.sig_near : A.sig)[0] + LEAD + k * SLICE, *const si =
                                                                                        (n ? A.sig_near : A.sig)[1] + LEAD + k * SLICE;
            for (int m = 0; m < TAPS; m++) {
                const float r0 = from->re[a][m], i0 = from->im[a][m], dr = (to->re[a][m] - r0) / SLICE, di = (to->im[a][m] - i0) / SLICE;
                const float *const p = sr - TAP[m], *const q = si - TAP[m];
#pragma omp simd
                for (int i = 0; i < SLICE; i++) {
                    const float r = r0 + dr * (float)i, j = i0 + di * (float)i;
                    x[2 * i] += r * p[i] - j * q[i], x[2 * i + 1] += r * q[i] + j * p[i];
                }
            }
        }
    }
    if (J.burst) {
        const int b0 = (int)fmax(0, (A.wifi_from - J.t0) * RING_RATE), b1 = (int)fmin(BLOCK, (A.wifi_to - J.t0) * RING_RATE);
        const float r = A.wifi_amp * A.wifi_g[a][0], j = A.wifi_amp * A.wifi_g[a][1];
        for (int i = b0; i < b1; i++)
            o[2 * i] += r * J.wifi[2 * i] - j * J.wifi[2 * i + 1], o[2 * i + 1] += r * J.wifi[2 * i + 1] + j * J.wifi[2 * i];
    }
    /* the receiver takes its offset out by a slow mean, and with it a part of a carrier that stands still */
    for (int k = 0; k < (int)BLOCK; k += 32) {
        float sr = 0, si = 0;
        const float dr = DC_PART * A.dc[a][0], di = DC_PART * A.dc[a][1];
        for (int i = 0; i < 32; i++)
            sr += o[2 * (k + i)], si += o[2 * (k + i) + 1], o[2 * (k + i)] = J.full * (o[2 * (k + i)] - dr),
                                                                       o[2 * (k + i) + 1] = J.full * (o[2 * (k + i) + 1] - di);
        const float f = 32 / (float)(DC_TAU * RING_RATE);
        A.dc[a][0] += f * (sr / 32 - A.dc[a][0]), A.dc[a][1] += f * (si / 32 - A.dc[a][1]);
    }
}

static struct {
    pthread_mutex_t mu;
    pthread_cond_t begin, end;
    unsigned turn;
    int left, up;
} W = { .mu = PTHREAD_MUTEX_INITIALIZER, .begin = PTHREAD_COND_INITIALIZER, .end = PTHREAD_COND_INITIALIZER };

static void *antenna_thread(void *arg) {
    const int a = (int)(intptr_t)arg;
    pthread_mutex_lock(&W.mu);
    for (unsigned done = 0;;) {
        while (W.turn == done) pthread_cond_wait(&W.begin, &W.mu);
        done = W.turn;
        pthread_mutex_unlock(&W.mu);
        antenna(a);
        pthread_mutex_lock(&W.mu);
        if (!--W.left) pthread_cond_signal(&W.end);
    }
    return NULL;
}

static void antennas(void) {
    if (!A.alone && !W.up) { /* the last ones are made here: all of them when no thread could be started */
        pthread_t th;
        while (W.up < ANTS - 1 && !pthread_create(&th, NULL, antenna_thread, (void *)(intptr_t)W.up)) pthread_detach(th), W.up++;
    }
    pthread_mutex_lock(&W.mu);
    W.left = W.up, W.turn++;
    pthread_cond_broadcast(&W.begin);
    pthread_mutex_unlock(&W.mu);
    for (int a = W.up; a < ANTS; a++) antenna(a);
    pthread_mutex_lock(&W.mu);
    while (W.left) pthread_cond_wait(&W.end, &W.mu);
    pthread_mutex_unlock(&W.mu);
}

static void block_make(void) {
    gains *const g = J.g, *const near = J.near;
    const double t0 = A.t, dt = 1.0 / RING_RATE, off = A.c.tx_mhz - A.tuned, off2 = A.c.near_mhz - A.tuned;
    const int other = A.c.near_mhz > 0 && fabs(off2) < 40, slices = BLOCK / SLICE;
    if (!A.have_g) gains_at(t0, &A.g, &A.g_near), A.have_g = 1;
    g[0] = A.g, near[0] = A.g_near;
    for (int k = 1; k <= slices; k++) gains_at(t0 + k * SLICE * dt, &g[k], &near[k]);
    A.g = g[slices], A.g_near = near[slices];
    wifi_plan(t0, t0 + BLOCK * dt);
    const int burst = A.c.wifi_dbm != 0 && A.wifi_from < t0 + BLOCK * dt && A.wifi_to > t0;
    if (burst) noise_fill(&A.burst, J.wifi, 2 * BLOCK);
    /* a transmitter far off the channel is still worked out: it comes back when it is tuned to */
    for (int k = 0; k < 2; k++) {
        ahead *h = &AH[k];
        const int want = k ? other : 1;
        if (!want) continue;
        if (!h->re)
            h->re = malloc(BLOCK * sizeof(float)), h->im = malloc(BLOCK * sizeof(float)),
            ahead_start(h, k ? &A.near : &A.tx,
                        k                ? off2
                        : fabs(off) < 40 ? off
                                         : 0);
        ahead_wait(h);
        float *const *to = k ? A.sig_near : A.sig;
        memcpy(to[0] + LEAD, h->re, BLOCK * sizeof(float)), memcpy(to[1] + LEAD, h->im, BLOCK * sizeof(float));
        if (!k) A.seen = A.tx;
        ahead_start(h, k ? &A.near : &A.tx, k ? off2 : fabs(off) < 40 ? off : 0);
    }
    const int heard = fabs(off) < 40;
    /* 0 dBm at a gain of 0 dB in 16-bit steps: the quietest receiver's noise is 5.5 dB of an 8-bit step squared at 35 dB, measured on one pair */
    const float full = 16 * powf(10, (5.5f - 35 + 97) / 20), own = powf(10, (float)A.c.noise_dbm / 20);
    J.t0 = t0, J.full = full, J.own = own, J.heard = heard, J.other = other, J.burst = burst;
    antennas();
    for (int k = 0; k < 2; k++)
        memcpy(A.sig[k], A.sig[k] + BLOCK, LEAD * sizeof(float)), memcpy(A.sig_near[k], A.sig_near[k] + BLOCK, LEAD * sizeof(float));
    /* what the best sum of the four would have */
    float sum = 0;
    for (int a = 0; a < ANTS; a++) {
        float re = 0, im = 0;
        for (int m = 0; m < TAPS; m++) re += A.g.re[a][m], im += A.g.im[a][m];
        const float p = heard && A.c.on ? re * re + im * im : 0, n = own * own * powf(10, ANT[a].noise / 10);
        A.s.dbm[a] = 10 * log10f(p + 1e-20f), A.s.noise_dbm[a] = 10 * log10f(n);
        sum += p / n;
    }
    A.s.cn_db = 10 * log10f(sum + 1e-9f) + 10 * log10f(15.36f / 10);
    A.t = t0 + BLOCK * dt, A.have = BLOCK, A.at = 0;
}

/* ---- the hook */
static float gain_now(void) { return powf(10, (float)A.gain / 20); }

static inline int step16(float v) { /* the converter: 12 bits, and what comes before it gives way softly */
    const float m = v < 0 ? -v : v, over = m > 1500 ? m - 1500 : 0, x = m - over + over / (1 + over / 520);
    return (int)__builtin_floorf((v < 0 ? -x : x) + 0.5f);
}

/* Samples [at, at + n) of the ring for two or one antennas, as 16 bits; stride 2: every other one, as at 10 MHz */
static void ring16(uint32_t *to, int a, int b, int n) {
    const float g = gain_now();
    for (int i = 0; i < n; i++) {
        const float *x = A.out[a] + 2 * (A.at + i), *y = A.out[b] + 2 * (A.at + i);
        to[2 * i] = ((uint32_t)step16(g * x[0]) & 0xffff) | (uint32_t)step16(g * x[1]) << 16;
        to[2 * i + 1] = a == b ? 0 : ((uint32_t)step16(g * y[0]) & 0xffff) | (uint32_t)step16(g * y[1]) << 16;
    }
}
static void ring8(uint32_t *to, int n) {
    const float g = gain_now();
    int8_t *const o = (int8_t *)to;
    for (int a = 0; a < ANTS; a++) {
        const float *x = A.out[a] + 2 * A.at;
        int v[2 * PIECE_N];
#pragma GCC ivdep
        for (int i = 0; i < 2 * n; i++) v[i] = step16(g * x[i]) >> 4;
        for (int i = 0; i < n; i++) o[8 * i + 2 * a] = (int8_t)v[2 * i], o[8 * i + 2 * a + 1] = (int8_t)v[2 * i + 1];
    }
}

/* fg_frame() of hook.c: a change is in the samples a frame or two later */
static int gain_follow(uint32_t peak, uint32_t full, uint32_t looked, uint32_t n) {
    if (!(A.flags & IQP_F_FAST_GAIN)) return 0;
    if (A.wait) return A.gain + IQP_GAIN_ZERO;
    if (n >= 1024 && fastgain_frame(&A.fg, n, peak, full, looked)) A.next_gain = A.sent_db - FG_STEP_DB * A.fg.d, A.wait = 2;
    return A.gain + IQP_GAIN_ZERO;
}
static void gain_step(void) {
    if (!A.wait || --A.wait) return;
    A.epoch += A.gain != A.next_gain;
    A.gain = A.next_gain;
}

static uint32_t span16(const uint32_t *x, int n, int stride, uint32_t *full, uint32_t *looked) {
    uint32_t pk = 0;
    for (int i = 0; i < n; i += 16) {
        IQP_PEAK_UPDATE(pk, x[i * stride]);
        for (int h = 0; h < 32; h += 16) *full += (uint32_t)abs((int16_t)(x[i * stride] >> h)) >= FG_TOP, *looked += 1;
    }
    return pk;
}

/* The receivers' own meters once a millisecond, and pk_antenna_mate() */
static void antennas_choose(int n) {
    for (int a = 0; a < ANTS; a++)
        for (int i = 0; i < n; i += 16) {
            const float *x = A.out[a] + 2 * (A.at + i);
            A.ms[a] += x[0] * x[0] + x[1] * x[1];
        }
    if ((A.ms_n += n) < RING_RATE / 1000) return;
    const float g = gain_now();
    for (int a = 0; a < ANTS; a++) A.power[a] = (uint32_t)fminf(0xffffff, A.ms[a] * 16 / (float)A.ms_n * g * g), A.ms[a] = 0;
    A.ms_n = 0;
    A.pick.hi = 1650u * 1650u, A.pick.lo = A.pick.hi / 2;
    const uint32_t best = antenna_pick(&A.pick, A.power);
    uint32_t pick = best;
    for (uint32_t i = 0; i < ANTS; i++) {
        const uint32_t s = A.pick.over[i] ? 1 : A.power[i];
        if (i != best && (pick == best || s > A.power[pick])) pick = i;
    }
    if (A.mate < ANTS && A.mate != best && A.power[pick] / 5 * 5 <= A.power[A.mate] / 5 * 7) pick = A.mate;
    A.mate = pick;
}

static int put(uint8_t *to, int fmt, int ant, int shift, int n, uint32_t peak, int bytes) {
    const struct iqp_frame_hdr h = { IQP_MAGIC, A.seq++, (uint8_t)(fmt | ant << 4), (uint8_t)shift, (uint16_t)n, (uint16_t)peak, A.lost };
    memcpy(to, &h, sizeof h);
    A.lost = 0;
    return (int)sizeof h + bytes;
}

static int frame_make(uint8_t *to) {
    static uint32_t ring[4 * PIECE_N];
    uint8_t *const body = to + sizeof(struct iqp_frame_hdr);
    const int stride = wide() ? 4 : 2, four = (A.flags & IQP_F_FOUR) != 0, cp = four && (A.flags & IQP_F_CP_OFFLOAD),
              two = !four && (A.flags & IQP_F_COMBINE);
    const int n = IQP_SMALL_N;
    uint32_t full = 0, looked = 0, peak = 0;
    if (four) {
        ring8(ring, PIECE_N);
        if (stride == 2)
            for (int i = 0; i < n; i++) ring[2 * i] = ring[4 * i], ring[2 * i + 1] = ring[4 * i + 1];
    }
    if (cp) {
        A.mrc.how = CP_W_SMOOTH;
        const uint32_t up = A.up;
        peak = cp_mrc4_run(&A.mrc, ring, (uint32_t)n, (uint32_t)stride, stride == 4 ? 3 : 2, up, FG_TOP >> 4, body + IQP_IQ8_MRC4_PRELUDE,
                           &full, &looked);
        uint32_t w[4];
        for (int a = 0; a < 4; a++) w[a] = IQP_IQ8_MRC4_POWER((uint32_t)A.mrc.p[a]);
        w[0] |= up << 24;
        memcpy(body, w, sizeof w);
        A.up = cp_up(peak >> 4);
        return put(to, IQP_FMT_IQ8_MRC4, 0, gain_follow(peak, full, looked, (uint32_t)n), n, peak, IQP_IQ8_MRC4_PRELUDE + 2 * n);
    }
    if (four) {
        for (int i = 0; i < n; i++) {
            uint32_t u[2] = { ring[stride * i], ring[stride * i + 1] };
            if (stride == 4) u[0] = cp_shadd8(u[0], ring[4 * i + 2]), u[1] = cp_shadd8(u[1], ring[4 * i + 3]);
            memcpy(body + 8 * i, u, 8);
            for (int j = 0; j < 8 && i % 32 == 0; j++) {
                const uint32_t v = (uint32_t)abs((int8_t)body[8 * i + j]);
                peak = v > peak ? v : peak;
                full += v >= FG_TOP >> 4;
                looked++;
            }
        }
        peak <<= 4;
        return put(to, IQP_FMT_IQ8X4, 0, gain_follow(peak, full, looked, (uint32_t)n), n, peak, 8 * n);
    }
    static uint8_t lut[IQP_LUT_SIZE];
    if (!lut[1]) iqp_build_phase_lut(lut);
    antennas_choose(PIECE_N);
    const uint32_t best = A.pick.now, mate = two && A.mate < ANTS ? A.mate : best, lo = best < mate ? best : mate,
                   hi = best < mate ? mate : best;
    ring16(ring, (int)lo, (int)hi, PIECE_N);
    if (stride == 2)
        for (int i = 0; i < n; i++) ring[2 * i] = ring[4 * i], ring[2 * i + 1] = ring[4 * i + 1];
    const uint32_t pa = span16(ring, n, stride, &full, &looked), pb = two ? span16(ring + 1, n, stride, &full, &looked) : 0;
    A.shift[0] = iqp_pick_shift(IQP_FMT_PHASE8, pa, A.shift[0]);
    if (two) A.shift[1] = iqp_pick_shift(IQP_FMT_PHASE8, pb, A.shift[1]);
    peak = fastgain_peak(pa > pb ? pa : pb, A.pick.over[0] | A.pick.over[1] | A.pick.over[2] | A.pick.over[3]);
    const int fast = gain_follow(peak, full, looked, (uint32_t)n);
    if (two) {
        body[0] = (uint8_t)hi, body[1] = (uint8_t)A.shift[1], body[2] = lo != hi, body[3] = 0;
        uint16_t *d = (uint16_t *)(void *)(body + IQP_PH8X2_PRELUDE);
        if (stride == 4) iqp_ph8x2_loop4(ring, d, d + n, A.shift[0], A.shift[1], lut);
        else iqp_ph8x2_loop2(ring, d, d + n, A.shift[0], A.shift[1], lut);
        if (lo == hi)
            for (int i = 0; i < n; i++) body[IQP_PH8X2_PRELUDE + 2 * i + 1] = 0;
        return put(to, IQP_FMT_PH8X2, (int)lo, fast ? fast : (int)A.shift[0], n, peak, IQP_PH8X2_PRELUDE + 2 * n);
    }
    if (stride == 4)
        for (int i = 0; i < n; i++) body[i] = (uint8_t)iqp_phase_byte(iqp_shadd16(ring[4 * i], ring[4 * i + 2]), A.shift[0], lut);
    else
        for (int i = 0; i < n; i++) body[i] = (uint8_t)iqp_phase_byte(ring[2 * i], A.shift[0], lut);
    return put(to, IQP_FMT_PHASE8, (int)best, fast ? fast : (int)A.shift[0], n, peak, n);
}

int air_frame(uint8_t *to, int *gain, int *led, uint32_t *epoch) {
    int bytes = 0;
    for (int kept = 0; !kept;) {
        if (A.at >= A.have) {
            block_make();
            if (A.c.lose > 0 && A.next_loss > 1e17) A.next_loss = A.t - log(noise_one(&A.dice) + 1e-9) / A.c.lose;
            if (A.c.lose <= 0) A.next_loss = 1e18;
        }
        const double now = A.t - (double)(A.have - A.at) / RING_RATE;
        kept = now < A.next_loss;
        if (kept) bytes = frame_make(to);
        else A.lost += IQP_SMALL_N, A.next_loss = now - log(noise_one(&A.dice) + 1e-9) / A.c.lose;
        *gain = A.gain;
        A.at += PIECE_N;
        gain_step();
    }
    *led = (A.flags & IQP_F_FAST_GAIN) != 0, *epoch = A.epoch;
    A.s.gain = A.gain;
    return bytes;
}

double air_time(void) { return A.t - (double)(A.have - A.at) / RING_RATE; }

void air_line(double back, double *line, double *whole, uint64_t *field) {
    /* the filters between the camera and the ring: 7 samples of the camera's, 7.75 of the channel's */
    sender_where(&A.seen, (A.have - A.at) + 2 * back + 14.75, line, whole, field);
}

void air_look(air_state *s) { *s = A.s; }
