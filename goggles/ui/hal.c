/* SPDX-License-Identifier: AGPL-3.0-or-later */
/* Stands in for DJI's display library: planes that programs own, whose buffers are files that goggles/ui/panel.c puts together to the picture.
 *
 * Kept from the real one, because the platform and the mods depend on it (docs/display.md): a plane has one owner; without blending it drops
 * every frame; two planes on one place: one of them is not shown (panel.c). The panel has a clock of its own, a little faster than a PC's. What
 * is pushed waits for the latch, 0.88 ms before the refresh; of two before one latch the newer is shown. A frame comes back, from the display's
 * thread, when the next one is on the panel, or was put in its place.
 */
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <math.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/file.h>
#include <sys/mman.h>
#include <time.h>
#include <unistd.h>

#include "rig.h"
#include "vdec.h"

#define EXPORT __attribute__((visibility("default")))
#define BACK   32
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
typedef struct __attribute__((packed)) {
    uint8_t enable, pad[3];
    int32_t x, y, w, h;
} cropping;

typedef struct {
    int lock, enabled, moved;
    void *next, *taken, *shown; /* pushed; latched for the coming refresh; on the panel */
    void *back[BACK];           /* replaced before anybody saw them */
    int backs;
    cropping crop, crop_taken;
    cycle cb;
    void *user;
} plane;
typedef struct {
    plane p[RIG_PLANES];
} vop;
static vop V[RIG_EYES] = { [0 ... RIG_EYES - 1] = { .p = { [0 ... RIG_PLANES - 1] = { .lock = -1 } } } };
static pthread_mutex_t mu = PTHREAD_MUTEX_INITIALIZER;
static pthread_mutex_t vsync_mu = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t vsync_cv = PTHREAD_COND_INITIALIZER;
static uint64_t vsync_ticks;
static rig_panel *panel;

/* The first line of the file "settings" in the display's folder, read when a program opens the display: hz=100 latch_us=880 late=2,700 */
static struct {
    double hz, latch_us, late_percent, late_us;
} set = { .hz = 100.079187, .latch_us = 880 };
#define HZ_3D 59.912382

static const char *in_folder(const char *name, char path[200]) {
    const char *folder = getenv("TGEMU_DISPLAY");
    snprintf(path, 200, "%s/%s", folder && *folder ? folder : RIG_DISPLAY, name);
    return path;
}

static void settings(void) {
    char path[200], line[200] = "";
    FILE *f = fopen(in_folder("settings", path), "re");
    if (!f) return;
    if (fgets(line, sizeof line, f)) {
        const char *at;
        if ((at = strstr(line, "hz="))) set.hz = atof(at + 3);
        if ((at = strstr(line, "latch_us="))) set.latch_us = atof(at + 9);
        if ((at = strstr(line, "late="))) sscanf(at + 5, "%lf,%lf", &set.late_percent, &set.late_us);
    }
    fclose(f);
    if (set.hz < 1 || set.hz > 1000) set.hz = 100.079187;
}

static rig_panel *panel_map(void) {
    if (panel) return panel;
    char path[200];
    const int fd = open(in_folder("panel", path), O_RDWR | O_CREAT | O_CLOEXEC, 0644);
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

static FILE *tell_begin(const char *name, char path[200], char hidden[200]) {
    char temporary[80];
    in_folder(name, path);
    snprintf(temporary, sizeof temporary, ".%s-%d", name, (int)getpid());
    return fopen(in_folder(temporary, hidden), "we");
}
static void tell_end(FILE *f, const char *path, const char *hidden) {
    fclose(f);
    rename(hidden, path);
}

/* What /proc/display has on the goggles, in its own words, as far as programs and testers read it: "plane", "status" and "timing". */
static void write_out(void);
static void tell(void) {
    static pthread_mutex_t one = PTHREAD_MUTEX_INITIALIZER;
    pthread_mutex_lock(&one);
    write_out();
    pthread_mutex_unlock(&one);
}
static void write_out(void) {
    static const char *const names[RIG_PLANES] = { [4] = "video", [5] = "gfx0", [6] = "gfx1" };
    char path[200], hidden[200];
    FILE *f = tell_begin("plane", path, hidden);
    if (!f) return;
    for (int eye = 0; eye < RIG_EYES; eye++) {
        fprintf(f, "VOP %d - vop_lcdc%d:\n", eye, eye);
        for (int i = 4; i < 7; i++) {
            const rig_plane *p = &panel->plane[eye][i];
            const rig_count *c = &panel->count[eye][i];
            const char *on = p->on ? "enabled" : "disabled";
            fprintf(f, "\tplane %d - %s:\n\t\tstatus   : user %s, actually %s, src: offline\n", i, names[i], on, on);
            if (p->on && p->buffer[0])
                fprintf(f,
                        "\t\tframe    : res: %ux%u, fmt: %s, idx: 0, phy: 0x0\n\t\t           frame cnt: %u, in queue: 0, out queue: 1\n"
                        "\t\t           frame total drop: %u, repeat: %u, total repeat: %u\n",
                        p->w, p->h, p->nv12 ? "yuv420sp-8" : "argb8888", c->count, c->drop, c->repeat, c->total_repeat);
            else fputs("\t\tframe    : no input frame\n", f);
            if (p->cw) fprintf(f, "\t\tcrop     : %u-%u-%u-%u\n", p->cx, p->cy, p->cw, p->ch);
            else fputs("\t\tcrop     : disabled\n", f);
            char alpha[16] = "pixel";
            if (p->global) snprintf(alpha, sizeof alpha, "%u", p->alpha);
            fprintf(f, "\t\tblending : pos: %d-%d, order: %u, alpha: %s, alg: 0\n", p->x, p->y, p->order, alpha);
        }
    }
    tell_end(f, path, hidden);
    if (!(f = tell_begin("status", path, hidden))) return;
    for (int eye = 0; eye < RIG_EYES; eye++) {
        fprintf(f, "VOP %d - vop_lcdc%d:\n", eye, eye);
        for (int i = 4; i < 7; i++)
            if (panel->plane[eye][i].on)
                fprintf(f, "\tplane %d - %5s: order %2u, used by pid %d\n", i, names[i], panel->plane[eye][i].order,
                        panel->count[eye][i].pid);
    }
    tell_end(f, path, hidden);
    if (!(f = tell_begin("timing", path, hidden))) return;
    const int in_3d = panel->timing == RIG_3D;
    /* clock, rate, size and number are the real ones; the porches between them are left out */
    if (in_3d) fprintf(f, "VOP 0:\t  62526000   %.6f 1280 720 1901 active\n", HZ_3D);
    else fprintf(f, "VOP 0:\t 237600000  %.6f 1920 1080 2011 active\n", set.hz);
    fprintf(f, "VOP 1:\t  62526000   %.6f 1280 720 0 active\n", HZ_3D);
    tell_end(f, path, hidden);
}

static void set_frame(rig_plane *p, const void *descriptor) {
    const uint32_t *d = descriptor;
    const memory *m = *(memory *const *)((const char *)descriptor + 0x20);
    p->nv12 = d[0x28 / 4] == 2;
    p->w = d[0x38 / 4], p->h = d[0x3c / 4], p->stride = d[0x40 / 4], p->chroma = d[0x60 / 4];
    memcpy(p->buffer, m->file, sizeof p->buffer);
    p->shown++;
}
static void set_crop(rig_plane *p, const void *with) {
    const cropping *c = with;
    p->cx = c->enable ? (uint32_t)c->x : 0, p->cy = c->enable ? (uint32_t)c->y : 0;
    p->cw = c->enable ? (uint32_t)c->w : 0, p->ch = c->enable ? (uint32_t)c->h : 0;
}

/* Settings and pictures as they are now go to the panel with the coming refresh. */
static void latch(void) {
    pthread_mutex_lock(&mu);
    for (int eye = 0; eye < RIG_EYES; eye++)
        for (int i = 0; i < RIG_PLANES; i++) {
            plane *p = &V[eye].p[i];
            p->taken = p->next, p->next = NULL;
            p->moved = memcmp(&p->crop_taken, &p->crop, sizeof p->crop) != 0;
            p->crop_taken = p->crop;
        }
    pthread_mutex_unlock(&mu);
}

static void note_turn(const plane *p, const rig_plane *r, const rig_count *c, int fresh, uint64_t sync_us) {
    const uint8_t *d = p->shown;
    const memory *m = *(memory *const *)(d + 0x20);
    const uint32_t n = __atomic_load_n(&panel->turns, __ATOMIC_RELAXED);
    rig_turn *t = &panel->turn[n % RIG_TURNS];
    *t = (rig_turn){ .sync_us = sync_us, .count = c->count, .fresh = (uint32_t)fresh, .cx = r->cx, .cy = r->cy };
    memcpy(&t->pts, d + 0x30, sizeof t->pts);
    for (uint32_t k = 0; r->nv12 && k < RIG_LEVELS; k++) {
        const uint32_t at = 16 * r->stride + 16 + 32 * k;
        if (16 + 32 * k < r->w && at < m->size) t->level[k] = ((const uint8_t *)m->va)[at];
    }
    __atomic_store_n(&panel->turns, n + 1, __ATOMIC_RELEASE);
}

/* One plane at the refresh. The frames that are free then go into `back`: how many. */
static int turn(int eye, int i, void **back, uint64_t sync_us) {
    plane *p = &V[eye].p[i];
    rig_plane *r = &panel->plane[eye][i];
    rig_count *c = &panel->count[eye][i];
    if (p->moved) change(r, set_crop, &p->crop_taken);
    int backs = p->backs;
    memcpy(back, p->back, (size_t)backs * sizeof *back);
    p->backs = p->moved = 0;
    void *const taken = p->taken;
    p->taken = NULL;
    if (taken) {
        change(r, set_frame, taken);
        if (p->shown && p->shown != taken) back[backs++] = p->shown;
        p->shown = taken;
        c->count++, c->repeat = 0;
    } else if (p->shown) c->repeat++, c->total_repeat++;
    if (p->shown && !eye && i == RIG_VIDEO) note_turn(p, r, c, taken != NULL, sync_us);
    return backs;
}

static void sleep_until(double ns) {
    const struct timespec t = { (time_t)(ns / 1e9), (long)fmod(ns, 1e9) };
    while (clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &t, NULL)) {}
}
static double now_ns(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (double)t.tv_sec * 1e9 + (double)t.tv_nsec;
}

/* The refreshes are at the multiples of the period, so that all programs see the same ones. */
static void *vsync(void *arg) {
    (void)arg;
    double last = 0;
    for (unsigned n = 0;; n++) {
        const double period = 1e9 / (panel->timing == RIG_3D ? HZ_3D : set.hz);
        const double sync = (floor((fmax(now_ns(), last) + period / 4) / period) + 1) * period;
        last = sync;
        sleep_until(sync - set.latch_us * 1e3);
        latch();
        sleep_until(sync);
        int ours = 0;
        for (int eye = 0; eye < RIG_EYES; eye++)
            for (int i = 0; i < RIG_PLANES; i++) {
                void *back[BACK + 1];
                pthread_mutex_lock(&mu);
                ours |= V[eye].p[i].lock >= 0;
                const int backs = V[eye].p[i].lock < 0 ? 0 : turn(eye, i, back, (uint64_t)(sync / 1e3));
                const cycle cb = V[eye].p[i].cb;
                void *user = V[eye].p[i].user;
                pthread_mutex_unlock(&mu);
                for (int k = 0; cb && k < backs; k++) cb(NULL, (int8_t)i, back[k], user);
            }
        if (ours && n % 10 == 0) tell();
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
/* The decoder is another library's (vcodec.c); a program that uses it has it loaded. */
static const vdec_calls *decoder(const void *h) {
    static const vdec_calls *calls;
    if (!calls) calls = dlsym(RTLD_DEFAULT, "tgemu_vdec");
    return calls && h == calls ? calls : NULL;
}
EXPORT int duss_hal_device_open(const char *name, void *cfg, void **h) {
    if (!strcmp(name, "/dev/vdec0")) {
        *h = dlsym(RTLD_DEFAULT, "tgemu_vdec");
        return *h ? decoder(*h)->open(cfg) : -1;
    }
    *h = (void *)name;
    return 0;
}
EXPORT int duss_hal_device_start(void *h, void *cfg) { return decoder(h) ? decoder(h)->start(cfg) : 0; }
EXPORT int duss_hal_device_stop(void *h, void *cfg) {
    (void)cfg;
    return decoder(h) ? decoder(h)->stop() : 0;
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
    char path[200], name[48];
    snprintf(name, sizeof name, "dmabuf-%d-%d", (int)getpid(), __atomic_add_fetch(&count, 1, __ATOMIC_RELAXED));
    snprintf(m->file, sizeof m->file, RIG_DISPLAY "/%s", name);                     /* panel.c looks for the name in its own folder */
    const int fd = open(in_folder(name, path), O_RDWR | O_CREAT | O_CLOEXEC, 0644); /* open for good: the lock */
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

EXPORT int duss_hal_mem_free(void *mem) {
    memory *m = mem;
    char path[200];
    unlink(in_folder(strrchr(m->file, '/') + 1, path));
    return munmap(m->va, m->size);
}

EXPORT int duss_hal_display_open(void *dev, void **disp, uint8_t eye) {
    (void)dev;
    static pthread_t thread;
    if (eye >= RIG_EYES || !panel_map()) return -1;
    if (!thread) {
        settings();
        if (pthread_create(&thread, NULL, vsync, NULL)) return -1;
    }
    *disp = &V[eye];
    return 0;
}

/* The plane of a handle, if this program has it. */
static plane *mine(void *disp, int i, rig_plane **r) {
    vop *v = disp ? disp : V;
    if (i < 0 || i >= RIG_PLANES || v->p[i].lock < 0) return NULL;
    if (r) *r = &panel->plane[v - V][i];
    return &v->p[i];
}

static void set_off(rig_plane *p, const void *with) {
    (void)with;
    p->on = p->cx = p->cy = p->cw = p->ch = 0;
    p->buffer[0] = 0;
}

EXPORT int duss_hal_display_aquire_plane(void *disp, uint8_t mode, int8_t *which) {
    (void)mode;
    const int i = *which, eye = (int)((disp ? (vop *)disp : V) - V);
    char path[200], name[24];
    if (i < 0 || i >= RIG_PLANES) return -1;
    snprintf(name, sizeof name, eye ? "lock%d-right" : "lock%d", i);
    const int fd = open(in_folder(name, path), O_RDWR | O_CREAT | O_CLOEXEC, 0644);
    if (fd < 0) return -1;
    if (flock(fd, LOCK_EX | LOCK_NB) < 0) {
        close(fd);
        return -1;
    }
    pthread_mutex_lock(&mu);
    V[eye].p[i] = (plane){ .lock = fd };
    panel->count[eye][i].count = panel->count[eye][i].repeat = 0; /* the totals go on */
    panel->count[eye][i].pid = (int32_t)getpid();
    change(&panel->plane[eye][i], set_off, NULL);
    pthread_mutex_unlock(&mu);
    return 0;
}

EXPORT int duss_hal_display_release_plane(void *disp, int8_t i) {
    rig_plane *r;
    plane *p = mine(disp, i, &r);
    if (!p) return -1;
    pthread_mutex_lock(&mu);
    change(r, set_off, NULL);
    close(p->lock);
    *p = (plane){ .lock = -1 };
    tell();
    pthread_mutex_unlock(&mu);
    return 0;
}

EXPORT int duss_hal_display_register_frame_cycle_callback(void *disp, int8_t i, cycle cb, void *user) {
    plane *p = mine(disp, i, NULL);
    if (!p) return -1;
    p->user = user;
    p->cb = cb;
    return 0;
}

static void set_blending(rig_plane *p, const void *with) {
    const blending *b = with;
    p->on = b->enable, p->global = b->global, p->alpha = b->alpha, p->order = b->order;
    p->x = b->x, p->y = b->y;
}

EXPORT int duss_hal_display_plane_blending_set(void *disp, int8_t i, void *cfg) {
    rig_plane *r;
    plane *p = mine(disp, i, &r);
    if (!p) return -1;
    pthread_mutex_lock(&mu);
    p->enabled = ((blending *)cfg)->enable;
    change(r, set_blending, cfg);
    tell();
    pthread_mutex_unlock(&mu);
    return 0;
}

/* From the next latch on, with or without a new picture. */
EXPORT int duss_hal_display_plane_crop_set(void *disp, int8_t i, void *cfg) {
    plane *p = mine(disp, i, NULL);
    const cropping *c = cfg;
    if (!p) return -1;
    if (c->enable && (c->x < 0 || c->y < 0 || c->w <= 0 || c->h <= 0)) return -1;
    pthread_mutex_lock(&mu);
    const uint32_t *d = p->next ? p->next : p->taken ? p->taken : p->shown;
    const int beyond = d && c->enable && ((uint32_t)(c->x + c->w) > d[0x38 / 4] || (uint32_t)(c->y + c->h) > d[0x3c / 4]);
    if (!beyond) p->crop = *c;
    pthread_mutex_unlock(&mu);
    return beyond ? -1 : 0;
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
    *(uint32_t *)out = panel->timing == RIG_3D ? RIG_3D : 0;
    return 0;
}
/* Stays when its program ends: whoever comes next has to look. */
EXPORT int duss_hal_display_timing_set(void *disp, void *words) {
    const uint32_t timing = *(const uint32_t *)words;
    if (disp != V || (timing && timing != 2011 && timing != RIG_3D)) return -1;
    panel->timing = timing;
    tell();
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
    if (ticked && set.late_percent > 0 && rand() % 10000 < set.late_percent * 100) usleep((useconds_t)set.late_us);
    return ticked ? 0 : -1;
}

EXPORT int duss_hal_display_push_frame(void *disp, int i, void *descriptor) {
    rig_plane *r;
    plane *p = mine(disp, (int8_t)i, &r);
    if (!p) return -1;
    rig_count *c = &panel->count[(disp ? (vop *)disp : V) - V][(int8_t)i];
    pthread_mutex_lock(&mu);
    void *dropped = p->enabled ? p->next : descriptor;
    const int full = dropped && p->backs == BACK;
    if (!full) {
        if (p->enabled) p->next = descriptor;
        if (dropped) p->back[p->backs++] = dropped, c->drop++;
    }
    pthread_mutex_unlock(&mu);
    return full ? -1001 : 0;
}
