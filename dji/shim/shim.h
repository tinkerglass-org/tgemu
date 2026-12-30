/* SPDX-License-Identifier: AGPL-3.0-or-later */
/* What the shims share. Each is a library of its own, in LD_PRELOAD (dji/sandbox.py). */
#pragma once
#include <fcntl.h>
#include <stdarg.h>
#include <stdio.h>
#include <unistd.h>

#define EXPORT __attribute__((visibility("default")))

__attribute__((unused, format(printf, 1, 2))) static void note(const char *format, ...) {
    char line[2048];
    va_list more;
    va_start(more, format);
    int n = vsnprintf(line, sizeof line, format, more);
    va_end(more);
    if (n < 0) return;
    if (n >= (int)sizeof line) n = sizeof line - 1;
    const int file = open("/tmp/dji.log", O_WRONLY | O_CREAT | O_APPEND | O_CLOEXEC, 0644);
    if (file < 0) return;
    if (write(file, line, (size_t)n) < 0) { /* a log that cannot be written has nowhere to say so */
    }
    close(file);
}
