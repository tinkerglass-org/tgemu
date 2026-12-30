/* SPDX-License-Identifier: AGPL-3.0-or-later */
/* The display HAL without a display: accept the DJI display device, hand out
 * planes, and on push_frame find the rendered ion buffer and show it. Everything else answers success. */
#define _GNU_SOURCE
#include "shim.h"
#include <dlfcn.h>
#include <fcntl.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <errno.h>
#include <time.h>
#include <pthread.h>
#include <unistd.h>
#include <sys/mman.h>
#include <sys/stat.h>

#define W          1920
#define H          1080
#define FRAME_SIZE ((size_t)W * H * 4)
#define VID_MAGIC  0x44564754u /* "TGVD": the host's 1920x1080 BGRA video plane */

typedef struct __attribute__((packed)) {
    uint8_t enable, global, pad0, pad1;
    uint32_t alpha;
    uint8_t alg, order, pad2[2];
    uint32_t pos;
    int32_t x, y;
} blending;
typedef struct {
    uint32_t magic, seq, w, h, stride, format, rest[10];
} vid_frame;
typedef struct {
    void *src;
    size_t size;
    int on, global, order, blending_set;
    unsigned alpha;
} plane_state;

extern int tgemu_ion_find(uint64_t addr, uint64_t *base, uint64_t *size);

static int fake_device;
static int fake_display;
static int (*cycle_cb)(void *, int, void *, void *);
static void *cycle_ud;
static unsigned long pushes;
static void *pending_frame;
static int pending_plane;
static unsigned long cycle_fires;

static long long now_ns(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (long long)ts.tv_sec * 1000000000LL + ts.tv_nsec;
}

static __thread long long pace_next;
static volatile unsigned long wait_seq;
static __thread unsigned long push_wait_seen;

static void pace_tick(void) {
    const long long interval = 1000000000 / 60;
    long long now = now_ns();
    if (!pace_next) pace_next = now;
    long long wait = pace_next - now;
    pace_next += interval;
    if (wait < 0) {
        pace_next = now + interval;
        wait = 0;
    }
    while (wait > 0) {
        struct timespec ts = { wait / 1000000000LL, wait % 1000000000LL };
        if (nanosleep(&ts, &ts) == 0) break;
        if (errno != EINTR) break;
        wait = (long long)ts.tv_sec * 1000000000LL + ts.tv_nsec;
    }
}

extern void *tgemu_idec_device(void);
EXPORT int duss_hal_device_open(const char *name, void *cfg, void **out) {
    if (name && strcmp(name, "/dev/idec0") == 0) {
        note("display: open %s -> software idec\n", name);
        if (out) *out = tgemu_idec_device();
        return 0;
    }
    if (name && strcmp(name, "/dev/dji_display") == 0) {
        note("display: open %s -> stand-in\n", name);
        if (out) *out = &fake_device;
        return 0;
    }
    static int (*real)(const char *, void *, void **);
    if (!real) real = dlsym(RTLD_NEXT, "duss_hal_device_open");
    if (!real) return -1;
    return real(name, cfg, out);
}

EXPORT int duss_hal_device_close(void *h) {
    if (h == &fake_device) return 0;
    {
        extern unsigned char tgemu_idec_dev[];
        if (h == tgemu_idec_dev) return 0;
    }
    static int (*real)(void *);
    if (!real) real = dlsym(RTLD_NEXT, "duss_hal_device_close");
    return real ? real(h) : 0;
}

EXPORT int duss_hal_device_start(void *h, void *a) {
    if (h == &fake_device) return 0;
    {
        extern unsigned char tgemu_idec_dev[];
        if (h == tgemu_idec_dev) return 0;
    }
    static int (*real)(void *, void *);
    if (!real) real = dlsym(RTLD_NEXT, "duss_hal_device_start");
    return real ? real(h, a) : 0;
}

EXPORT int duss_hal_device_stop(void *h, void *a) {
    if (h == &fake_device) return 0;
    {
        extern unsigned char tgemu_idec_dev[];
        if (h == tgemu_idec_dev) return 0;
    }
    static int (*real)(void *, void *);
    if (!real) real = dlsym(RTLD_NEXT, "duss_hal_device_stop");
    return real ? real(h, a) : 0;
}

EXPORT int duss_hal_display_open(void *dev, void **out, int mode) {
    note("display: display_open dev=%p mode=%d\n", dev, mode);
    if (out) *out = &fake_display;
    return 0;
}
EXPORT int duss_hal_display_close(void *disp) {
    (void)disp;
    return 0;
}

EXPORT int duss_hal_display_aquire_plane(void *disp, int req, signed char *out) {
    (void)disp;
    if (out) *out = 5;
    note("display: acquire_plane req=%d -> 5\n", req);
    return 0;
}
EXPORT int duss_hal_display_release_plane(void *disp, int plane) {
    (void)disp;
    (void)plane;
    return 0;
}

static void *latest_src;
static int frame_dirty;
static int saver_started;
static plane_state planes[8];
static pthread_mutex_t plane_lock = PTHREAD_MUTEX_INITIALIZER;
static const vid_frame *vid_map;
static size_t vid_len;
static uint32_t saver_vid_seq;

static inline uint32_t over(uint32_t c, uint32_t under) {
    const uint32_t a = 255 - (c >> 24), rb = (under & 0xff00ff) * a + 0x800080, g = (under >> 8 & 0xff) * a + 0x80;
    return c + (((rb + (rb >> 8 & 0xff00ff)) >> 8 & 0xff00ff) | ((g + (g >> 8)) & 0xff00));
}

static uint32_t vid_seq(void) {
    if (!vid_map) return 0;
    const uint32_t s = __atomic_load_n(&vid_map->seq, __ATOMIC_ACQUIRE);
    if ((s & 1) || vid_map->magic != VID_MAGIC || vid_map->w != W || vid_map->h != H || vid_map->stride < (uint32_t)W * 4 ||
        (size_t)vid_map->stride * H + sizeof *vid_map > vid_len)
        return 0;
    return s;
}

/* The video file appears when the flight feed starts, possibly after the first
 * UI push; retry on every save until it is mapped. */
static void vid_open(void) {
    if (vid_map) return;
    const int fd = open("/tmp/video.bgra", O_RDONLY | O_CLOEXEC);
    if (fd < 0) return;
    struct stat st;
    if (fstat(fd, &st) == 0 && (size_t)st.st_size >= sizeof(vid_frame) + FRAME_SIZE) {
        void *m = mmap(NULL, (size_t)st.st_size, PROT_READ, MAP_SHARED, fd, 0);
        if (m != MAP_FAILED) {
            vid_map = m;
            vid_len = (size_t)st.st_size;
        }
    }
    close(fd);
}

static uint32_t *composed;
static struct {
    uint32_t magic, seq, rest[14];
} *shown; /* what the page reads, as rig_frame in goggles/ui/rig.h; made by dji/sandbox.py */

static void save_frame(const void *src) {
    const void *picture = src;
    uint32_t vseq = vid_seq();
    if (vseq && src) {
        if (!composed) composed = malloc(FRAME_SIZE);
        if (composed) {
            const uint32_t *ui = src;
            const uint32_t *vid = (const uint32_t *)(const char *)(vid_map + 1);
            plane_state p;
            pthread_mutex_lock(&plane_lock);
            p = planes[5];
            pthread_mutex_unlock(&plane_lock);
            const uint32_t vstride = vid_map->stride / 4;
            if (!p.blending_set) {
                p.on = 1;
                p.global = 0;
                p.order = 2;
                p.alpha = 255;
            }
            const int show_ui = p.on && p.order > 0;
            if (!show_ui) {
                for (int y = 0; y < H; y++)
                    for (int x = 0; x < W; x++) composed[(size_t)y * W + x] = vid[(size_t)y * vstride + x];
            } else if (!p.global) {
                for (int y = 0; y < H; y++) {
                    const uint32_t *s = ui + (size_t)y * W, *v = vid + (size_t)y * vstride;
                    uint32_t *o = composed + (size_t)y * W;
                    for (int x = 0; x < W; x++) o[x] = over(s[x], v[x]);
                }
            } else {
                const uint32_t alpha = p.alpha & 255;
                for (int y = 0; y < H; y++) {
                    const uint32_t *s = ui + (size_t)y * W, *v = vid + (size_t)y * vstride;
                    uint32_t *o = composed + (size_t)y * W;
                    for (int x = 0; x < W; x++) {
                        const uint32_t c = s[x] & 0xffffff;
                        const uint32_t m =
                            (((c & 0xff00ff) * alpha >> 8) & 0xff00ff) | (((c & 0xff00) * alpha >> 8) & 0xff00) | alpha << 24;
                        o[x] = over(m, v[x]);
                    }
                }
            }
            picture = composed;
        }
    }
    if (!shown) {
        const int fd = open("/tmp/frame", O_RDWR | O_CLOEXEC);
        void *m = fd < 0 ? MAP_FAILED : mmap(NULL, sizeof *shown + FRAME_SIZE, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
        if (fd >= 0) close(fd);
        if (m == MAP_FAILED) return;
        shown = m;
    }
    __atomic_add_fetch(&shown->seq, 1, __ATOMIC_ACQ_REL);
    memcpy(shown + 1, picture, FRAME_SIZE);
    __atomic_add_fetch(&shown->seq, 1, __ATOMIC_RELEASE);
}

static void *saver_thread(void *arg) {
    (void)arg;
    for (;;) {
        struct timespec ts = { 0, 50000000 };
        nanosleep(&ts, NULL);
        vid_open();
        int dirty = __atomic_exchange_n(&frame_dirty, 0, __ATOMIC_ACQ_REL);
        const uint32_t vs = vid_seq();
        if (vs && vs != saver_vid_seq) {
            saver_vid_seq = vs;
            dirty = 1;
        }
        if (!dirty) continue;
        void *src = __atomic_load_n(&latest_src, __ATOMIC_ACQUIRE);
        if (src) save_frame(src);
    }
    return NULL;
}

/* The sandbox's UI has no OSD view focus after first-run pages; set the root's
 * Focus to its embedded OSD view (offset 0x5bf8) once, so DJI's own home key
 * and menu handlers run as on goggles that are worn. */
EXPORT int CoreRoot__DoesNeedUpdate(void *root) {
    static int (*real)(void *);
    static int tried;
    if (!tried) {
        tried = 1;
        real = (int (*)(void *))dlsym(RTLD_NEXT, "CoreRoot__DoesNeedUpdate");
    }
    if (root && *(void **)((char *)root + 0x98) == NULL) {
        static void (*set_focus)(void *, void *);
        if (!set_focus) set_focus = (void (*)(void *, void *))dlsym(RTLD_NEXT, "CoreGroup__OnSetFocus");
        if (set_focus) set_focus(root, (char *)root + 0x5bf8);
        else *(void **)((char *)root + 0x98) = (char *)root + 0x5bf8;
    }
    return real ? real(root) : 0;
}

EXPORT int duss_hal_display_push_frame(void *disp, int plane, void *frame) {
    (void)disp;
    pushes++;
    unsigned long ws = __atomic_load_n(&wait_seq, __ATOMIC_RELAXED);
    if (ws == push_wait_seen) pace_tick();
    else push_wait_seen = ws;
    uint64_t base = 0, size = 0;
    int found = 0;
    if (frame) {
        const uint64_t *w = frame;
        for (int k = 0; k < 0x330 / 8; k++) {
            if (tgemu_ion_find(w[k], &base, &size)) {
                found = (int)(k * 8);
                break;
            }
        }
        if (!found && w[4]) { /* its memory object, as goggles/ui/mdc.c and core.display have it */
            const uint64_t *m = (const uint64_t *)(uintptr_t)w[4];
            for (int k = 0; k < 32; k++) {
                if (tgemu_ion_find(m[k], &base, &size)) {
                    found = (int)(k * 8);
                    break;
                }
            }
        }
    }
    if (found && size >= FRAME_SIZE) {
        const int p = plane >= 0 && plane < 8 ? plane : 5;
        pthread_mutex_lock(&plane_lock);
        planes[p].src = (void *)(uintptr_t)base;
        planes[p].size = (size_t)size;
        pthread_mutex_unlock(&plane_lock);
        __atomic_store_n(&latest_src, (void *)base, __ATOMIC_RELEASE);
        __atomic_store_n(&frame_dirty, 1, __ATOMIC_RELEASE);
        if (!saver_started) {
            saver_started = 1;
            pthread_t t;
            if (pthread_create(&t, NULL, saver_thread, NULL) == 0) pthread_detach(t);
        }
    }
    if (cycle_cb) {
        if (pending_frame) {
            int r = cycle_cb(NULL, pending_plane, pending_frame, cycle_ud);
            cycle_fires++;
            if (cycle_fires == 1) note("display: cycle cb(%d,%p) -> %d\n", pending_plane, pending_frame, r);
        }
        pending_frame = frame;
        pending_plane = plane;
    }
    return 0;
}

EXPORT int duss_hal_display_plane_blending_set(void *d, int plane, void *cfg) {
    (void)d;
    const int p = plane >= 0 && plane < 8 ? plane : -1;
    if (p < 0 || !cfg) return -1;
    const blending *b = cfg;
    pthread_mutex_lock(&plane_lock);
    plane_state *ps = &planes[p];
    int changed = !ps->blending_set || ps->on != b->enable || ps->global != b->global || ps->alpha != b->alpha || ps->order != b->order;
    ps->on = b->enable != 0;
    ps->global = b->global != 0;
    ps->alpha = b->alpha;
    ps->order = b->order;
    ps->blending_set = 1;
    pthread_mutex_unlock(&plane_lock);
    if (changed) note("display: blending plane=%d enable=%d global=%d alpha=%u order=%u\n", p, b->enable, b->global, b->alpha, b->order);
    return 0;
}
EXPORT int duss_hal_display_plane_scale_set(void *d, int plane, void *cfg) {
    (void)d;
    (void)plane;
    (void)cfg;
    return 0;
}
EXPORT int duss_hal_display_plane_crop_set(void *d, int plane, void *cfg) {
    (void)d;
    (void)plane;
    (void)cfg;
    return 0;
}
EXPORT int duss_hal_display_plane_alpha_set(void *d, int plane, int a) {
    (void)d;
    (void)plane;
    (void)a;
    return 0;
}
EXPORT int duss_hal_display_plane_src_set(void *d, int plane, void *cfg) {
    (void)d;
    (void)plane;
    (void)cfg;
    return 0;
}
EXPORT int duss_hal_display_plane_dither_set(void *d, int plane, void *cfg) {
    (void)d;
    (void)plane;
    (void)cfg;
    return 0;
}
EXPORT int duss_hal_display_plane_fcolor_set(void *d, int plane, void *cfg) {
    (void)d;
    (void)plane;
    (void)cfg;
    return 0;
}
EXPORT int duss_hal_display_plane_dimming_set(void *d, int plane, void *cfg) {
    (void)d;
    (void)plane;
    (void)cfg;
    return 0;
}
EXPORT int duss_hal_display_plane_gfx_mapping_set(void *d, int plane, void *cfg) {
    (void)d;
    (void)plane;
    (void)cfg;
    return 0;
}
EXPORT int duss_hal_display_output_src_set(void *d, void *cfg) {
    (void)d;
    (void)cfg;
    return 0;
}
EXPORT int duss_hal_display_rotate_set(void *d, void *cfg) {
    (void)d;
    (void)cfg;
    return 0;
}
EXPORT int duss_hal_display_output_ctrl(void *d, void *cfg) {
    (void)d;
    (void)cfg;
    return 0;
}
EXPORT int duss_hal_display_enable_plane(void *d, int plane, int en) {
    (void)d;
    (void)plane;
    (void)en;
    return 0;
}
EXPORT int duss_hal_display_port_enable(void *d, int port, int en) {
    (void)d;
    (void)port;
    (void)en;
    return 0;
}
EXPORT int duss_hal_display_timing_set(void *d, void *cfg, int a) {
    (void)d;
    (void)cfg;
    (void)a;
    return 0;
}
EXPORT int duss_hal_display_timing_set2(void *d, void *cfg) {
    (void)d;
    (void)cfg;
    return 0;
}
EXPORT int duss_hal_display_timing_detail_set(void *d, void *cfg, int a) {
    (void)d;
    (void)cfg;
    (void)a;
    return 0;
}
EXPORT int duss_hal_display_timing_gen_set(void *d, void *cfg) {
    (void)d;
    (void)cfg;
    return 0;
}
EXPORT int duss_hal_display_timing_set_sync(void *d, void *cfg) {
    (void)d;
    (void)cfg;
    return 0;
}
EXPORT int duss_hal_display_register_frame_cycle_callback(void *d, int plane, void *cb, void *u) {
    (void)d;
    (void)plane;
    cycle_cb = (int (*)(void *, int, void *, void *))cb;
    cycle_ud = u;
    return 0;
}
EXPORT int duss_hal_display_register_hpd_handler(void *d, void *cb) {
    (void)d;
    (void)cb;
    return 0;
}
EXPORT int duss_hal_display_register_vsync_callback(void *d, void *cb) {
    (void)d;
    (void)cb;
    return 0;
}
EXPORT int duss_hal_display_wait_sync_signal(void *d) {
    (void)d;
    __atomic_fetch_add(&wait_seq, 1, __ATOMIC_RELAXED);
    pace_tick();
    return 0;
}
EXPORT int duss_hal_display_get_plane_order(void *d, int *o) {
    (void)d;
    if (o) *o = 0;
    return 0;
}
EXPORT int duss_hal_display_set_plane_order(void *d, int o) {
    (void)d;
    (void)o;
    return 0;
}
EXPORT int duss_hal_display_panel_set_power(void *d, int on) {
    (void)d;
    (void)on;
    return 0;
}
EXPORT int duss_hal_display_panel_get_power(void *d, int *on) {
    (void)d;
    if (on) *on = 1;
    return 0;
}
EXPORT int duss_hal_display_panel_set_brightness(void *d, int v) {
    (void)d;
    (void)v;
    return 0;
}
EXPORT int duss_hal_display_panel_get_brightness(void *d, int *v) {
    (void)d;
    if (v) *v = 4;
    return 0;
}
EXPORT int duss_hal_display_panel_set_high_brightness(void *d, int v) {
    (void)d;
    (void)v;
    return 0;
}
EXPORT int duss_hal_display_panel_get_high_brightness(void *d, int *v) {
    (void)d;
    if (v) *v = 0;
    return 0;
}
EXPORT int duss_hal_display_panel_reset(void *d) {
    (void)d;
    return 0;
}
EXPORT int duss_hal_display_panel_set_sleep(void *d, int s) {
    (void)d;
    (void)s;
    return 0;
}
EXPORT int duss_hal_display_reset(void *d) {
    (void)d;
    return 0;
}
EXPORT int duss_hal_display_get_property(void *d, int a, void *b) {
    (void)d;
    (void)a;
    (void)b;
    return 0;
}
EXPORT int duss_hal_display_set_property(void *d, int a, void *b) {
    (void)d;
    (void)a;
    (void)b;
    return 0;
}
