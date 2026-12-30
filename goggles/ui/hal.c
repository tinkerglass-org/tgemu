/* SPDX-License-Identifier: AGPL-3.0-or-later */
/* Stands in for DJI's display library: planes that programs own, whose buffers are files that goggles/ui/panel.c puts together to the picture.
 *
 * Kept from the real one, because the platform depends on it: a plane has one owner; without blending it drops every frame; a frame comes back
 * (the frame cycle callback) when the next one shows; two planes on one place: one of them is not shown (panel.c).
 */
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/file.h>
#include <sys/mman.h>
#include <time.h>
#include <unistd.h>

#include "rig.h"

#define EXPORT   __attribute__((visibility("default")))
#define FRAME_NS 16666667
typedef int (*cycle)(void *, int8_t, void *, void *);
typedef struct {
    void *va;
    uint32_t size;
    char file[72];
} memory;
typedef struct __attribute__((packed)) {
    uint8_t enable, global, pre, pad;
    uint32_t alpha;
    uint8_t alg, order, pad1[2];
    uint32_t pos;
    int32_t x, y;
} blending;

static struct {
    int lock, enabled;
    void *next, *shown;
    cycle cb;
    void *user;
} P[RIG_PLANES] = { [0 ... RIG_PLANES - 1] = { .lock = -1 } };
static pthread_mutex_t mu = PTHREAD_MUTEX_INITIALIZER;
static pthread_mutex_t vsync_mu = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t vsync_cv = PTHREAD_COND_INITIALIZER;
static uint64_t vsync_ticks;
static rig_panel *panel;

static rig_panel *panel_map(void) {
    if (panel) return panel;
    const int fd = open(RIG_PANEL, O_RDWR | O_CREAT | O_CLOEXEC, 0644);
    if (fd < 0 || ftruncate(fd, sizeof *panel) < 0) return NULL;
    void *m = mmap(NULL, sizeof *panel, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    close(fd);
    return panel = m == MAP_FAILED ? NULL : m;
}

static void change(rig_plane *p, void (*to)(rig_plane *, const void *), const void *with) {
    __atomic_fetch_add(&p->seq, 1, __ATOMIC_ACQ_REL);
    to(p, with);
    __atomic_fetch_add(&p->seq, 1, __ATOMIC_ACQ_REL);
}

/* what /proc/display/plane says on the goggles, as far as somebody reads it (core.display's layers.h) */
static void tell(void) {
    FILE *f = fopen("/dev/display/.plane", "we");
    if (!f) return;
    fputs("VOP 0 \n", f);
    for (int i = 4; i < 7; i++)
        fprintf(f, "plane %d - stand-in\n  %s\n  order: %u\n", i, panel->plane[i].on ? "actually enabled" : "off", panel->plane[i].order);
    fputs("VOP 1 \n", f);
    fclose(f);
    rename("/dev/display/.plane", "/dev/display/plane");
}

static void set_frame(rig_plane *p, const void *descriptor) {
    const uint32_t *d = descriptor;
    const memory *m = *(memory *const *)((const char *)descriptor + 0x20);
    p->nv12 = d[0x28 / 4] == 2;
    p->w = d[0x38 / 4], p->h = d[0x3c / 4], p->stride = d[0x40 / 4], p->chroma = d[0x60 / 4];
    memcpy(p->buffer, m->file, sizeof p->buffer);
    p->shown++;
}

static void *vsync(void *arg) {
    (void)arg;
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    for (;;) {
        t.tv_nsec += FRAME_NS;
        if (t.tv_nsec >= 1000000000) {
            t.tv_sec++;
            t.tv_nsec -= 1000000000;
        }
        while (clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &t, NULL)) {}
        for (int i = 0; i < RIG_PLANES; i++) {
            pthread_mutex_lock(&mu);
            void *next = P[i].next, *back = P[i].shown;
            const cycle cb = P[i].cb;
            void *user = P[i].user;
            if (next) {
                change(&panel->plane[i], set_frame, next);
                P[i].shown = next, P[i].next = NULL;
            }
            pthread_mutex_unlock(&mu);
            if (next && back && back != next && cb) cb(NULL, (int8_t)i, back, user);
        }
        pthread_mutex_lock(&vsync_mu);
        vsync_ticks++;
        pthread_cond_broadcast(&vsync_cv);
        pthread_mutex_unlock(&vsync_mu);
    }
    return NULL;
}

EXPORT int duss_hal_initialize(void *table) {
    (void)table;
    return panel_map() ? 0 : -1;
}
EXPORT int duss_hal_device_open(const char *name, void *cfg, void **h) {
    (void)cfg;
    *h = (void *)name;
    return 0;
}
EXPORT int duss_hal_device_start(void *h, void *cfg) {
    (void)h;
    (void)cfg;
    return 0;
}
EXPORT int duss_hal_device_close(void *h) {
    (void)h;
    return 0;
}
EXPORT int duss_hal_attach_ion_mem(void) { return 0; }
EXPORT int duss_hal_detach_ion_mem(void) { return 0; }
EXPORT int duss_hal_attach_disp(void) { return 0; }
EXPORT int duss_hal_detach_disp(void) { return 0; }

/* The name matters: core.display finds the UI's framebuffers by "dmabuf" in /proc/self/maps. The lock tells panel.c that somebody has it. */
EXPORT int duss_hal_mem_alloc(void *ion, void **mem, uint32_t size, uint32_t align, uint32_t a, uint32_t b) {
    (void)ion;
    (void)align;
    (void)a;
    (void)b;
    static int count;
    memory *m = calloc(1, sizeof *m);
    if (!m) return -1;
    snprintf(m->file, sizeof m->file, "/dev/display/dmabuf-%d-%d", (int)getpid(), __atomic_add_fetch(&count, 1, __ATOMIC_RELAXED));
    const int fd = open(m->file, O_RDWR | O_CREAT | O_CLOEXEC, 0644); /* open for good: the lock */
    if (fd < 0 || flock(fd, LOCK_EX | LOCK_NB) < 0 || ftruncate(fd, size) < 0) return -1;
    m->va = mmap(NULL, size, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    m->size = size;
    *mem = m;
    return m->va == MAP_FAILED ? -1 : 0;
}
EXPORT int duss_hal_mem_map(void *mem, void **va) {
    *va = ((memory *)mem)->va;
    return 0;
}

EXPORT int duss_hal_display_open(void *dev, void **disp, uint8_t vop) {
    (void)dev;
    static pthread_t thread;
    if (vop || !panel_map()) return -1;
    if (!thread && pthread_create(&thread, NULL, vsync, NULL)) return -1;
    *disp = P;
    return 0;
}

static void set_off(rig_plane *p, const void *with) {
    (void)with;
    p->on = 0;
    p->buffer[0] = 0;
}

EXPORT int duss_hal_display_aquire_plane(void *disp, uint8_t mode, int8_t *plane) {
    (void)disp;
    (void)mode;
    const int i = *plane;
    char path[48];
    if (i < 0 || i >= RIG_PLANES) return -1;
    snprintf(path, sizeof path, "/dev/display/lock%d", i);
    const int fd = open(path, O_RDWR | O_CREAT | O_CLOEXEC, 0644);
    if (fd < 0) return -1;
    if (flock(fd, LOCK_EX | LOCK_NB) < 0) {
        close(fd);
        return -1;
    }
    P[i].lock = fd;
    P[i].enabled = 0;
    change(&panel->plane[i], set_off, NULL);
    return 0;
}

EXPORT int duss_hal_display_release_plane(void *disp, int8_t i) {
    (void)disp;
    if (i < 0 || i >= RIG_PLANES || P[i].lock < 0) return -1;
    pthread_mutex_lock(&mu);
    P[i].next = P[i].shown = NULL;
    P[i].enabled = 0;
    change(&panel->plane[i], set_off, NULL);
    tell();
    close(P[i].lock);
    P[i].lock = -1;
    pthread_mutex_unlock(&mu);
    return 0;
}

EXPORT int duss_hal_display_register_frame_cycle_callback(void *disp, int8_t i, cycle cb, void *user) {
    (void)disp;
    P[i].user = user;
    P[i].cb = cb;
    return 0;
}

static void set_blending(rig_plane *p, const void *with) {
    const blending *b = with;
    p->on = b->enable, p->global = b->global, p->alpha = b->alpha, p->order = b->order;
    p->x = b->x, p->y = b->y;
}

EXPORT int duss_hal_display_plane_blending_set(void *disp, int8_t i, void *cfg) {
    (void)disp;
    if (i < 0 || i >= RIG_PLANES || P[i].lock < 0) return -1;
    pthread_mutex_lock(&mu);
    P[i].enabled = ((blending *)cfg)->enable;
    change(&panel->plane[i], set_blending, cfg);
    tell();
    pthread_mutex_unlock(&mu);
    return 0;
}

EXPORT int duss_hal_display_close(void *dev, void **disp) {
    (void)dev;
    if (disp) *disp = NULL;
    return 0;
}
EXPORT int duss_hal_mem_sync(void *mem, uint32_t flags) {
    (void)mem;
    (void)flags;
    return 0;
}
/* The panel's timing, as the Analog mod's screen.c expects TG_PANEL_WORDS (contract.json "panel"). */
static const uint32_t PANEL_WORDS[13] = { 237600, 1920, 2040, 2084, 3465, 0, 1080, 1128, 1130, 1144, 0, 0, 0 };
EXPORT int duss_hal_display_timing_detail_get(void *disp, void *words) {
    (void)disp;
    memcpy(words, PANEL_WORDS, sizeof PANEL_WORDS);
    return 0;
}
EXPORT int duss_hal_display_timing_detail_set(void *disp, void *words) {
    (void)disp;
    (void)words;
    return 0;
}
EXPORT int duss_hal_display_timing_get(void *disp, void *out) {
    (void)disp;
    *(uint32_t *)out = 0;
    return 0;
}
EXPORT int duss_hal_display_timing_set(void *disp, void *words) {
    (void)disp;
    (void)words;
    return 0;
}
EXPORT int duss_hal_display_output_ctrl(void *disp, uint8_t on) {
    (void)disp;
    (void)on;
    return 0;
}
EXPORT int duss_hal_display_wait_sync_signal(void *disp) {
    (void)disp;
    struct timespec end;
    clock_gettime(CLOCK_MONOTONIC, &end);
    end.tv_nsec += 20000000;
    if (end.tv_nsec >= 1000000000) {
        end.tv_sec++;
        end.tv_nsec -= 1000000000;
    }
    pthread_mutex_lock(&vsync_mu);
    const uint64_t from = vsync_ticks;
    while (vsync_ticks == from) {
        /* clockwait: a plain timedwait takes `end` for wall time, long past, and never waits */
        if (pthread_cond_clockwait(&vsync_cv, &vsync_mu, CLOCK_MONOTONIC, &end) == ETIMEDOUT) break;
    }
    const int ticked = vsync_ticks != from;
    pthread_mutex_unlock(&vsync_mu);
    return ticked ? 0 : -1;
}

EXPORT int duss_hal_display_push_frame(void *disp, int plane, void *descriptor) {
    (void)disp;
    const int i = (int8_t)plane;
    if (i < 0 || i >= RIG_PLANES || P[i].lock < 0) return -1;
    pthread_mutex_lock(&mu);
    void *dropped = P[i].enabled ? P[i].next : descriptor;
    if (P[i].enabled) P[i].next = descriptor;
    const cycle cb = P[i].cb;
    pthread_mutex_unlock(&mu);
    if (dropped && cb) cb(NULL, (int8_t)i, dropped, P[i].user);
    return 0;
}
