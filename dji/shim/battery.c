/* SPDX-License-Identifier: AGPL-3.0-or-later */
/* A battery for the OSD, which else shows NA: the healthy goggles' 100 %, 8.43 V, 21 C, authentic, not charging (the real
 * IntegratedBatteryManager log lines: voltage 8.43 V, percent 100, temp 210 = 0.1 C, status 1, charge 1). */
#define _GNU_SOURCE
#include "shim.h"
#include <dlfcn.h>
#include <pthread.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

static void *g_self;

static void seed(void *self) {
    if (!self) return;
    int pct = 100;
    float volts = 8.43f;
    const char *pct_env = getenv("TGEMU_BATTERY_PCT");
    const char *volts_env = getenv("TGEMU_BATTERY_VOLTS");
    if (pct_env) pct = atoi(pct_env);
    if (volts_env) volts = strtof(volts_env, NULL);
    memcpy((char *)self + 0x2c, &volts, sizeof volts);
    memcpy((char *)self + 0x30, &pct, sizeof pct);
    unsigned char auth = 1, tmp = 0, status = 1, charge = 1;
    memcpy((char *)self + 0x34, &auth, 1);
    memcpy((char *)self + 0x35, &tmp, 1);
    memcpy((char *)self + 0x50, &status, 1);
    memcpy((char *)self + 0x51, &charge, 1);
    short temp = 210;
    memcpy((char *)self + 0x52, &temp, sizeof temp);
    void (*push)(void *) = (void (*)(void *))dlsym(RTLD_DEFAULT, "_ZN24IntegratedBatteryManager15pushBatteryInfoEv");
    if (push) push(self);
}

static void *battery_thread(void *arg) {
    (void)arg;
    for (int i = 0; i < 12; i++) {
        usleep(1000000);
        if (g_self) seed(g_self);
    }
    return NULL;
}

extern void real_init(void *) __asm__("_ZN24IntegratedBatteryManager4initEv");
EXPORT void battery_init(void *) __asm__("_ZN24IntegratedBatteryManager4initEv");

EXPORT void battery_init(void *self) {
    static void (*real)(void *);
    if (!real) real = (void (*)(void *))dlsym(RTLD_NEXT, "_ZN24IntegratedBatteryManager4initEv");
    if (real) real(self);
    g_self = self;
    seed(self);
    pthread_t t;
    if (pthread_create(&t, NULL, battery_thread, NULL) == 0) pthread_detach(t);
}
