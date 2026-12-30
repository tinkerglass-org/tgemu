/* SPDX-License-Identifier: AGPL-3.0-or-later */
/* Stands in for DJI's libapp_util.so: the buzzer and the switch of Real View, by the names and calls that core.display, Sounds and Quality of Life
 * use. Each note that would sound is a line in /dev/buzzer (goggles/sound.py makes a WAV of it); nothing here makes a sound. */
#include <fcntl.h>
#include <pthread.h>
#include <stdbool.h>
#include <stdio.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#include "standin.h"

/* ---- the buzzer: buzzer_play picks a pattern, a thread plays it note by note through playBack, which ends in gs_buzzer_playback ---- */
static pthread_mutex_t mu = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t more = PTHREAD_COND_INITIALIZER;
static char wanted[64];

EXPORT int gs_buzzer_playback(void *buzzer, unsigned hz, unsigned duty, int ms) {
    (void)buzzer;
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    const int fd = open("/dev/buzzer", O_WRONLY | O_CREAT | O_APPEND | O_CLOEXEC, 0644);
    if (fd >= 0) {
        dprintf(fd, "%.4f %u %u %d\n", (double)t.tv_sec + (double)t.tv_nsec / 1e9, hz, duty, ms);
        close(fd);
    }
    if (ms > 0) usleep((useconds_t)ms * 1000);
    return 0;
}
EXPORT int _ZN13BuzzerManager8playBackEiii(void *self, int hz, int duty, int ms) {
    return gs_buzzer_playback(self, (unsigned)hz, (unsigned)duty, ms);
}

static void *player(void *self) {
    for (;;) {
        char name[sizeof wanted];
        pthread_mutex_lock(&mu);
        while (!wanted[0]) pthread_cond_wait(&more, &mu);
        memcpy(name, wanted, sizeof name);
        wanted[0] = 0;
        pthread_mutex_unlock(&mu);
        const int warning = !strstr(name, "Button") && !strstr(name, "Focus") && !strstr(name, "Back"); /* ours, not DJI's patterns */
        for (int i = 0; i < (warning ? 3 : 1); i++) {
            _ZN13BuzzerManager8playBackEiii(self, warning ? 2700 : 4000, 8, warning ? 120 : 12);
            if (warning) usleep(80000);
        }
    }
    return NULL;
}
EXPORT void *_ZN13BuzzerManager11getInstanceEv(void) {
    static int self;
    static pthread_t thread;
    pthread_mutex_lock(&mu);
    if (!thread && !pthread_create(&thread, NULL, player, &self)) pthread_detach(thread);
    pthread_mutex_unlock(&mu);
    return &self;
}
EXPORT int buzzer_play(unsigned id, const char *wav, bool sync, unsigned count) {
    (void)id;
    (void)sync;
    (void)count;
    _ZN13BuzzerManager11getInstanceEv();
    pthread_mutex_lock(&mu);
    snprintf(wanted, sizeof wanted, "%s", wav);
    pthread_cond_signal(&more);
    pthread_mutex_unlock(&mu);
    return 1;
}

/* ---- Real View: a double tap from the MCU asks one of two managers ---- */
static int real_view;
EXPORT void *_ZN10VstManager11getInstanceEv(void) { return &real_view; }
EXPORT int _ZNK10VstManager11getVstStateEv(void *self) { return *(int *)self; }
EXPORT long _ZN10VstManager29triggerNormalVstToggleRequestEv(void *self) {
    *(int *)self ^= 1;
    return 1;
}
EXPORT long _ZN16VirtualLvManager32triggerVirtualToggleRequestByIMUEv(void *self) {
    *(int *)self ^= 1;
    return 1;
}
EXPORT void _ZN16UserInputManager15handleUserInputEi(int virtual_view) {
    if (virtual_view) _ZN16VirtualLvManager32triggerVirtualToggleRequestByIMUEv(&real_view);
    else _ZN10VstManager29triggerNormalVstToggleRequestEv(&real_view);
}
