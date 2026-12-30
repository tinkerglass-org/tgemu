/* SPDX-License-Identifier: AGPL-3.0-or-later */
/* Stands in for DJI's message bus, as far as the hub uses it (device/core/hub/mcu_duss.c): two addresses, one owner each, and the MCU that sends
 * the head's attitude 100 times a second while it is told to. Whether it is told to outlives every program, as on the goggles: /dev/mcu. */
#include <fcntl.h>
#include <math.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/file.h>
#include <sys/mman.h>
#include <time.h>
#include <unistd.h>

#include "rig.h"

#define EXPORT __attribute__((visibility("default")))
enum { TAKEN = -1007, MCU = 0x1902, DIAG = 0x1e07, PLAYER = 0x1e03, SET_ATTITUDE = 0x150031 };
typedef struct __attribute__((packed)) {
    uint32_t id;
    uint16_t machine, host, attrib, pad0, seq, pad1;
    uint32_t len;
    uint8_t data[];
} message;
typedef struct {
    int (*request)(void *, message *, void *);
    void *ack;
    uint32_t flags, pad;
    void *user, *reserved;
} command;
typedef struct {
    uint16_t host;
    int lock;
    command attitude;
} client;

static int mcu_on(void) {
    char c = '0';
    const int fd = open("/dev/mcu", O_RDONLY | O_CLOEXEC);
    if (fd >= 0) {
        if (read(fd, &c, 1) != 1) c = '0';
        close(fd);
    }
    return c == '1';
}

static void *stream(void *arg) {
    client *c = arg;
    const int fd = open(RIG_HEAD, O_RDONLY | O_CLOEXEC);
    const float *head = fd < 0 ? MAP_FAILED : mmap(NULL, 12, PROT_READ, MAP_SHARED, fd, 0);
    for (uint32_t us = 0; head != MAP_FAILED; us += 10000, usleep(10000)) {
        if (!mcu_on()) continue;
        const float half = 3.14159265f / 360, y = head[0] * half, p = head[1] * half, r = head[2] * half;
        const float q[4] = { cosf(r) * cosf(p) * cosf(y) + sinf(r) * sinf(p) * sinf(y),
                             sinf(r) * cosf(p) * cosf(y) - cosf(r) * sinf(p) * sinf(y),
                             cosf(r) * sinf(p) * cosf(y) + sinf(r) * cosf(p) * sinf(y),
                             cosf(r) * cosf(p) * sinf(y) - sinf(r) * sinf(p) * cosf(y) };
        uint8_t raw[sizeof(message) + 26] = { 0 };
        message *m = (message *)raw;
        const uint16_t rate = 100;
        m->id = 0x150032, m->len = 26;
        memcpy(m->data, q, 16), memcpy(m->data + 16, &us, 4), memcpy(m->data + 24, &rate, 2);
        c->attitude.request(c, m, c->attitude.user);
    }
    return NULL;
}

EXPORT int duss_sketch_initialize(void *attributes) {
    (void)attributes;
    return 0;
}
EXPORT const char *duss_sketch_get_config_file_name(void) { return "/system/etc/dji.json"; }
EXPORT int duss_mb_create_route_table(const char *cfg, const char *service, const char *role, uint16_t *host, void *table) {
    (void)cfg;
    (void)table;
    *host = !strcmp(service, "test") && !strcmp(role, "diag") ? DIAG : !strcmp(service, "media_service") ? PLAYER : 0;
    return *host ? 0 : -1;
}
EXPORT void duss_mb_destroy_route_table(void *table) { (void)table; }

EXPORT int duss_event_create_client(void *table, uint16_t host, void *a, void *b, void *unused, void **out) {
    (void)table;
    (void)a;
    (void)b;
    (void)unused;
    char path[48];
    snprintf(path, sizeof path, "/dev/socket/duss-%04x", host);
    client *c = calloc(1, sizeof *c);
    if (!c) return -1;
    c->host = host;
    c->lock = open(path, O_RDWR | O_CREAT | O_CLOEXEC, 0644);
    if (c->lock < 0 || flock(c->lock, LOCK_EX | LOCK_NB) < 0) {
        if (c->lock >= 0) close(c->lock);
        free(c);
        return TAKEN;
    }
    *out = c;
    return 0;
}
EXPORT int duss_event_start_client(void *c) { return c ? 0 : -1; }
EXPORT int duss_event_destroy_client(void *c) {
    close(((client *)c)->lock);
    free(c);
    return 0;
}

EXPORT int duss_event_register_dynamic_command_with_user_data(void *to, int set, uint32_t id, command *what) {
    pthread_t t;
    client *c = to;
    if (set != 0x15 || id != 0x32) return -1;
    c->attitude = *what;
    return pthread_create(&t, NULL, stream, c) ? -1 : pthread_detach(t);
}

EXPORT int duss_event_send_sync_v2(void *from, message *m, uint32_t timeout_us, void *answer, uint32_t *len) {
    (void)from;
    (void)timeout_us;
    if (m->host != MCU || m->id != SET_ATTITUDE || m->len != 5) return -1;
    const int fd = open("/dev/mcu", O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC, 0644);
    const int log = open("/dev/mcu.log", O_WRONLY | O_CREAT | O_APPEND | O_CLOEXEC, 0644);
    if (fd < 0 || dprintf(fd, "%d\n", m->data[0]) < 0) return -1;
    if (log >= 0) {
        dprintf(log, "%s %d\n", m->data[0] ? "start" : "stop", (int)getpid());
        close(log);
    }
    close(fd);
    message *back = answer;
    if (*len < sizeof *back + 1) return -1;
    back->len = 1, back->data[0] = 0;
    *len = sizeof *back + 1;
    return 0;
}
