/* SPDX-License-Identifier: AGPL-3.0-or-later */
/* The real Screen Cast bridge for this PC (mods/screencast) over fake DJI sources: the fake
 * liveview publishes the access units of a real H.264 clip instead of DJI's buffer. Same shape as
 * the mod's test/http_driver.c, with a looped clip, a second clip for a resolution change, a stall
 * trigger and a publication log (frame index and time) so a viewer's picture can be timed. */
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#include "bridge.h"
#include "fanout.h"

static void clip_publish(cast_frame *f);
#define cast_publish(f) clip_publish(f)
#include "bridge_test.c"
#undef cast_publish

typedef struct {
    uint8_t *p;
    size_t n;
    int key;
} clip_au_t;
typedef struct {
    clip_au_t *au;
    size_t n, at;
    int loaded, failed;
} clip_t;
static clip_t g_clip[2];
static int g_clip_at = 0;
static pthread_mutex_t g_clip_mu = PTHREAD_MUTEX_INITIALIZER;
static int g_log_fd = -1;

/* No Analog mod on this PC (our fake build overrides fake_sources' analog): the page's src=auto then
 * falls back to the liveview, as it does on goggles without Analog. */
int analog_fps(void) { return 30; }
int analog_h264_usable(void) { return 0; }
void analog_want_key(void) {}
int analog_open(int scale, int fps, int codec, char *why, size_t n) {
    (void)scale;
    (void)fps;
    (void)codec;
    snprintf(why, n, "analog: no Analog mod on this PC");
    return -1;
}
void analog_close(void) {}
void analog_counters(lv_counters_t *c) {
    memset(c, 0, sizeof *c);
    c->t = now_us();
}
uint32_t analog_pixfmt(void) { return SCREENCAST_PIXFMT_MJPEG; }

/* Annex B access units, ended by a slice NAL (type 1 or 5), joined with 4-byte start codes */
static void clip_load(clip_t *c, const char *path) {
    if (c->loaded || c->failed) return;
    c->failed = 1;
    FILE *fp = path ? fopen(path, "rb") : NULL;
    if (!fp) return;
    fseek(fp, 0, SEEK_END);
    long size = ftell(fp);
    rewind(fp);
    if (size <= 0) {
        fclose(fp);
        return;
    }
    uint8_t *d = malloc((size_t)size);
    if (!d || fread(d, 1, (size_t)size, fp) != (size_t)size) {
        free(d);
        fclose(fp);
        return;
    }
    fclose(fp);
    size_t cap = 0;
    int key = 0;
    uint8_t *au = malloc((size_t)size * 2);
    size_t an = 0;
    for (long i = 0; i + 3 < size;) {
        long sc = d[i] == 0 && d[i + 1] == 0 && d[i + 2] == 1 ? 3 : d[i] == 0 && d[i + 1] == 0 && d[i + 2] == 0 && d[i + 3] == 1 ? 4 : 0;
        if (!sc) {
            i++;
            continue;
        }
        long s = i + sc, e = s;
        while (e + 3 < size && !(d[e] == 0 && d[e + 1] == 0 && (d[e + 2] == 1 || (d[e + 2] == 0 && d[e + 3] == 1)))) e++;
        if (e + 3 >= size) e = size;
        int type = d[s] & 0x1f;
        memcpy(au + an, "\0\0\0\1", 4);
        memcpy(au + an + 4, d + s, (size_t)(e - s));
        an += 4 + (size_t)(e - s);
        if (type == 5) key = 1;
        if (type == 1 || type == 5) {
            if (c->n == cap) c->au = realloc(c->au, (cap = cap ? cap * 2 : 64) * sizeof *c->au);
            c->au[c->n++] = (clip_au_t){ memcpy(malloc(an), au, an), an, key };
            an = 0;
            key = 0;
        }
        i = e;
    }
    free(au);
    free(d);
    c->loaded = 1;
    c->failed = 0;
}

/* Every 10 ms: a stall file pauses the source; a switch file moves to the second clip at its first
 * access unit (an IDR with SPS/PPS). */
static void *control(void *unused) {
    (void)unused;
    const char *stall = getenv("TG_TEST_STALL_FILE");
    const char *swap = getenv("TG_TEST_CLIP2_FILE");
    for (;;) {
        usleep(10000);
        if (stall) atomic_store(&g_fake_stall, access(stall, F_OK) == 0 ? 1 : 0);
        if (swap) {
            int want = access(swap, F_OK) == 0 ? 1 : 0;
            pthread_mutex_lock(&g_clip_mu);
            if (want != g_clip_at) {
                g_clip_at = want;
                g_clip[want].at = 0;
            }
            pthread_mutex_unlock(&g_clip_mu);
        }
    }
    return NULL;
}

__attribute__((constructor)) static void start_control(void) {
    if (getenv("TG_TEST_CONTROL")) {
        pthread_t t;
        if (pthread_create(&t, NULL, control, NULL) == 0) pthread_detach(t);
    }
    const char *log = getenv("TG_TEST_PUBLISH_LOG");
    if (log && *log) g_log_fd = open(log, O_WRONLY | O_CREAT | O_APPEND | O_CLOEXEC, 0644);
}

static void clip_publish(cast_frame *f) {
    if (f->w) {
        (cast_publish)(f);
        return;
    }
    const char *paths[2] = { getenv("TG_TEST_CLIP"), getenv("TG_TEST_CLIP2") };
    pthread_mutex_lock(&g_clip_mu);
    int which = g_clip_at;
    clip_t *c = &g_clip[which];
    if (!c->loaded && !c->failed) clip_load(c, paths[which]);
    if (!c->n) {
        pthread_mutex_unlock(&g_clip_mu);
        (cast_publish)(f);
        return;
    }
    size_t idx = c->at++;
    size_t round = idx / c->n;
    idx %= c->n;
    clip_au_t *au = &c->au[idx];
    cast_frame *out = cast_frame_new(au->n);
    if (!out) {
        pthread_mutex_unlock(&g_clip_mu);
        cast_unref(f);
        return;
    }
    memcpy(out->data, au->p, au->n);
    out->pts_us = f->pts_us;
    out->key = au->key;
    char line[128];
    int n = snprintf(line, sizeof line, "%llu %d %zu %zu %d %zu\n", (unsigned long long)now_us(), which, round, idx, au->key, au->n);
    if (g_log_fd >= 0 && n > 0) (void)!write(g_log_fd, line, (size_t)n);
    cast_unref(f);
    pthread_mutex_unlock(&g_clip_mu);
    (cast_publish)(out);
}
