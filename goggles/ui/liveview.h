/* SPDX-License-Identifier: AGPL-3.0-or-later */
/* The goggles' screen as H.264, from goggles/liveview.py to DJI's client library (dji.c): a file with the newest access units. */
#ifndef TGEMU_LIVEVIEW_H
#define TGEMU_LIVEVIEW_H

#include <fcntl.h>
#include <stdint.h>
#include <sys/mman.h>
#include <unistd.h>

#define LIVEVIEW_PATH  "/dev/liveview"
#define LIVEVIEW_SLOTS 32
#define LIVEVIEW_UNIT  (1 << 20)
typedef struct {
    uint32_t number, len, extra, key; /* number: from 1, 0 while it is written; extra: SPS and PPS, behind the len bytes */
    uint8_t data[LIVEVIEW_UNIT];
} liveview_slot;
typedef struct {
    uint32_t newest, rest[3];
    liveview_slot slot[LIVEVIEW_SLOTS];
} liveview;

static inline const liveview *liveview_open(const char *path) {
    for (int tries = 0; tries < 100; tries++, usleep(50000)) {
        const int fd = open(path, O_RDONLY | O_CLOEXEC);
        if (fd < 0) continue;
        void *v = lseek(fd, 0, SEEK_END) == (off_t)sizeof(liveview) ? mmap(0, sizeof(liveview), PROT_READ, MAP_SHARED, fd, 0) : MAP_FAILED;
        close(fd);
        if (v != MAP_FAILED) return v;
    }
    return 0;
}

#endif
