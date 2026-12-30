/* SPDX-License-Identifier: AGPL-3.0-or-later */
/* What the camera, the live analog viewer and the page share beside camera/video.h: one file each in the run's folder. */
#ifndef TGEMU_LIVE_H
#define TGEMU_LIVE_H
#include <stdint.h>

#include "camera/video.h"

/* "raw": the camera's pictures before anything was done to them, while the analog side runs */
#define RAW_SLOTS 6
typedef struct {
    uint32_t number, pad;
    int64_t taken_us;
    uint8_t rgb[VIDEO_H][VIDEO_W][3];
} raw_slot;
typedef struct {
    uint32_t magic, newest;
    raw_slot slot[RAW_SLOTS];
} raw_pictures;

/* "analog.jpg.shm": what the pilot sees. chain/analog_view.py reads it: keep its offsets there in step */
#define SEEN_JPEG 400000
typedef struct {
    uint32_t number, len; /* even: whole */
    float metres, wall_db, null_db, cn_db, dbm, gain;
    uint8_t jpeg[SEEN_JPEG];
} seen_picture;

static inline void *shared(const char *path, size_t bytes, int make) {
    const int fd = open(path, O_RDWR | (make ? O_CREAT : 0), 0644);
    if (fd < 0) return NULL;
    if (make && ftruncate(fd, (off_t)bytes)) return close(fd), NULL;
    const int whole = lseek(fd, 0, SEEK_END) == (off_t)bytes;
    void *p = whole ? mmap(NULL, bytes, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0) : MAP_FAILED;
    close(fd);
    return p == MAP_FAILED ? NULL : p;
}
#endif
