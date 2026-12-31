/* SPDX-License-Identifier: AGPL-3.0-or-later */
/* The head IMU MCU stream for the sandbox: core.hub's IMU helper opens DJI's
 * libduml_frwk.so and asks DUSS to start the MCU attitude stream; the real
 * framework returns -1001 in the sandbox (no DUSS peers). For tinkerglass_hub
 * only, redirect that dlopen here and answer the small DUSS client API the
 * helper uses: MCU start/stop on 0x15/0x31 to imu:2, and 26-byte Glass
 * 0x15/0x32 quaternion packets at 100 Hz for a still head (identity). */
#define _GNU_SOURCE
#include "shim.h"
#include <dlfcn.h>
#include <fcntl.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#define HOST_IMU_MCU      0x1902
#define HOST_TEST_DIAG    0x1e07
#define HOST_MEDIA_PLAYER 0x1e03
#define MSG_MCU_ATTI_SET  ((uint32_t)((0x15u << 16) | 0x31u))
#define MSG_MCU_ATTI_MSG  ((uint32_t)((0x15u << 16) | 0x32u))
#define MCU_ATTI_MSG_LEN  26

typedef struct __attribute__((packed)) {
    uint32_t msg_id;
    uint16_t dst_machine, dst_host, attrib, pad0, seq, pad1;
    uint32_t len;
    uint8_t data[];
} duss_msg_t;

typedef int (*duss_cmd_cb)(void *client, duss_msg_t *ev, void *user);
typedef struct {
    duss_cmd_cb req_cb;
    void *ack_cb;
    uint32_t flags, pad;
    void *user, *reserved;
} duss_cmd_desc_t;

static int is_prog(const char *want) {
    static int hub = -1, tgd = -1;
    int *cache = !strcmp(want, "tinkerglass_hub") ? &hub : &tgd;
    if (*cache >= 0) return *cache;
    *cache = 0;
    char buf[512];
    int fd = open("/proc/self/cmdline", O_RDONLY | O_CLOEXEC);
    if (fd < 0) return 0;
    ssize_t n = read(fd, buf, sizeof buf - 1);
    close(fd);
    if (n <= 0) return 0;
    buf[n] = 0;
    const char *base = strrchr(buf, '/');
    base = base ? base + 1 : buf;
    *cache = strcmp(base, want) == 0;
    return *cache;
}

/* TinkerGlass's own programs (the UI, tgd, the hub and mods) get the fake DUSS below; every DJI service gets the real
 * libduml_frwk.so implementation, so that services in the sandbox can find each other and initialise the HAL lock. */
static int tg_process(void) {
    static int cached = -1;
    if (cached >= 0) return cached;
    cached = 0;
    char buf[512];
    int fd = open("/proc/self/cmdline", O_RDONLY | O_CLOEXEC);
    if (fd < 0) return 0;
    ssize_t n = read(fd, buf, sizeof buf - 1);
    close(fd);
    if (n <= 0) return 0;
    buf[n] = 0;
    cached = strstr(buf, "tinkerglass") != NULL || strstr(buf, "/mods/") != NULL || strstr(buf, "dji_glasses") != NULL;
    return cached;
}

/* tgd clears LD_PRELOAD before starting the hub and link (tgd/cores.c spawn).
 * Keep our MCU shim in the hub (and its --imu-helper child) so its dlopen of
 * libduml_frwk.so below sees the sandbox implementation, and the input devices (input.c) in the link, for `tg dev key`. */
EXPORT int unsetenv(const char *name) {
    static int (*real)(const char *);
    if (!real) real = (int (*)(const char *))dlsym(RTLD_NEXT, "unsetenv");
    if (name && !strcmp(name, "LD_PRELOAD") && is_prog("tgd")) {
        static int (*real_set)(const char *, const char *, int);
        if (!real_set) real_set = dlsym(RTLD_NEXT, "setenv");
        if (real_set) real_set("LD_PRELOAD", "/shims/lib/loader.so/mcu.so:/shims/lib/loader.so/input.so", 1);
        return 0;
    }
    return real ? real(name) : 0;
}

EXPORT void *dlopen(const char *filename, int flags) {
    static void *(*real)(const char *, int);
    if (!real) real = (void *(*)(const char *, int))dlsym(RTLD_NEXT, "dlopen");
    if (filename && strstr(filename, "libduml_frwk.so") && is_prog("tinkerglass_hub")) {
        return real ? real("/shims/lib/loader.so/mcu.so", flags) : NULL;
    }
    return real ? real(filename, flags) : NULL;
}

static pthread_mutex_t g_mu = PTHREAD_MUTEX_INITIALIZER;
static pthread_t g_thread;
static int g_started, g_on, g_registered;
static duss_cmd_cb g_cb;
static void *g_cb_user, *g_cb_client;

static void *feeder(void *arg) {
    (void)arg;
    uint32_t n = 0;
    for (;;) {
        struct timespec ts = { 0, 10000000 };
        nanosleep(&ts, NULL);
        duss_cmd_cb cb = NULL;
        void *user = NULL, *client = NULL;
        int on;
        pthread_mutex_lock(&g_mu);
        on = g_on;
        if (on && g_registered) {
            cb = g_cb;
            user = g_cb_user;
            client = g_cb_client;
        }
        pthread_mutex_unlock(&g_mu);
        if (!cb) continue;
        n++;
        float q[4] = { 1.0f, 0.0f, 0.0f, 0.0f };
        uint32_t t = n * 10000u;
        uint16_t rate = 100;
        uint8_t evbuf[sizeof(duss_msg_t) + MCU_ATTI_MSG_LEN];
        memset(evbuf, 0, sizeof evbuf);
        duss_msg_t *ev = (duss_msg_t *)evbuf;
        ev->msg_id = MSG_MCU_ATTI_MSG;
        ev->dst_host = HOST_MEDIA_PLAYER;
        ev->len = MCU_ATTI_MSG_LEN;
        memcpy(ev->data, q, 16);
        memcpy(ev->data + 16, &t, 4);
        memcpy(ev->data + 24, &rate, 2);
        cb(client, ev, user);
    }
    return NULL;
}

EXPORT int duss_sketch_initialize(void *attr) {
    if (!tg_process()) {
        static int (*real)(void *);
        if (!real) real = (int (*)(void *))dlsym(RTLD_NEXT, "duss_sketch_initialize");
        if (real) return real(attr);
    }
    return 0;
}

EXPORT const char *duss_sketch_get_config_file_name(void) { return "/system/etc/dji.json"; }

EXPORT int duss_mb_create_route_table(const char *cfg, const char *service, const char *role, uint16_t *host, void *rt) {
    if (!tg_process()) {
        static int (*real)(const char *, const char *, const char *, uint16_t *, void *);
        if (!real)
            real = (int (*)(const char *, const char *, const char *, uint16_t *, void *))dlsym(RTLD_NEXT, "duss_mb_create_route_table");
        if (real) return real(cfg, service, role, host, rt);
    }
    (void)cfg;
    (void)rt;
    uint16_t h = 0;
    if (service && role && !strcmp(service, "test") && !strcmp(role, "diag")) h = HOST_TEST_DIAG;
    else if (service && role && !strcmp(service, "media_service") && !strcmp(role, "media_player")) h = HOST_MEDIA_PLAYER;
    else return -1;
    if (host) *host = h;
    return 0;
}

EXPORT void duss_mb_destroy_route_table(void *rt) {
    if (!tg_process()) {
        static void (*real)(void *);
        if (!real) real = (void (*)(void *))dlsym(RTLD_NEXT, "duss_mb_destroy_route_table");
        if (real) {
            real(rt);
            return;
        }
    }
    (void)rt;
}

EXPORT int duss_event_create_client(void *rt, uint16_t host, void *a1, void *a2, void *unused, void **out) {
    if (!tg_process()) {
        static int (*real)(void *, uint16_t, void *, void *, void *, void **);
        if (!real) real = (int (*)(void *, uint16_t, void *, void *, void *, void **))dlsym(RTLD_NEXT, "duss_event_create_client");
        if (real) return real(rt, host, a1, a2, unused, out);
    }
    (void)rt;
    (void)a1;
    (void)a2;
    (void)unused;
    if (out) *out = (void *)(uintptr_t)(host ? host : 1);
    return 0;
}

EXPORT int duss_event_start_client(void *client) {
    if (!tg_process()) {
        static int (*real)(void *);
        if (!real) real = (int (*)(void *))dlsym(RTLD_NEXT, "duss_event_start_client");
        if (real) return real(client);
    }
    (void)client;
    return 0;
}

EXPORT int duss_event_send_sync_v2(void *client, duss_msg_t *msg, uint32_t timeout_us, void *resp, uint32_t *resp_len) {
    if (!tg_process()) {
        static int (*real)(void *, duss_msg_t *, uint32_t, void *, uint32_t *);
        if (!real) real = (int (*)(void *, duss_msg_t *, uint32_t, void *, uint32_t *))dlsym(RTLD_NEXT, "duss_event_send_sync_v2");
        if (real) return real(client, msg, timeout_us, resp, resp_len);
    }
    (void)client;
    (void)timeout_us;
    if (resp && resp_len) {
        duss_msg_t *rm = (duss_msg_t *)resp;
        memset(resp, 0, sizeof(duss_msg_t) + 1);
        rm->len = 1;
        rm->data[0] = 0;
        *resp_len = sizeof(duss_msg_t) + 1;
    }
    if (msg && msg->msg_id == MSG_MCU_ATTI_SET && msg->dst_host == HOST_IMU_MCU && msg->len >= 1 &&
        (msg->data[0] == 0 || msg->data[0] == 1)) {
        pthread_mutex_lock(&g_mu);
        g_on = msg->data[0] == 1;
        if (g_on && !g_started) {
            g_started = pthread_create(&g_thread, NULL, feeder, NULL) == 0;
            if (g_started) pthread_detach(g_thread);
        }
        pthread_mutex_unlock(&g_mu);
    }
    return 0;
}

EXPORT int duss_event_register_dynamic_command_with_user_data(void *client, int cmd_set, uint32_t cmd_id, void *desc) {
    if (!tg_process()) {
        static int (*real)(void *, int, uint32_t, void *);
        if (!real) real = (int (*)(void *, int, uint32_t, void *))dlsym(RTLD_NEXT, "duss_event_register_dynamic_command_with_user_data");
        if (real) return real(client, cmd_set, cmd_id, desc);
    }
    if (cmd_set != 0x15 || cmd_id != 0x32 || !desc) return -1;
    duss_cmd_desc_t *d = (duss_cmd_desc_t *)desc;
    pthread_mutex_lock(&g_mu);
    g_cb = d->req_cb;
    g_cb_user = d->user;
    g_cb_client = client;
    g_registered = g_cb != NULL;
    pthread_mutex_unlock(&g_mu);
    return 0;
}
