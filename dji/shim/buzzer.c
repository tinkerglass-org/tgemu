/* SPDX-License-Identifier: AGPL-3.0-or-later */
/* The notes that DJI's player would sound, as goggles/ui/app_util.c writes them for goggles/sound.py: there is no PWM. */
#define _GNU_SOURCE
#include "shim.h"
#include <fcntl.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>
#include <unistd.h>

EXPORT int gs_buzzer_playback(void *buzzer, unsigned int hz, unsigned int duty, int ms) {
    (void)buzzer;
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    int fd = open("/tmp/buzzer.notes", O_WRONLY | O_CREAT | O_APPEND, 0644);
    if (fd >= 0) {
        char line[96];
        int n = snprintf(line, sizeof line, "%.4f %u %u %d\n", (double)t.tv_sec + (double)t.tv_nsec / 1e9, hz, duty, ms);
        if (n > 0) {
            ssize_t w = write(fd, line, (size_t)n);
            (void)w;
        }
        close(fd);
    }
    if (ms > 0) usleep((useconds_t)ms * 1000);
    return 0;
}
