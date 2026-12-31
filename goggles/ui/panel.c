/* SPDX-License-Identifier: AGPL-3.0-or-later */
/* The panel, and the eye that looks at it.
 *
 *   panel DIR FRAME [VIDEO]    puts the stand-in's planes together as the panel would, into the frame file FRAME (rig.h). DIR is the rig's
 *                              /dev/display. Lowest first: what is behind (grey, or the emulator's drone picture of the run whose `video` file is
 *                              VIDEO), then the planes by their place. Two on one place: the display drops one, here that with the higher number.
 *                              In the 3D timing it is the left eye's 1280x720, in the upper left corner: the rest stays from before, as in a
 *                              real write-back. The right eye's goes to FRAME.right.
 *   panel --eye FRAME OUT      makes JPEGs of any frame file while somebody looks: struct out below. This part knows nothing of who draws.
 *   panel --home FILE          the plain picture of the stand-in's home screen
 */
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <setjmp.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/file.h>
#include <sys/mman.h>
#include <sys/prctl.h>
#include <sys/stat.h>
#include <signal.h>
#include <time.h>
#include <unistd.h>

#include <jpeglib.h>

#include "rig.h"
#include "camera/video.h"

#define W    1920
#define H    1080
#define W_3D 1280
#define H_3D 720
#define ROOM (4 << 20)
typedef struct {
    uint32_t seq, w, jpeg_len, h; /* even seq: whole */
    int64_t watched_us;           /* somebody looks: JPEGs are wanted */
    uint8_t jpeg[ROOM];
} out;
_Static_assert(offsetof(out, jpeg) == 24, "goggles/seen.py");

static struct {
    char name[72];
    void *va;
    size_t len;
} maps[24];
static char dir[400];

static const void *buffer(const char *name, size_t need) { /* "/dev/display/dmabuf-..." as the rig says it */
    const char *file = strrchr(name, '/');
    int slot = 0;
    for (int i = 0; i < 24; i++) {
        if (maps[i].va && !strcmp(maps[i].name, name)) return maps[i].len >= need ? maps[i].va : NULL;
        if (!maps[i].va) slot = i;
    }
    if (maps[slot].va) {
        munmap(maps[slot].va, maps[slot].len);
        maps[slot].va = NULL;
    }
    char path[700];
    struct stat st;
    snprintf(path, sizeof path, "%s%s", dir, file ? file : "/none");
    const int fd = open(path, O_RDONLY | O_CLOEXEC);
    if (fd < 0) return NULL;
    void *m = fstat(fd, &st) || (size_t)st.st_size < need ? MAP_FAILED : mmap(NULL, (size_t)st.st_size, PROT_READ, MAP_SHARED, fd, 0);
    close(fd);
    if (m == MAP_FAILED) return NULL;
    snprintf(maps[slot].name, sizeof maps[slot].name, "%s", name);
    maps[slot].va = m, maps[slot].len = (size_t)st.st_size;
    return m;
}

/* A program that ended lets go of its lock: its planes go off, its buffers away. */
static void sweep(rig_panel *panel) {
    char path[700];
    for (int n = 0; n < RIG_EYES * RIG_PLANES; n++) {
        rig_plane *p = &panel->plane[n / RIG_PLANES][n % RIG_PLANES];
        snprintf(path, sizeof path, "%s/lock%d%s", dir, n % RIG_PLANES, n < RIG_PLANES ? "" : "-right");
        const int fd = open(path, O_RDONLY | O_CLOEXEC);
        if (fd < 0) continue;
        if (p->on && flock(fd, LOCK_EX | LOCK_NB) == 0) p->on = 0;
        close(fd);
    }
    DIR *d = opendir(dir);
    for (struct dirent *e; d && (e = readdir(d));) {
        if (strncmp(e->d_name, "dmabuf-", 7)) continue;
        snprintf(path, sizeof path, "%s/%s", dir, e->d_name);
        const int fd = open(path, O_RDONLY | O_CLOEXEC);
        struct stat st;
        if (fd < 0) continue;
        if (fstat(fd, &st) == 0 && st.st_size && flock(fd, LOCK_EX | LOCK_NB) == 0) {
            unlink(path);
            for (int i = 0; i < 24; i++)
                if (maps[i].va && !strcmp(strrchr(maps[i].name, '/') + 1, e->d_name)) {
                    munmap(maps[i].va, maps[i].len);
                    maps[i].va = NULL;
                }
        }
        close(fd);
    }
    if (d) closedir(d);
}

struct give_up {
    struct jpeg_error_mgr base;
    jmp_buf back;
};
static void bad(j_common_ptr c) { longjmp(((struct give_up *)c->err)->back, 1); }
static void quiet(j_common_ptr c) { (void)c; }

/* The drone's picture, 4:3, in the middle of the panel as DJI shows it. */
static int behind(uint32_t *to, const video *v, uint32_t *had) {
    const uint32_t newest = v ? __atomic_load_n(&v->newest, __ATOMIC_ACQUIRE) : 0,
                   n = newest - newest % 2; /* only every second has a JPEG */
    if (!n || n == *had) return 0;
    const video_slot *s = &v->slot[n % VIDEO_SLOTS];
    static uint8_t jpeg[JPEG_MAX];
    const uint32_t len = s->jpeg_len;
    if (s->number != n || !len || len > JPEG_MAX) return 0;
    memcpy(jpeg, s->jpeg, len);
    if (__atomic_load_n(&s->number, __ATOMIC_ACQUIRE) != n) return 0;
    struct jpeg_decompress_struct c;
    struct give_up e;
    c.err = jpeg_std_error(&e.base);
    e.base.error_exit = bad, e.base.output_message = quiet;
    jpeg_create_decompress(&c);
    if (setjmp(e.back)) {
        jpeg_destroy_decompress(&c);
        return 0;
    }
    jpeg_mem_src(&c, jpeg, len);
    jpeg_read_header(&c, 1);
    c.out_color_space = JCS_EXT_BGRA;
    jpeg_start_decompress(&c);
    static uint32_t line[2048];
    int done = 0;
    const int w = (int)c.output_width, h = (int)c.output_height;
    while (c.output_scanline < c.output_height && w <= 2048) {
        JSAMPROW r = (JSAMPROW)line;
        jpeg_read_scanlines(&c, &r, 1);
        for (const int end = (int)c.output_scanline * H / h; done < end; done++) {
            uint32_t *o = to + done * W;
            for (int x = 0; x < 1440; x++) o[240 + x] = line[x * w / 1440] | 0xff000000;
        }
    }
    jpeg_finish_decompress(&c);
    jpeg_destroy_decompress(&c);
    *had = n;
    return 1;
}

static inline uint32_t over(uint32_t c, uint32_t under) {
    const uint32_t a = 255 - (c >> 24), rb = (under & 0xff00ff) * a + 0x800080, g = (under >> 8 & 0xff) * a + 0x80;
    return c + (((rb + (rb >> 8 & 0xff00ff)) >> 8 & 0xff00ff) | ((g + (g >> 8)) & 0xff00));
}
static void lay(uint32_t *to, const rig_plane *given, int w, int h) {
    rig_plane cut = *given;
    if (!cut.w || !cut.h || cut.stride < cut.w) return;
    if (cut.cw && (cut.cx >= cut.w || cut.cy >= cut.h)) return;
    const uint32_t cx = cut.cw ? cut.cx : 0, cy = cut.cw ? cut.cy : 0;
    const uint32_t cw = cut.cw && cut.cw < cut.w - cx ? cut.cw : cut.w - cx, ch = cut.cw && cut.ch < cut.h - cy ? cut.ch : cut.h - cy;
    if (!cut.nv12 && cut.w > (uint32_t)w) cut.stride = (uint32_t)w * 4; /* lines of the panel's length: DJI's UI comes out garbled in 3D */
    const rig_plane *p = &cut;
    const int x0 = p->x < 0 ? -p->x : 0, y0 = p->y < 0 ? -p->y : 0;
    const int x1 = p->x + (int)cw > w ? w - p->x : (int)cw;
    const int y1 = p->y + (int)ch > h ? h - p->y : (int)ch;
    if (x0 >= x1 || y0 >= y1) return;
    const size_t need = p->nv12 ? (size_t)p->chroma + (size_t)p->stride * ((p->h + 1) / 2) : (size_t)p->stride * p->h;
    const uint8_t *b = buffer(p->buffer, need);
    if (!b) return;
    const uint32_t alpha = p->global ? p->alpha & 255 : 255;
    for (int y = y0; y < y1; y++) {
        uint32_t *o = to + (size_t)(y + p->y) * W;
        if (!p->nv12) {
            const uint32_t *s = (const uint32_t *)(const void *)(b + (size_t)(y + (int)cy) * p->stride) + cx;
            if (!p->global)
                for (int x = x0; x < x1; x++) o[x + p->x] = over(s[x], o[x + p->x]);
            else
                for (int x = x0; x < x1; x++) { /* the whole layer at that alpha, its transparent pixels too, as the VOP does */
                    const uint32_t c = s[x] & 0xffffff;
                    o[x + p->x] = over((((c & 0xff00ff) * alpha >> 8) & 0xff00ff) | (((c & 0xff00) * alpha >> 8) & 0xff00) | alpha << 24,
                                       o[x + p->x]);
                }
            continue;
        }
        const int from = y + (int)cy;
        const uint8_t *l = b + (size_t)from * p->stride + cx, *uv = b + p->chroma + (size_t)(from / 2) * p->stride;
        for (int x = x0; x < x1; x++) {
            const int in = x + (int)cx, c = 298 * (l[x] - 16) + 128, u = uv[in & ~1] - 128, v = uv[in | 1] - 128;
            int r = (c + 459 * v) >> 8, g = (c - 55 * u - 136 * v) >> 8, bl = (c + 541 * u) >> 8;
            r = r < 0 ? 0 : r > 255 ? 255 : r, g = g < 0 ? 0 : g > 255 ? 255 : g, bl = bl < 0 ? 0 : bl > 255 ? 255 : bl;
            o[x + p->x] = 0xff000000u | (uint32_t)r << 16 | (uint32_t)g << 8 | (uint32_t)bl;
        }
    }
}

static uint32_t encode(uint8_t *to, const uint8_t *px, uint32_t w, uint32_t h, uint32_t stride) {
    struct jpeg_compress_struct c;
    struct jpeg_error_mgr e;
    unsigned char *made = to;
    unsigned long len = ROOM;
    c.err = jpeg_std_error(&e);
    jpeg_create_compress(&c);
    jpeg_mem_dest(&c, &made, &len);
    c.image_width = w, c.image_height = h, c.input_components = 4, c.in_color_space = JCS_EXT_BGRA;
    jpeg_set_defaults(&c);
    jpeg_set_quality(&c, 88, 1);
    c.comp_info[0].h_samp_factor = c.comp_info[0].v_samp_factor = 1; /* thin coloured letters */
    jpeg_start_compress(&c, 1);
    while (c.next_scanline < h) {
        JSAMPROW r = (JSAMPROW)(px + (size_t)c.next_scanline * stride);
        jpeg_write_scanlines(&c, &r, 1);
    }
    jpeg_finish_compress(&c);
    jpeg_destroy_compress(&c);
    if (made != to) {
        free(made);
        return 0;
    }
    return (uint32_t)len;
}

static void *shared(const char *path, size_t n) {
    const int fd = open(path, O_RDWR | O_CREAT | O_CLOEXEC, 0644);
    if (fd < 0 || ftruncate(fd, (off_t)n)) {
        perror(path);
        exit(1);
    }
    void *m = mmap(NULL, n, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    close(fd);
    return m == MAP_FAILED ? NULL : m;
}

/* The picture of the stand-in's home screen: ours, plain. */
static int home_picture(const char *path) {
    uint32_t *px = malloc(W * H * 4);
    uint8_t *jpeg = malloc(ROOM);
    for (int y = 0; y < H; y++)
        for (int x = 0; x < W; x++) {
            const int k = 22 + y * 26 / H + ((x + y) % 120 < 2 ? 7 : 0);
            px[y * W + x] = 0xff000000u | (uint32_t)k << 16 | (uint32_t)(k + 8) << 8 | (uint32_t)(k + 16);
        }
    const uint32_t n = encode(jpeg, (uint8_t *)px, W, H, W * 4);
    FILE *f = fopen(path, "wb");
    return f && fwrite(jpeg, 1, n, f) == n && fclose(f) == 0 ? 0 : 1;
}

static void eye(const char *frame, const char *to) {
    out *o = shared(to, sizeof *o);
    const rig_frame *f = NULL;
    size_t len = 0;
    uint8_t *copy = NULL;
    for (uint32_t had = 0;; usleep(8000)) {
        if (now_us() - __atomic_load_n(&o->watched_us, __ATOMIC_RELAXED) > 3000000) {
            had = 0;
            continue;
        }
        if (!f) {
            const int fd = open(frame, O_RDONLY | O_CLOEXEC);
            struct stat st;
            if (fd >= 0 && !fstat(fd, &st) && (size_t)st.st_size > sizeof *f) {
                len = (size_t)st.st_size;
                f = mmap(NULL, len, PROT_READ, MAP_SHARED, fd, 0);
                if (f == MAP_FAILED) f = NULL;
                copy = f ? malloc(len) : NULL;
            }
            if (fd >= 0) close(fd);
            continue;
        }
        const uint32_t seq = __atomic_load_n(&f->seq, __ATOMIC_ACQUIRE), h = f->h, stride = f->stride, w = f->w;
        if (seq == had || seq % 2 || f->magic != RIG_FRAME_MAGIC || !w || !h || stride < w * 4 || (size_t)stride * h + sizeof *f > len)
            continue;
        memcpy(copy, f + 1, (size_t)stride * h);
        __atomic_thread_fence(__ATOMIC_ACQUIRE);
        if (__atomic_load_n(&f->seq, __ATOMIC_RELAXED) != seq) continue;
        __atomic_fetch_add(&o->seq, 1, __ATOMIC_ACQ_REL);
        o->w = w, o->h = h;
        o->jpeg_len = encode(o->jpeg, copy, w, h, stride);
        __atomic_fetch_add(&o->seq, 1, __ATOMIC_ACQ_REL);
        had = seq;
    }
}

/* The planes of one eye over what is behind them, w x h of it, into FRAME. */
static void compose(rig_frame *f, const uint32_t *under, const rig_plane *planes, int w, int h) {
    uint32_t *px = (uint32_t *)(f + 1);
    __atomic_fetch_add(&f->seq, 1, __ATOMIC_ACQ_REL);
    for (int y = 0; y < h; y++) memcpy(px + (size_t)y * W, under + (size_t)y * W, (size_t)w * 4);
    for (unsigned place = 0; place < 8; place++)
        for (int i = 0; i < RIG_PLANES; i++)
            if (planes[i].on && planes[i].order == place && planes[i].buffer[0]) {
                lay(px, &planes[i], w, h);
                break;
            }
    __atomic_fetch_add(&f->seq, 1, __ATOMIC_ACQ_REL);
}

static rig_frame *frame_file(const char *path) {
    rig_frame *f = shared(path, sizeof *f + W * H * 4);
    if (!f) exit(1);
    f->w = W, f->h = H, f->stride = W * 4, f->magic = RIG_FRAME_MAGIC;
    return f;
}

/* As their owners left them, each whole. */
static void read_planes(rig_plane *to, const rig_plane *from) {
    for (int i = 0; i < RIG_PLANES; i++) {
        uint32_t seq;
        int tries = 0; /* a writer that was killed in between leaves the counter odd */
        do {
            seq = __atomic_load_n(&from[i].seq, __ATOMIC_ACQUIRE);
            to[i] = from[i];
            __atomic_thread_fence(__ATOMIC_ACQUIRE);
        } while (seq % 2 && ++tries < 40 && !usleep(50));
    }
}

int main(int argc, char **argv) {
    if (argc == 3 && !strcmp(argv[1], "--home")) return home_picture(argv[2]);
    prctl(PR_SET_PDEATHSIG, SIGKILL);
    if (argc == 4 && !strcmp(argv[1], "--eye")) eye(argv[2], argv[3]);
    if (argc < 3) return 2;
    snprintf(dir, sizeof dir, "%s", argv[1]);
    char path[700];
    snprintf(path, sizeof path, "%s/panel", dir);
    rig_panel *panel = shared(path, sizeof *panel);
    rig_frame *f = frame_file(argv[2]), *right = NULL;
    video *v = NULL;
    if (argc > 3) {
        const int fd = open(argv[3], O_RDWR | O_CLOEXEC);
        struct stat st;
        if (fd >= 0 && !fstat(fd, &st) && (size_t)st.st_size == sizeof *v)
            v = mmap(NULL, sizeof *v, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
        if (v == MAP_FAILED) v = NULL;
        if (fd >= 0) close(fd);
    }
    static uint32_t under[W * H];
    for (int i = 0; i < W * H; i++) under[i] = v ? 0xff000000 : 0xff3a3f44;
    rig_plane had[RIG_EYES][RIG_PLANES] = { 0 };
    uint32_t had_picture = 0, had_timing = 0;
    for (long turn = 0;; turn++, usleep(8000)) {
        if (turn % 60 == 0) sweep(panel);
        if (v && turn % 4 == 0) __atomic_store_n(&v->watched_us, now_us(), __ATOMIC_RELAXED);
        static rig_plane now[RIG_EYES][RIG_PLANES];
        const uint32_t timing = panel->timing;
        const int in_3d = timing == RIG_3D, new_under = behind(under, v, &had_picture) || !turn || timing != had_timing;
        for (int eye = 0; eye < RIG_EYES; eye++) read_planes(now[eye], panel->plane[eye]);
        if (new_under || memcmp(now[0], had[0], sizeof now[0])) compose(f, under, now[0], in_3d ? W_3D : W, in_3d ? H_3D : H);
        if (in_3d && (new_under || memcmp(now[1], had[1], sizeof now[1]))) {
            if (!right) {
                snprintf(path, sizeof path, "%s.right", argv[2]);
                right = frame_file(path);
            }
            compose(right, under, now[1], W_3D, H_3D);
        }
        memcpy(had, now, sizeof had);
        had_timing = timing;
    }
}
