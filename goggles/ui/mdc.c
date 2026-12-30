/* SPDX-License-Identifier: AGPL-3.0-or-later */
/* Stands in for DJI's media client library, for the one channel that Screen Cast takes the goggles' own screen from, as H.264 (its
 * bridge/liveview.c). goggles/liveview.py makes it. */
#include <pthread.h>
#include <string.h>

#include "goggles/ui/liveview.h"

#define EXPORT __attribute__((visibility("default")))
typedef struct {
    const char *name;
    void *channel;
    void (*on_buffer)(void *, void *, int, void *);
    void *rest[4];
} receiver;
static struct {
    pthread_t thread;
    receiver to;
    volatile int run;
} R;

EXPORT int mdc_connect(int a, void *cb, void *u, void **svc) {
    (void)a;
    (void)cb;
    (void)u;
    *svc = &R;
    return 0;
}
EXPORT int mdc_service_disconnect(void *s) {
    (void)s;
    return 0;
}
EXPORT int mdc_service_get_channel(void *s, void *attr, void **chan) {
    (void)s;
    *chan = *(char **)((char *)attr + 8);
    return 0;
}
EXPORT int mdc_buffer_get_dussfb(void *buf, void **fb) {
    *fb = buf;
    return 0;
}
EXPORT int mdc_buffer_get_dusssb(void *buf, void **sb) {
    *sb = buf;
    return 0;
}
EXPORT int duss_hal_mem_map(uint64_t h, void **va) {
    *va = (void *)(uintptr_t)h;
    return 0;
}
EXPORT int duss_hal_mem_unmap(uint64_t h) {
    (void)h;
    return 0;
}

static void *encoded(void *arg) {
    (void)arg;
    const liveview *v = liveview_open(LIVEVIEW_PATH);
    if (!v) return NULL;
    static uint8_t unit[LIVEVIEW_UNIT];
    uint32_t done = __atomic_load_n(&v->newest, __ATOMIC_ACQUIRE);
    while (R.run) {
        const uint32_t newest = __atomic_load_n(&v->newest, __ATOMIC_ACQUIRE);
        if (newest == done) {
            usleep(500);
            continue;
        }
        if (newest - done > LIVEVIEW_SLOTS / 2) done = newest - 1;
        const liveview_slot *s = &v->slot[++done % LIVEVIEW_SLOTS];
        const uint32_t len = s->len, extra = s->extra;
        if (len + extra > sizeof unit) continue;
        memcpy(unit, s->data, len + extra);
        if (__atomic_load_n(&s->number, __ATOMIC_ACQUIRE) != done) continue;
        uint8_t sb[816] = { 0 };
        const uint64_t mem = (uint64_t)(uintptr_t)unit;
        memcpy(sb + 0x20, &mem, 8), memcpy(sb + 0x40, &len, 4), memcpy(sb + 0x54, &len, 4), memcpy(sb + 0x58, &extra, 4);
        R.to.on_buffer(&R.to, sb, 0, NULL);
    }
    return NULL;
}

EXPORT int mdc_service_create_receiver(void *s, receiver *attr, void **rx) {
    (void)s;
    *rx = &R;
    if (R.run || !attr->channel || strcmp(attr->channel, "zv900_app_liveview_chn")) return 0;
    R.to = *attr;
    R.run = 1;
    return pthread_create(&R.thread, NULL, encoded, NULL);
}
EXPORT int mdc_receiver_release(void *rx) {
    (void)rx;
    if (!R.run) return 0;
    R.run = 0;
    return pthread_join(R.thread, NULL);
}
