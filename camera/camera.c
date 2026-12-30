/* SPDX-License-Identifier: AGPL-3.0-or-later */
/* The drone's camera and DJI's video link, modelled: 50 pictures a second of a made-up world (world.c), from where the flight really is,
 * through a model of the O3's and O4's lens (geo.c), with a rolling shutter and changing exposure.
 *   camera MEMORY SEED [FULL]  flight states on standard input, 10 doubles each: time in s, east, north, up in m, attitude w x y z (north east
 *                          down), tilt of the camera in degrees, delay of the video link in ms. Pictures are drawn while a page reads
 *                          them, or always with FULL=1. Out comes a line for each: where it was taken. */
#include <math.h>
#include <pthread.h>

#define STB_IMAGE_WRITE_IMPLEMENTATION
#define STBI_WRITE_NO_STDIO
#include "stb_image_write.h"

#include "camera/world.h"
#include "analog/native/live.h"
#include "camera/field.h"

#define STATES  1024
#define READOUT 0.012
#define VIEW    124.0f

typedef struct {
    double t;
    hh_v3 p;
    hh_q q;
    double tilt, delay;
} state;

static state past[STATES];
static unsigned count;
static pthread_mutex_t mutex = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t came = PTHREAD_COND_INITIALIZER;
static video *V;

static void *listen(void *arg) {
    (void)arg;
    static const hh_q ENU_NED = { 0, 0.70710678f, 0.70710678f, 0 };
    double in[10];
    while (fread(in, sizeof in, 1, stdin) == 1) {
        const hh_q q = { (float)in[4], (float)in[5], (float)in[6], (float)in[7] };
        pthread_mutex_lock(&mutex);
        past[count++ % STATES] = (state){ in[0], { (float)in[1], (float)in[2], (float)in[3] }, hh_q_mul(ENU_NED, q), in[8], in[9] };
        pthread_cond_signal(&came);
        pthread_mutex_unlock(&mutex);
    }
    _exit(0);
}

/* A copy of the states around a picture, once they are there */
typedef struct {
    state s[16];
    int n;
} span;
static span span_at(double t) {
    span o = { .n = 0 };
    pthread_mutex_lock(&mutex);
    while (!count || past[(count - 1) % STATES].t < t + READOUT) pthread_cond_wait(&came, &mutex);
    unsigned first = count - 1;
    while (first > 0 && count - first < STATES - 1 && past[first % STATES].t > t - READOUT) first--;
    for (unsigned i = first; i < count && o.n < 16; i++) o.s[o.n++] = past[i % STATES];
    pthread_mutex_unlock(&mutex);
    return o;
}

static void at(const span *o, double t, hh_v3 *p, hh_q *q) {
    int i = 0;
    while (i < o->n - 2 && o->s[i + 1].t <= t) i++;
    const state *a = &o->s[i], *b = o->n > 1 ? a + 1 : a;
    const float k = b->t > a->t ? (float)fmax(0, fmin(1, (t - a->t) / (b->t - a->t))) : 0;
    *p = hh_v3_add(a->p, hh_v3_mul(hh_v3_sub(b->p, a->p), k));
    *q = hh_q_slerp(a->q, b->q, k);
}

static uint8_t rgb[VIDEO_H][VIDEO_W][3], wait_rgb[VIDEO_H][VIDEO_W][3];
static hh_v3 ray[VIDEO_H][VIDEO_W];
static hh_lens lens;

static void render(const span *o, double t, hh_q body_cam, float light) {
#pragma omp parallel for schedule(dynamic, 8)
    for (int y = 0; y < VIDEO_H; y++) {
        hh_v3 p;
        hh_q q;
        at(o, t + ((y + 0.5) / VIDEO_H - 0.5) * READOUT, &p, &q);
        q = hh_q_mul(q, body_cam);
        for (int x = 0; x < VIDEO_W; x++) {
            float c[3];
            sim_look(p, hh_q_rot(q, ray[y][x]), c);
            for (int k = 0; k < 3; k++) rgb[y][x][k] = (uint8_t)(255 * fmaxf(0, fminf(1, light * c[k])));
        }
    }
}

/* ---- pictures for the page, on a thread of their own */
static pthread_mutex_t jpeg_mutex = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t jpeg_came = PTHREAD_COND_INITIALIZER;
static uint32_t jpeg_number;
typedef struct {
    uint32_t len;
    uint8_t *to;
} jpeg_out;
static void jpeg_put(void *ctx, void *data, int n) {
    jpeg_out *o = ctx;
    if (o->len + (uint32_t)n <= JPEG_MAX) memcpy(o->to + o->len, data, (size_t)n);
    o->len += (uint32_t)n;
}
static void *jpegs(void *arg) {
    (void)arg;
    static uint8_t mine[VIDEO_H][VIDEO_W][3];
    for (uint32_t done = 0;;) {
        pthread_mutex_lock(&jpeg_mutex);
        while (jpeg_number == done) pthread_cond_wait(&jpeg_came, &jpeg_mutex);
        done = jpeg_number;
        memcpy(mine, wait_rgb, sizeof mine);
        pthread_mutex_unlock(&jpeg_mutex);
        video_slot *s = &V->slot[done % VIDEO_SLOTS];
        jpeg_out out = { 0, s->jpeg };
        stbi_write_jpg_to_func(jpeg_put, &out, VIDEO_W, VIDEO_H, 3, mine, 80);
        if (s->number == done && out.len <= JPEG_MAX) __atomic_store_n(&s->jpeg_len, out.len, __ATOMIC_RELEASE);
    }
    return NULL;
}
static void jpeg_ask(uint32_t number) {
    if (number % 2 || now_us() - V->watched_us > 2000000 || pthread_mutex_trylock(&jpeg_mutex)) return;
    memcpy(wait_rgb, rgb, sizeof rgb);
    jpeg_number = number;
    pthread_cond_signal(&jpeg_came);
    pthread_mutex_unlock(&jpeg_mutex);
}

/* The link stutters: 60 ms every few seconds, and half a second now and then */
static int frozen(uint32_t number) {
    const double t = number / (double)FPS, stall = fmod(t, 31);
    return number > 1 && (fmod(t, 7.3) < 0.06 || (stall > 24 && stall < 24.5));
}

static void ready(void) {
    hh_lens_init(&lens, VIEW * HH_RAD, (float)VIDEO_W / VIDEO_H);
    for (int y = 0; y < VIDEO_H; y++)
        for (int x = 0; x < VIDEO_W; x++) ray[y][x] = hh_lens_ray(&lens, ((float)x + 0.5f) / VIDEO_W, ((float)y + 0.5f) / VIDEO_H);
    clear_field();
}

/* Stored pictures: on standard input for each "TILT LIGHT N" and N times "SECONDS W X Y Z EAST NORTH UP" around it, out come length and JPEG */
static int again(void) {
    static uint8_t bytes[JPEG_MAX];
    float tilt, light;
    span o;
    while (scanf("%f %f %d", &tilt, &light, &o.n) == 3 && o.n > 0 && o.n <= 16) {
        for (int i = 0; i < o.n; i++) {
            state *s = &o.s[i];
            if (scanf("%lf %f %f %f %f %f %f %f", &s->t, &s->q.w, &s->q.x, &s->q.y, &s->q.z, &s->p.x, &s->p.y, &s->p.z) != 8) return 1;
        }
        render(&o, 0, hh_cam_q(tilt * HH_RAD), light);
        jpeg_out out = { 0, bytes };
        stbi_write_jpg_to_func(jpeg_put, &out, VIDEO_W, VIDEO_H, 3, rgb, 80);
        if (out.len > JPEG_MAX) return 1;
        fwrite(&out.len, sizeof out.len, 1, stdout);
        fwrite(bytes, 1, out.len, stdout);
        fflush(stdout);
    }
    return 0;
}

int main(int argc, char **argv) {
    if (argc == 2) return ready(), again();
    if (argc != 3 && argc != 4) return 2;
    const int force_full = argc == 4 && atoi(argv[3]);
    setvbuf(stdout, NULL, _IOLBF, 0);
    uint32_t rng = (uint32_t)atoi(argv[2]) * 77 + 5;
    V = video_open(argv[1], 1);
    raw_pictures *const raw = getenv("TGEMU_RAW") ? shared(getenv("TGEMU_RAW"), sizeof(raw_pictures), 1) : NULL;
    if (!V) return 1;
    ready();
    pthread_t t;
    pthread_create(&t, NULL, listen, NULL);
    pthread_create(&t, NULL, jpegs, NULL);
    __atomic_store_n(&V->magic, VIDEO_MAGIC, __ATOMIC_RELEASE);
    float light = 1, light_to = 1;
    int64_t next = now_us() / 20000 * 20000;
    uint32_t number = V->newest;
    hh_v3 p = { 0 };
    hh_q q = { 1, 0, 0, 0 };
    for (;;) {
        next += 1000000 / FPS;
        const double when = (double)next * 1e-6;
        const span o = span_at(when);
        const state *last = &o.s[o.n - 1];
        const hh_q body_cam = hh_cam_q((float)last->tilt * HH_RAD);
        const video_slot *before = &V->slot[number % VIDEO_SLOTS];
        video_slot *s = &V->slot[++number % VIDEO_SLOTS];
        const int full = force_full || raw || now_us() - __atomic_load_n(&V->watched_us, __ATOMIC_ACQUIRE) <= 2000000;
        __atomic_store_n(&s->number, 0, __ATOMIC_RELEASE);
        s->jpeg_len = 0;
        s->tilt = (float)last->tilt, s->light = light;
        s->due_us = next + (int64_t)(last->delay * 1000);
        if (frozen(number) && !raw) { /* it is the digital link that stalls */
            s->taken_us = before->taken_us;
        } else {
            if (number % 40 == 0) light_to = 0.85f + 0.3f * sim_rand(&rng);
            light += 0.06f * (light_to - light);
            if (full) render(&o, when, body_cam, light);
            if (raw) {
                raw_slot *r = &raw->slot[number % RAW_SLOTS];
                memcpy(r->rgb, rgb, sizeof rgb), r->taken_us = next, r->number = number;
                __atomic_store_n(&raw->newest, number, __ATOMIC_RELEASE);
            }
            at(&o, when, &p, &q);
            s->taken_us = next;
        }
        if (now_us() > s->due_us) V->late++;
        memcpy(s->mid_body, &q, sizeof q), memcpy(s->mid_from, &p, sizeof p);
        __atomic_store_n(&s->number, number, __ATOMIC_RELEASE);
        __atomic_store_n(&V->newest, number, __ATOMIC_RELEASE);
        printf("%u %lld %.6f %.6f %.6f %.6f %.3f %.3f %.3f %.2f %.3f\n", number, (long long)s->taken_us, (double)q.w, (double)q.x,
               (double)q.y, (double)q.z, (double)p.x, (double)p.y, (double)p.z, (double)s->tilt, (double)s->light);
        if (full) jpeg_ask(number);
        if (now_us() - next > 500000) next = now_us(); /* after a stall: go on from now */
    }
}
