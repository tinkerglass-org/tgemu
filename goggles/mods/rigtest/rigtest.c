/* SPDX-License-Identifier: AGPL-3.0-or-later */
/* Misbehaves in the ways that crashtest cannot (goggles/cases.py). SPDX-License-Identifier: AGPL-3.0-or-later */
#include <pthread.h>
#include <signal.h>
#include <stdlib.h>
#include <unistd.h>

#include "tg.h"

TG_MOD("rigtest");

static int crash_s, freeze_s, eat_mb_s;

static int *volatile nowhere;

static void stay(int sig) {
    (void)sig;
    for (;;) pause();
}

static void *work(void *arg) {
    (void)arg;
    for (int s = 1;; s++) {
        sleep(1);
        if (s == crash_s) *nowhere = 1;
        if (s == freeze_s) kill(getpid(), SIGUSR2);
        if (!eat_mb_s) continue;
        const size_t n = (size_t)eat_mb_s << 20;
        volatile char *p = malloc(n);
        for (size_t i = 0; p && i < n; i += 4096) p[i] = 1;
    }
    return NULL;
}

__attribute__((visibility("default"))) int tg_mod_init(const tg_host *h) {
    char v[16];
    int slow_s = h->cfg_get(NULL, "slow_s", v, sizeof v) > 0 ? atoi(v) : 0;
    crash_s = h->cfg_get(NULL, "crash_s", v, sizeof v) > 0 ? atoi(v) : 0;
    freeze_s = h->cfg_get(NULL, "freeze_s", v, sizeof v) > 0 ? atoi(v) : 0;
    eat_mb_s = h->cfg_get(NULL, "eat_mb_s", v, sizeof v) > 0 ? atoi(v) : 0;
#ifdef BAD
    raise(SIGSEGV);
#endif
    if (slow_s) sleep((unsigned)slow_s);
    if (!crash_s && !freeze_s && !eat_mb_s) return 0;
    sigset_t set;
    sigemptyset(&set);
    sigaddset(&set, SIGUSR2);
    signal(SIGUSR2, stay);
    pthread_t t;
    pthread_sigmask(SIG_BLOCK, &set, NULL); /* the signal goes to the main thread */
    pthread_create(&t, NULL, work, NULL);
    pthread_sigmask(SIG_UNBLOCK, &set, NULL);
    return 0;
}
