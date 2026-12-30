/* SPDX-License-Identifier: AGPL-3.0-or-later */
/* Software media HAL for the sandboxed UI: JPEG decode of the image loader's
 * stream buffers (the box has no /dev/idec0 engine) and the c2d rotate/scale
 * it asks of /dev/c2d. libjpeg.so from the firmware does the JPEG work. */
#define _GNU_SOURCE
#include "shim.h"
#include <dlfcn.h>
#include <fcntl.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#define MAXIMG 128
#define MAXTMP 16

struct img {
    void *key;
    uint8_t *rgb;
    int w, h;
};

unsigned char tgemu_idec_dev[0x100] __attribute__((aligned(16)));
static unsigned char idec_priv[0x4000] __attribute__((aligned(16)));
static struct img imgs[MAXIMG];
static pthread_mutex_t img_lock = PTHREAD_MUTEX_INITIALIZER;
static int fake_inst;

/* ---- libjpeg.so (IJG v6b ABI, version 62, struct size 0x278) ---- */
typedef void *(*std_error_t)(void *);
typedef void (*create_t)(void *, int, size_t);
typedef void (*stdio_src_t)(void *, FILE *);
typedef int (*read_header_t)(void *, int);
typedef int (*start_dec_t)(void *);
typedef int (*read_lines_t)(void *, void *, unsigned int);
typedef void (*destroy_t)(void *);
static int jl_ready;
static std_error_t p_std_error;
static create_t p_create;
static stdio_src_t p_stdio_src;
static read_header_t p_read_header;
static start_dec_t p_start;
static read_lines_t p_read_scanlines;
static destroy_t p_destroy;

static int jpeg_load(void) {
    if (jl_ready) return 0;
    void *jl = dlopen("/system/lib64/libjpeg.so", RTLD_NOW);
    if (!jl) return -1;
    p_std_error = (std_error_t)dlsym(jl, "jpeg_std_error");
    p_create = (create_t)dlsym(jl, "jpeg_CreateDecompress");
    p_stdio_src = (stdio_src_t)dlsym(jl, "jpeg_stdio_src");
    p_read_header = (read_header_t)dlsym(jl, "jpeg_read_header");
    p_start = (start_dec_t)dlsym(jl, "jpeg_start_decompress");
    p_read_scanlines = (read_lines_t)dlsym(jl, "jpeg_read_scanlines");
    p_destroy = (destroy_t)dlsym(jl, "jpeg_destroy_decompress");
    if (!p_std_error || !p_create || !p_stdio_src || !p_read_header || !p_start || !p_read_scanlines || !p_destroy) return -1;
    jl_ready = 1;
    return 0;
}

typedef int (*mem_map_t)(void *, void **);
typedef int (*mem_size_t)(void *, uint32_t *);
static mem_map_t mem_map_fn;
static mem_size_t mem_size_fn;
static void resolve_mem(void) {
    if (mem_map_fn) return;
    mem_map_fn = (mem_map_t)dlsym(RTLD_DEFAULT, "duss_hal_mem_map");
    mem_size_fn = (mem_size_t)dlsym(RTLD_DEFAULT, "duss_hal_mem_get_size");
}

/* Buffer descriptor: +0x20 memory handle; FrameBuffer adds +0x28 format,
 * +0x38 width, +0x3c height, +0x40 stride. */
static uint8_t *desc_pixels(void *desc, uint32_t *w, uint32_t *h, uint32_t *stride, uint32_t *fmt) {
    resolve_mem();
    if (!desc || !mem_map_fn) return NULL;
    void *memh = *(void **)((char *)desc + 0x20);
    if (!memh) return NULL;
    void *addr = NULL;
    if (mem_map_fn(memh, &addr) != 0) return NULL;
    if (fmt) *fmt = *(uint32_t *)((char *)desc + 0x28);
    if (w) *w = *(uint32_t *)((char *)desc + 0x38);
    if (h) *h = *(uint32_t *)((char *)desc + 0x3c);
    if (stride) *stride = *(uint32_t *)((char *)desc + 0x40);
    return (uint8_t *)addr;
}

/* Writes the stream's JPEG into a private /tmp file (libjpeg v6b has no
 * memory source in this firmware) and returns a started decompressor. */
struct jpg {
    unsigned char d[632] __attribute__((aligned(16)));
    unsigned char err[512] __attribute__((aligned(16)));
    FILE *f;
    char path[72];
    int w, h;
};
static int jpg_open(void *stream_desc, struct jpg *j) {
    if (jpeg_load() != 0) return -1;
    uint32_t sz = 0;
    uint8_t *src = desc_pixels(stream_desc, NULL, NULL, NULL, NULL);
    if (!src) return -1;
    if (mem_size_fn) mem_size_fn(*(void **)((char *)stream_desc + 0x20), &sz);
    if (!sz || sz > (64u << 20)) return -1;
    size_t len = 0;
    for (size_t i = 2; i + 1 < sz; i++) {
        if (src[i] == 0xff && src[i + 1] == 0xd9) {
            len = i + 2;
            break;
        }
    }
    if (!len) return -1;
    /* Keep a few files around so concurrent workers do not race on a name. */
    static int seq;
    for (int tries = 0; tries < 16; tries++) {
        int n = __atomic_add_fetch(&seq, 1, __ATOMIC_RELAXED);
        snprintf(j->path, sizeof(j->path), "/tmp/tgimg_%d_%d.jpg", (int)getpid(), n);
        int fd = open(j->path, O_WRONLY | O_CREAT | O_TRUNC, 0600);
        if (fd < 0) return -1;
        size_t off = 0;
        while (off < len) {
            ssize_t r = write(fd, src + off, len - off);
            if (r <= 0) break;
            off += (size_t)r;
        }
        close(fd);
        break;
    }
    j->f = fopen(j->path, "rb");
    if (!j->f) {
        unlink(j->path);
        return -1;
    }
    memset(j->d, 0, sizeof(j->d));
    memset(j->err, 0, sizeof(j->err));
    *(void **)j->d = p_std_error(j->err);
    p_create(j->d, 62, sizeof(j->d));
    p_stdio_src(j->d, j->f);
    if (p_read_header(j->d, 1) != 1) {
        p_destroy(j->d);
        fclose(j->f);
        unlink(j->path);
        return -1;
    }
    j->w = (int)*(uint32_t *)(j->d + 0x34);
    j->h = (int)*(uint32_t *)(j->d + 0x38);
    return (j->w > 0 && j->h > 0 && j->w <= 8192 && j->h <= 8192) ? 0 : -1;
}
static void jpg_close(struct jpg *j) {
    if (j->d[0x24]) p_destroy(j->d);
    if (j->f) fclose(j->f);
    unlink(j->path);
}

static uint8_t *decode_rgb(void *stream_desc, int *w_out, int *h_out) {
    struct jpg j;
    if (jpg_open(stream_desc, &j) != 0) return NULL;
    int w = j.w, h = j.h;
    uint8_t *rgb = malloc((size_t)w * h * 3);
    if (!rgb) {
        jpg_close(&j);
        return NULL;
    }
    if (p_start(j.d)) {
        unsigned char row[8192 * 3];
        for (int y = 0; y < h; y++) {
            unsigned char *rp = row;
            if (p_read_scanlines(j.d, &rp, 1) != 1) break;
            memcpy(rgb + (size_t)y * w * 3, row, (size_t)w * 3);
        }
    }
    jpg_close(&j);
    if (w_out) *w_out = w;
    if (h_out) *h_out = h;
    return rgb;
}

/* ---- image map ---- */
static struct img *img_find(void *key) {
    for (int i = 0; i < MAXIMG; i++)
        if (imgs[i].key == key) return &imgs[i];
    return NULL;
}
static struct img *img_put(void *key, uint8_t *rgb, int w, int h) {
    struct img *im = img_find(key);
    if (!im)
        for (int i = 0; i < MAXIMG; i++)
            if (!imgs[i].key) {
                im = &imgs[i];
                break;
            }
    if (!im) {
        free(rgb);
        return NULL;
    }
    if (im->key && im->rgb) free(im->rgb);
    im->key = key;
    im->rgb = rgb;
    im->w = w;
    im->h = h;
    return im;
}

/* ---- idec (JPEG) ---- */
EXPORT void *tgemu_idec_device(void) {
    *(void **)(tgemu_idec_dev + 0x70) = idec_priv;
    return tgemu_idec_dev;
}

EXPORT int duss_hal_idec_parse(void *dev, void *info) {
    (void)dev;
    if (!info) return -1001;
    struct jpg j;
    if (jpg_open(*(void **)info, &j) != 0) return -1001;
    int w = j.w, h = j.h;
    jpg_close(&j);
    *(uint32_t *)((char *)info + 8) = (uint32_t)w;
    *(uint32_t *)((char *)info + 12) = (uint32_t)h;
    *(uint8_t *)((char *)info + 0x10) = 0;
    return 0;
}

EXPORT int duss_hal_idec_decfrm(void *dev, void *info) {
    (void)dev;
    if (!info) return -1001;
    void *src_desc = *(void **)info;
    void *dst_desc = *(void **)((char *)info + 8);
    int w = 0, h = 0;
    uint8_t *rgb = decode_rgb(src_desc, &w, &h);
    if (!rgb) return -1001;
    pthread_mutex_lock(&img_lock);
    img_put(dst_desc, rgb, w, h);
    pthread_mutex_unlock(&img_lock);
    return 0;
}

/* ---- c2d ---- */
EXPORT int duss_hal_2d_create_instance(void *a, void *cfg, void *out) {
    (void)a;
    (void)cfg;
    if (out) *(void **)out = &fake_inst;
    return 0;
}
EXPORT int duss_hal_2d_destroy_instance(void *a, void *out) {
    (void)a;
    (void)out;
    return 0;
}

static uint8_t *rotate_rgb(const uint8_t *src, int sw, int sh, int angle, int *dw, int *dh) {
    int ow = sw, oh = sh;
    if (angle == 1 || angle == 3) {
        ow = sh;
        oh = sw;
    }
    uint8_t *out = malloc((size_t)ow * oh * 3);
    if (!out) return NULL;
    for (int y = 0; y < oh; y++) {
        for (int x = 0; x < ow; x++) {
            int sx, sy;
            if (angle == 0) {
                sx = x;
                sy = y;
            } else if (angle == 1) {
                sx = y;
                sy = sh - 1 - x;
            } else if (angle == 2) {
                sx = sw - 1 - x;
                sy = sh - 1 - y;
            } else {
                sx = sw - 1 - y;
                sy = x;
            }
            memcpy(out + ((size_t)y * ow + x) * 3, src + ((size_t)sy * sw + sx) * 3, 3);
        }
    }
    *dw = ow;
    *dh = oh;
    return out;
}

/* Scale and convert RGB888 to the destination's 32-bit format directly into
 * the FrameBuffer mapping. */
static void scale_to_dst(const uint8_t *src, int sw, int sh, uint8_t *dst, int stride, int dw, int dh, uint32_t fmt) {
    int swap = (fmt == 20002);
    if (sw == dw && sh == dh) {
        for (int y = 0; y < dh; y++) {
            const uint8_t *s = src + (size_t)y * sw * 3;
            uint8_t *o = dst + (size_t)y * stride;
            for (int x = 0; x < dw; x++) {
                uint8_t r = s[x * 3], g = s[x * 3 + 1], b = s[x * 3 + 2];
                if (swap) {
                    o[x * 4] = b;
                    o[x * 4 + 1] = g;
                    o[x * 4 + 2] = r;
                } else {
                    o[x * 4] = r;
                    o[x * 4 + 1] = g;
                    o[x * 4 + 2] = b;
                }
                o[x * 4 + 3] = 255;
            }
        }
        return;
    }
    int *x0 = malloc((size_t)dw * sizeof(int));
    int *wx = malloc((size_t)dw * sizeof(int));
    if (!x0 || !wx) {
        free(x0);
        free(wx);
        return;
    }
    for (int x = 0; x < dw; x++) {
        int fx = (int)((((int64_t)2 * x + 1) * sw * 256) / (2 * dw) - 128);
        if (fx < 0) fx = 0;
        int xi = fx >> 8;
        int w = fx & 255;
        if (xi >= sw - 1) {
            xi = sw - 1;
            w = 0;
        }
        x0[x] = xi * 3;
        wx[x] = w;
    }
    for (int y = 0; y < dh; y++) {
        int fy = (int)((((int64_t)2 * y + 1) * sh * 256) / (2 * dh) - 128);
        if (fy < 0) fy = 0;
        int yi = fy >> 8;
        int wy = fy & 255;
        if (yi >= sh - 1) {
            yi = sh - 1;
            wy = 0;
        }
        int yi1 = yi + 1 < sh ? yi + 1 : yi;
        const uint8_t *row0 = src + (size_t)yi * sw * 3;
        const uint8_t *row1 = src + (size_t)yi1 * sw * 3;
        uint8_t *o = dst + (size_t)y * stride;
        for (int x = 0; x < dw; x++) {
            int xo = x0[x];
            int w0 = 256 - wx[x], w1 = wx[x];
            const uint8_t *p00 = row0 + xo, *p01 = row0 + xo + 3;
            const uint8_t *p10 = row1 + xo, *p11 = row1 + xo + 3;
            int w00 = w0 * (256 - wy), w01 = w1 * (256 - wy);
            int w10 = w0 * wy, w11 = w1 * wy;
            uint8_t r = (uint8_t)((p00[0] * w00 + p01[0] * w01 + p10[0] * w10 + p11[0] * w11) >> 16);
            uint8_t g = (uint8_t)((p00[1] * w00 + p01[1] * w01 + p10[1] * w10 + p11[1] * w11) >> 16);
            uint8_t b = (uint8_t)((p00[2] * w00 + p01[2] * w01 + p10[2] * w10 + p11[2] * w11) >> 16);
            if (swap) {
                o[x * 4] = b;
                o[x * 4 + 1] = g;
                o[x * 4 + 2] = r;
            } else {
                o[x * 4] = r;
                o[x * 4 + 1] = g;
                o[x * 4 + 2] = b;
            }
            o[x * 4 + 3] = 255;
        }
    }
    free(x0);
    free(wx);
}

EXPORT int duss_hal_2d_draw(void *inst, void *param) {
    (void)inst;
    uint32_t op = *(uint32_t *)((char *)param + 0x78);
    void *src_desc = *(void **)((char *)param + 0x38);
    void *dst_desc = *(void **)((char *)param + 0xc0);
    uint32_t ow = *(uint32_t *)((char *)param + 0x84);
    uint32_t oh = *(uint32_t *)((char *)param + 0x88);
    pthread_mutex_lock(&img_lock);
    struct img *src = img_find(src_desc);
    if (!src) {
        pthread_mutex_unlock(&img_lock);
        return 0;
    }
    if (op == 1) {
        uint32_t angle = *(uint32_t *)((char *)param + 0x90);
        int dw = 0, dh = 0;
        uint8_t *rgb = rotate_rgb(src->rgb, src->w, src->h, (int)angle, &dw, &dh);
        if (!rgb) {
            pthread_mutex_unlock(&img_lock);
            return -1001;
        }
        img_put(dst_desc, rgb, dw, dh);
        pthread_mutex_unlock(&img_lock);
        return 0;
    }
    if (op == 2) {
        int dw = ow ? (int)ow : src->w;
        int dh = oh ? (int)oh : src->h;
        uint32_t dstride = 0, dfmt = 0, dwidth = 0, dheight = 0;
        uint8_t *pix = desc_pixels(dst_desc, &dwidth, &dheight, &dstride, &dfmt);
        if (pix && dstride >= (uint32_t)dw * 4) { scale_to_dst(src->rgb, src->w, src->h, pix, (int)dstride, dw, dh, dfmt); }
        pthread_mutex_unlock(&img_lock);
        return 0;
    }
    pthread_mutex_unlock(&img_lock);
    return 0;
}

EXPORT int duss_hal_2d_push(void *a, void *b) {
    (void)a;
    (void)b;
    return 0;
}
EXPORT int duss_hal_2d_flush_register(void *a) {
    (void)a;
    return 0;
}
EXPORT int duss_hal_2d_register_pop_handler(void *a, void *b, void *c) {
    (void)a;
    (void)b;
    (void)c;
    return 0;
}
EXPORT int duss_hal_2d_set_scaler_coef(void *a, void *b) {
    (void)a;
    (void)b;
    return 0;
}
EXPORT int duss_hal_2d_user_setting(void *a, void *b, void *c) {
    (void)a;
    (void)b;
    (void)c;
    return 0;
}
