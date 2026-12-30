/* SPDX-License-Identifier: AGPL-3.0-or-later */
/* x86 emulator: the Analog mod's view/radio.c against the made-up air instead of a Sparrow2 hook on USB.
 *
 * The mod's own service, scanner, audience and viewer keep their real radio calls (radio_open, radio_tune, radio_start,
 * radio_next, radio_stop and so on); this file stands where view/radio.c sits in the x86 build and hands them frames from
 * analog/native/air.c at the stream's rate. The air's settings, if any, are key=value lines in TG_PATH_ANALOG_DIR/air. */
#include "radio.h"

#include <math.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/prctl.h>
#include <time.h>
#include <unistd.h>

#include "tg_contract.h"
#include "air.h"
#include "walls.h"

#define BEHIND 60000 /* us: the camera's picture is drawn by then */
#define LATE   200000
#define FRAMES 32 /* 4 ms */

static struct {
    pthread_mutex_t mu;
    pthread_cond_t cv;
    radio_frame_t f[FRAMES];
    int64_t at[FRAMES];
    unsigned made, taken;
    void (*direct)(radio_frame_t *);
    pthread_t th, make;
    int on, quit;
    uint32_t flags;
    int gain;
    radio_stats_t st;
    air_conf conf;
    int64_t zero;
    int ready;
} Q_ = { .mu = PTHREAD_MUTEX_INITIALIZER, .cv = PTHREAD_COND_INITIALIZER };

static void place(double t, air_place *p) {
    (void)t;
    *p = (air_place){ { 0, 5, 1 }, { 0, 0.7071f, 0.7071f, 0 } };
}

/* A simple colour-bar and ramp field with a bar that moves across it, one field after the other. */
static const camera_field *look(void *arg, uint64_t field, double t) {
    (void)arg, (void)t;
    static camera_field f[4];
    static uint64_t have[4] = { ~0ull, ~0ull, ~0ull, ~0ull };
    const int slot = (int)(field & 3);
    if (have[slot] == field) return &f[slot];
    have[slot] = field;
    camera_field *one = &f[slot];
    static const uint8_t bars[7][3] = {
        { 235, 128, 128 }, { 210, 16, 146 }, { 170, 166, 16 }, { 145, 54, 34 }, { 106, 202, 222 }, { 81, 90, 240 }, { 41, 240, 110 },
    };
    const int move = (int)((field / 2) % 680);
    for (int y = 0; y < 288; y++) {
        for (int x = 0; x < 720; x++) {
            uint8_t Y, cb = 128, cr = 128;
            if (y < 96) {
                const int i = x * 7 / 720;
                Y = bars[i][0], cb = bars[i][1], cr = bars[i][2];
            } else if (y < 180) {
                Y = (uint8_t)(16 + x * 219 / 719);
            } else {
                Y = (uint8_t)(40 + (((x / 60) + (y / 60)) & 1) * 150);
            }
            if (x >= move && x < move + 40 && y >= 100 && y < 220) Y = 235;
            one->y[y][x] = Y;
            if (!(x & 1)) one->cb[y][x / 2] = cb, one->cr[y][x / 2] = cr;
        }
    }
    return one;
}

static void words_read(void) {
    air_conf c;
    air_defaults(&c);
    Q_.conf = c;
    char path[512];
    snprintf(path, sizeof path, "%s/air", TG_PATH_ANALOG_DIR);
    FILE *f = fopen(path, "r");
    if (!f) return;
    char line[256];
    while (fgets(line, sizeof line, f)) {
        char *v = strchr(line, '=');
        if (!v) continue;
        *v++ = 0;
        v[strcspn(v, "\r\n")] = 0;
        if (air_word(&Q_.conf, line, v)) fprintf(stderr, "air: no setting %s\n", line);
    }
    fclose(f);
}

static void air_ready(void) {
    if (Q_.ready) return;
    Q_.ready = 1;
    walls_ready();
    words_read();
    air_init(&Q_.conf, place, look, NULL);
}

/* Makes frames ahead of their time, on a thread of its own. */
static void *maker(void *arg) {
    (void)arg;
    prctl(PR_SET_NAME, "air");
    uint32_t pos = 0;
    while (!Q_.quit) {
        pthread_mutex_lock(&Q_.mu);
        while (Q_.made - Q_.taken >= FRAMES && !Q_.quit) pthread_cond_wait(&Q_.cv, &Q_.mu);
        pthread_mutex_unlock(&Q_.mu);
        if (Q_.quit) break;
        radio_frame_t *r = &Q_.f[Q_.made % FRAMES];
        air_frame(r->u.bytes, &r->gain, &r->led, &r->gain_epoch);
        if (!(Q_.flags & IQP_F_FAST_GAIN)) r->gain = Q_.gain; /* as radio.c reports the gain asked for */
        pos += r->u.h.lost;
        r->body = r->u.bytes + sizeof r->u.h, r->pos = pos, r->run = 1;
        pos += r->u.h.n;
        Q_.at[Q_.made % FRAMES] = (int64_t)(air_time() * 1e6);
        pthread_mutex_lock(&Q_.mu);
        Q_.made++;
        pthread_cond_broadcast(&Q_.cv);
        pthread_mutex_unlock(&Q_.mu);
    }
    return NULL;
}

/* The next frame when its time has come; NULL after `ms` */
static radio_frame_t *due(int ms) {
    const int64_t until = (int64_t)now_us() + ms * 1000;
    pthread_mutex_lock(&Q_.mu);
    while (Q_.made == Q_.taken && !Q_.quit && (int64_t)now_us() < until) {
        struct timespec ts;
        clock_gettime(CLOCK_REALTIME, &ts);
        ts.tv_nsec += 20000000, ts.tv_sec += ts.tv_nsec / 1000000000, ts.tv_nsec %= 1000000000;
        pthread_cond_timedwait(&Q_.cv, &Q_.mu, &ts);
    }
    const int have = Q_.made != Q_.taken;
    pthread_mutex_unlock(&Q_.mu);
    if (!have) return NULL;
    radio_frame_t *r = &Q_.f[Q_.taken % FRAMES];
    const int64_t at = Q_.at[Q_.taken % FRAMES];
    const int64_t late = (int64_t)now_us() - BEHIND - Q_.zero - at;
    if (late > LATE) {
        Q_.zero += late;
        pthread_mutex_lock(&Q_.mu);
        Q_.st.overruns++;
        pthread_mutex_unlock(&Q_.mu);
        fprintf(stderr, "air: %.0f ms late, goes on from now\n", (double)late / 1e3);
    }
    for (int64_t d; (d = Q_.zero + BEHIND + at - (int64_t)now_us()) > 300;) usleep((useconds_t)d);
    r->t_us = now_us();
    pthread_mutex_lock(&Q_.mu);
    Q_.st.frames++;
    pthread_mutex_unlock(&Q_.mu);
    return r;
}

static void *reader(void *arg) {
    (void)arg;
    prctl(PR_SET_NAME, "radio");
    while (!Q_.quit) {
        void (*direct)(radio_frame_t *) = __atomic_load_n(&Q_.direct, __ATOMIC_ACQUIRE);
        if (!direct) {
            usleep(1000);
            continue;
        }
        radio_frame_t *r = due(100);
        if (r) direct(r), radio_done();
    }
    void (*direct)(radio_frame_t *) = __atomic_load_n(&Q_.direct, __ATOMIC_ACQUIRE);
    if (direct) direct(NULL);
    return NULL;
}

int radio_open(void) {
    air_ready();
    return 0;
}

int radio_hooked(void) { return 1; }
int radio_ready(void) { return 1; }
int radio_park(int wait_ms, const volatile int *stop) {
    (void)wait_ms, (void)stop;
    return 0;
}

int radio_tune(int mhz) {
    air_ready();
    air_tune((double)mhz);
    return 0;
}

void radio_gain(int db) {
    Q_.gain = db;
    if (Q_.on) air_gain(db);
}
void radio_gain_again(int db) { radio_gain(db); }
void radio_fields(uint32_t run, uint32_t at, uint32_t len16) { (void)run, (void)at, (void)len16; }
void radio_stats(radio_stats_t *s) {
    pthread_mutex_lock(&Q_.mu);
    *s = Q_.st;
    pthread_mutex_unlock(&Q_.mu);
}

static void maker_stop(void) {
    pthread_mutex_lock(&Q_.mu);
    Q_.quit = 1;
    pthread_cond_broadcast(&Q_.cv);
    pthread_mutex_unlock(&Q_.mu);
    pthread_join(Q_.make, NULL);
}

int radio_start_chunks(int antennas, uint32_t flags, unsigned frames) {
    (void)antennas, (void)frames;
    air_ready();
    if (Q_.on) radio_stop();
    Q_.flags = flags, Q_.quit = 0, Q_.on = 1, Q_.made = Q_.taken = 0;
    __atomic_store_n(&Q_.direct, NULL, __ATOMIC_RELEASE);
    air_start(flags, Q_.gain);
    Q_.zero = (int64_t)now_us() - BEHIND + 20000 - (int64_t)(air_time() * 1e6);
    if (pthread_create(&Q_.make, NULL, maker, NULL)) {
        Q_.on = 0;
        return -1;
    }
    if (pthread_create(&Q_.th, NULL, reader, NULL)) {
        maker_stop();
        Q_.on = 0;
        return -1;
    }
    return 0;
}

int radio_start(int antennas, uint32_t flags) { return radio_start_chunks(antennas, flags, 64); }

radio_frame_t *radio_next(int ms) { return due(ms); }

void radio_done(void) {
    pthread_mutex_lock(&Q_.mu);
    Q_.taken++;
    pthread_cond_broadcast(&Q_.cv);
    pthread_mutex_unlock(&Q_.mu);
}

void radio_direct(void (*take)(radio_frame_t *)) { __atomic_store_n(&Q_.direct, take, __ATOMIC_RELEASE); }

int radio_small(void) { return (Q_.flags & IQP_F_CP_OFFLOAD) != 0; }

void radio_stop(void) {
    if (!Q_.on) return;
    maker_stop();
    pthread_join(Q_.th, NULL);
    Q_.on = 0;
}

void radio_close(void) { radio_stop(); }
void radio_close_tuned(void) { radio_stop(); }

uint64_t now_us(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (uint64_t)t.tv_sec * 1000000 + (uint64_t)t.tv_nsec / 1000;
}
