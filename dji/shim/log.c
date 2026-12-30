/* SPDX-License-Identifier: AGPL-3.0-or-later */
/* Android's log calls into one file: there is no logd. */
#include "shim.h"
#include <stdlib.h>

static void emit(int prio, const char *tag, const char *format, va_list more) {
    char line[1800];
    vsnprintf(line, sizeof line, format, more);
    note("%d/%s: %s\n", prio, tag ? tag : "", line);
}

EXPORT int __android_log_write(int prio, const char *tag, const char *text) {
    note("%d/%s: %s\n", prio, tag ? tag : "", text ? text : "");
    return 1;
}
EXPORT int __android_log_print(int prio, const char *tag, const char *format, ...) {
    va_list more;
    va_start(more, format);
    emit(prio, tag, format, more);
    va_end(more);
    return 0;
}
EXPORT int __android_log_vprint(int prio, const char *tag, const char *format, va_list more) {
    emit(prio, tag, format, more);
    return 0;
}
EXPORT int __android_log_buf_write(int buf, int prio, const char *tag, const char *text) {
    (void)buf;
    return __android_log_write(prio, tag, text);
}
EXPORT int __android_log_buf_print(int buf, int prio, const char *tag, const char *format, ...) {
    (void)buf;
    va_list more;
    va_start(more, format);
    emit(prio, tag, format, more);
    va_end(more);
    return 0;
}
EXPORT void __android_log_assert(const char *cond, const char *tag, const char *format, ...) {
    va_list more;
    va_start(more, format);
    emit(7, tag, format, more);
    va_end(more);
    note("7/%s: failed: %s\n", tag ? tag : "", cond ? cond : "");
    _exit(127);
}
