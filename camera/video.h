/* SPDX-License-Identifier: AGPL-3.0-or-later */
/* The pictures of the drone's camera: one file in the run's folder, which chain/panel.py and goggles/ui/panel.c read. */
#ifndef TGEMU_VIDEO_H
#define TGEMU_VIDEO_H

#include <fcntl.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <time.h>
#include <unistd.h>

#define VIDEO_MAGIC 0x4f454456u /* "VDEO" */
#define VIDEO_W     768
#define VIDEO_H     576
#define VIDEO_SLOTS 24
#define JPEG_MAX    262144
#define FPS         50

typedef struct {
    uint32_t number;                /* of the picture, from 1; 0: being written */
    uint32_t jpeg_len;              /* 0: not made, only every second one is, and only while somebody looks */
    int64_t taken_us, due_us;       /* its middle row; when the decoder hands it out */
    float tilt, light;              /* of the camera, degrees; the exposure */
    float mid_body[4], mid_from[3]; /* world from body, and the drone from home, when the middle row was read */
    uint8_t jpeg[JPEG_MAX];
} video_slot;

typedef struct {
    uint32_t magic, newest;
    int64_t watched_us;    /* the page was here: JPEGs are wanted */
    uint32_t late, unused; /* pictures that missed their time */
    video_slot slot[VIDEO_SLOTS];
} video;

/* chain/panel.py */
_Static_assert(offsetof(video_slot, jpeg) == 60 && sizeof(video_slot) == 262208 && offsetof(video, slot) == 24, "chain/panel.py");

static inline int64_t now_us(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (int64_t)t.tv_sec * 1000000 + t.tv_nsec / 1000;
}

static inline void sleep_until(int64_t us) {
    const struct timespec t = { us / 1000000, us % 1000000 * 1000 };
    while (clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &t, NULL)) {}
}

/* The camera makes it, the others wait for it. NULL when it never comes. */
static inline video *video_open(const char *path, int make) {
    for (int tries = 0; tries < 200; tries++, usleep(50000)) {
        const int fd = open(path, O_RDWR | (make ? O_CREAT : 0), 0644);
        if (fd < 0) continue;
        if (make && ftruncate(fd, sizeof(video))) return NULL;
        const int whole = lseek(fd, 0, SEEK_END) == (off_t)sizeof(video);
        video *v = whole ? mmap(NULL, sizeof *v, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0) : MAP_FAILED;
        close(fd);
        if (v != MAP_FAILED && (make || __atomic_load_n(&v->magic, __ATOMIC_ACQUIRE) == VIDEO_MAGIC)) return v;
        if (v != MAP_FAILED) munmap(v, sizeof *v);
    }
    fprintf(stderr, "no picture memory %s\n", path);
    return NULL;
}

#endif
