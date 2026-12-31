/* SPDX-License-Identifier: AGPL-3.0-or-later */
/* Where the head looks, and the MCU's clock, for what stands in for the MCU: frwk.c in the rig, dji/shim/mcu.c for DJI's UI.
 * goggles/head.py writes the track.
 *
 * The goggles' MCU sent 6001 attitudes in 60 s with stamps of the SoC's clock (measured). So each packet belongs to a multiple of
 * 10 ms, and its stamp and its angles are those of that moment, however late this computer wakes the thread. */
#ifndef TGEMU_HEAD_H
#define TGEMU_HEAD_H
#include <fcntl.h>
#include <math.h>
#include <stdint.h>
#include <sys/mman.h>
#include <time.h>
#include <unistd.h>

#include "rig.h"

#define HEAD_PERIOD_US 10000
#define HEAD_LOST_US   200000 /* what is later than this is not sent any more: the program stood still */

static int64_t head_now(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (int64_t)t.tv_sec * 1000000 + t.tv_nsec / 1000;
}

static const rig_head *head_open(const char *path) {
    const int fd = open(path, O_RDONLY | O_CLOEXEC);
    void *m = fd < 0 ? MAP_FAILED : mmap(NULL, sizeof(rig_head), PROT_READ, MAP_SHARED, fd, 0);
    if (fd >= 0) close(fd);
    return m == MAP_FAILED ? NULL : m;
}

/* Yaw, pitch and roll in degrees at that moment, straight from one pose of the track to the next. */
static void head_angles(const rig_head *h, int64_t at, float out[3]) {
    uint32_t seq;
    do {
        seq = __atomic_load_n(&h->seq, __ATOMIC_ACQUIRE);
        uint32_t n = h->n;
        if (n < 1 || n > RIG_POSES) n = 1; /* half written: another round */
        const rig_pose *p = h->pose;
        const double whole = p[n - 1].s;
        double t = (double)(at - h->from_us) / 1e6;
        if (t < 0) t = 0;
        if (h->repeats && whole > 0) t = fmod(t, whole);
        uint32_t low = 0, high = n - 1; /* the last pose that is not after t */
        while (low < high) {
            const uint32_t middle = (low + high + 1) / 2;
            if (p[middle].s <= t) low = middle;
            else high = middle - 1;
        }
        const rig_pose *a = &p[low], *b = &p[low + 1 < n ? low + 1 : low];
        const double part = b->s > a->s && t > a->s ? (t - a->s) / (b->s - a->s) : 0;
        for (int i = 0; i < 3; i++) out[i] = (float)(a->angle[i] + (b->angle[i] - a->angle[i]) * part);
    } while (seq % 2 || seq != __atomic_load_n(&h->seq, __ATOMIC_ACQUIRE));
}

/* w, x, y, z; x is the axis of roll, y of pitch, z of yaw. */
static void head_turned(const float angle[3], float q[4]) {
    const float half = 3.14159265f / 360, y = angle[0] * half, p = angle[1] * half, r = angle[2] * half;
    q[0] = cosf(r) * cosf(p) * cosf(y) + sinf(r) * sinf(p) * sinf(y);
    q[1] = sinf(r) * cosf(p) * cosf(y) - cosf(r) * sinf(p) * sinf(y);
    q[2] = cosf(r) * sinf(p) * cosf(y) + sinf(r) * cosf(p) * sinf(y);
    q[3] = cosf(r) * cosf(p) * sinf(y) - sinf(r) * sinf(p) * cosf(y);
}

/* The MCU's 26 bytes: the attitude, the stamp in us, which wraps, 4 bytes of nothing, the rate. */
typedef struct __attribute__((packed)) {
    float q[4];
    uint32_t us, zero;
    uint16_t hz;
} head_packet;
_Static_assert(sizeof(head_packet) == 26, "the hub checks its length");

/* Waits for the next moment and says what the MCU sends then. *at: the last one, 0 at first. */
static void head_next(const rig_head *h, int64_t *at, head_packet *out) {
    const int64_t now = head_now(), start = h->clock_us;
    if (!*at || now - *at > HEAD_LOST_US) *at = start + (now - start) / HEAD_PERIOD_US * HEAD_PERIOD_US;
    *at += HEAD_PERIOD_US;
    const struct timespec until = { .tv_sec = *at / 1000000, .tv_nsec = *at % 1000000 * 1000 };
    while (clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &until, NULL)) {}
    float angle[3];
    head_angles(h, *at, angle);
    *out = (head_packet){ .us = (uint32_t)(*at - start), .hz = 1000000 / HEAD_PERIOD_US };
    float q[4];
    head_turned(angle, q);
    for (int i = 0; i < 4; i++) out->q[i] = q[i];
}
#endif
