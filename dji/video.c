/* SPDX-License-Identifier: AGPL-3.0-or-later */
/* Runs on the PC: JPEGs of a flight from standard input, each behind its length, to the pictures that the shims read:
 * 1920x1080 BGRA with the 4:3 picture in the middle, behind a header of 64 bytes whose number is odd while it is written. */
#include <fcntl.h>
#include <setjmp.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <jpeglib.h>
#include <sys/mman.h>
#include <unistd.h>

#define W          1920
#define H          1080
#define STRIDE     (W * 4)
#define FRAME_SIZE ((size_t)W * H * 4)
#define PICTURE_W  1440
#define PICTURE_H  1080
#define LEFT       ((W - PICTURE_W) / 2)
#define MAGIC      0x44564754u /* "TGVD" */

typedef struct {
    uint32_t magic, seq, w, h, stride, format;
    uint32_t rest[10];
} vid_frame;

struct failure {
    struct jpeg_error_mgr base;
    jmp_buf back;
};

static void failed(j_common_ptr c) {
    struct failure *f = (struct failure *)c->err;
    longjmp(f->back, 1);
}

static int decode(const unsigned char *jpeg, unsigned len, uint32_t **rows, int *rw, int *rh) {
    struct jpeg_decompress_struct c;
    struct failure f;
    c.err = jpeg_std_error(&f.base);
    f.base.error_exit = failed;
    if (setjmp(f.back)) {
        jpeg_destroy_decompress(&c);
        return 0;
    }
    jpeg_create_decompress(&c);
    jpeg_mem_src(&c, jpeg, len);
    if (jpeg_read_header(&c, TRUE) != JPEG_HEADER_OK) {
        jpeg_destroy_decompress(&c);
        return 0;
    }
    c.out_color_space = JCS_EXT_BGRA;
    jpeg_start_decompress(&c);
    const int w = (int)c.output_width, h = (int)c.output_height;
    if (w <= 0 || h <= 0 || w > 4096 || h > 4096) {
        jpeg_destroy_decompress(&c);
        return 0;
    }
    uint32_t *out = malloc((size_t)w * h * 4);
    if (!out) {
        jpeg_destroy_decompress(&c);
        return 0;
    }
    while (c.output_scanline < c.output_height) {
        uint32_t *pixels = out + (size_t)c.output_scanline * w;
        JSAMPROW row = (JSAMPROW)pixels;
        jpeg_read_scanlines(&c, &row, 1);
        for (int x = 0; x < w; x++) pixels[x] |= 0xff000000u;
    }
    jpeg_finish_decompress(&c);
    jpeg_destroy_decompress(&c);
    *rows = out;
    *rw = w;
    *rh = h;
    return 1;
}

static inline uint32_t lerp(uint32_t a, uint32_t b, int f) {
    const uint32_t inv = 65536 - f;
    uint32_t out = 0xff000000u;
    for (int shift = 0; shift <= 16; shift += 8) {
        const uint32_t ca = (a >> shift) & 255u, cb = (b >> shift) & 255u;
        out |= ((ca * inv + cb * (uint32_t)f) >> 16) << shift;
    }
    return out;
}

int main(int argc, char **argv) {
    if (argc != 2) return 2;
    const int fd = open(argv[1], O_RDWR | O_CREAT, 0644);
    if (fd < 0 || ftruncate(fd, (off_t)(sizeof(vid_frame) + FRAME_SIZE)) != 0) return 1;
    vid_frame *v = mmap(NULL, sizeof(vid_frame) + FRAME_SIZE, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    close(fd);
    if (v == MAP_FAILED) return 1;
    memset(v, 0, sizeof *v);
    uint32_t *pixels = (uint32_t *)(v + 1);
    for (size_t i = 0; i < (size_t)W * H; i++) pixels[i] = 0xff000000u;
    v->magic = MAGIC;
    v->w = W;
    v->h = H;
    v->stride = STRIDE;
    v->format = 0;
    v->seq = 0;
    uint32_t seq = 0;
    for (;;) {
        uint32_t len = 0;
        if (fread(&len, sizeof len, 1, stdin) != 1) break;
        if (!len || len > (8u << 20)) break;
        unsigned char *jpeg = malloc(len);
        if (!jpeg || fread(jpeg, 1, len, stdin) != len) {
            free(jpeg);
            break;
        }
        uint32_t *rows = NULL;
        int rw = 0, rh = 0;
        if (decode(jpeg, len, &rows, &rw, &rh)) {
            __atomic_store_n(&v->seq, seq + 1, __ATOMIC_RELEASE);
            __atomic_thread_fence(__ATOMIC_SEQ_CST);
            for (int y = 0; y < H; y++) {
                uint32_t *to = pixels + (size_t)y * W;
                const int syf = (int)((int64_t)y * (rh - 1) * 65536 / (H - 1));
                const int y0 = syf >> 16, y1 = y0 + 1 < rh ? y0 + 1 : y0, fy = syf & 0xffff;
                const uint32_t *r0 = rows + (size_t)y0 * rw, *r1 = rows + (size_t)y1 * rw;
                for (int x = 0; x < PICTURE_W; x++) {
                    const int sxf = (int)((int64_t)x * (rw - 1) * 65536 / (PICTURE_W - 1));
                    const int x0 = sxf >> 16, x1 = x0 + 1 < rw ? x0 + 1 : x0, fx = sxf & 0xffff;
                    const uint32_t a = lerp(r0[x0], r0[x1], fx), b = lerp(r1[x0], r1[x1], fx);
                    to[LEFT + x] = lerp(a, b, fy);
                }
                for (int x = 0; x < LEFT; x++) to[x] = to[W - 1 - x] = 0xff000000u;
            }
            seq += 2;
            __atomic_store_n(&v->seq, seq, __ATOMIC_RELEASE);
            free(rows);
        }
        free(jpeg);
    }
    munmap(v, sizeof(vid_frame) + FRAME_SIZE);
    return 0;
}
