/* SPDX-License-Identifier: AGPL-3.0-or-later */
/* A /dev/binder that is a plain file: answer ProcessState's version handshake so
 * libbinder finishes init, and fail every transaction at once instead of
 * waiting for a servicemanager that is not there. */
#include "shim.h"
#include <dlfcn.h>
#include <errno.h>
#include <stdarg.h>
#include <stdint.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/syscall.h>
#include <unistd.h>

#define BINDER_WRITE_READ      0xc0306201u
#define BINDER_SET_MAX_THREADS 0x40046205u
#define BINDER_VERSION         0xc0046209u

struct binder_write_read {
    intptr_t write_size;
    intptr_t write_consumed;
    uintptr_t write_buffer;
    intptr_t read_size;
    intptr_t read_consumed;
    uintptr_t read_buffer;
};

struct binder_version {
    int32_t protocol_version;
};

static int (*real_ioctl)(int, int, void *);

/* 1: it was one of ours, with the answer in *out */
static int answered(int fd, int req, void *arg, int *out) {
    static int (*evdev_ioctl)(int, int, void *, int *);
    if (!evdev_ioctl) evdev_ioctl = dlsym(RTLD_DEFAULT, "tgemu_evdev_ioctl");
    if (evdev_ioctl && evdev_ioctl(fd, req, arg, out)) return 1;
    *out = 0;
    if ((uint32_t)req == BINDER_VERSION) {
        if (arg) ((struct binder_version *)arg)->protocol_version = 8;
        return 1;
    }
    if ((uint32_t)req == BINDER_SET_MAX_THREADS) return 1;
    if (((uint32_t)req & 0xff00u) != 0x6200u) return 0;
    if ((uint32_t)req == BINDER_WRITE_READ) {
        struct binder_write_read *w = arg;
        w->write_consumed = w->write_size;
        w->read_consumed = 0;
    }
    errno = EINVAL;
    *out = -1;
    return 1;
}

EXPORT int ioctl(int fd, int req, ...) {
    va_list ap;
    va_start(ap, req);
    void *arg = va_arg(ap, void *);
    va_end(ap);
    int out;
    if (answered(fd, req, arg, &out)) return out;
    if (!real_ioctl) real_ioctl = dlsym(RTLD_NEXT, "ioctl");
    if (!real_ioctl) {
        errno = ENOSYS;
        return -1;
    }
    return real_ioctl(fd, req, arg);
}

/* TinkerGlass core.display exports ioctl() and calls syscall(__NR_ioctl)
 * directly, skipping our libc ioctl interposition; answer binder ioctls here
 * too, and leave every other syscall alone. */
static long (*g_real_syscall)(long, long, long, long, long, long, long);

EXPORT long syscall(long number, ...) {
    va_list ap;
    va_start(ap, number);
    long a1 = va_arg(ap, long), a2 = va_arg(ap, long), a3 = va_arg(ap, long);
    long a4 = va_arg(ap, long), a5 = va_arg(ap, long), a6 = va_arg(ap, long);
    va_end(ap);
    if (!g_real_syscall) g_real_syscall = (long (*)(long, long, long, long, long, long, long))dlsym(RTLD_NEXT, "syscall");
    if (number == SYS_openat) {
        const char *path = (const char *)a2;
        if (path && strncmp(path, "/dev/input/event", 16) == 0) {
            static int (*ev_open)(const char *);
            if (!ev_open) ev_open = dlsym(RTLD_DEFAULT, "tgemu_evdev_open_path");
            if (ev_open) {
                int r = ev_open(path);
                if (r >= 0) return r;
            }
        }
    }
    if (number == SYS_ioctl) {
        int out;
        if (answered((int)a1, (int)a2, (void *)a3, &out)) return out;
    }
    if (!g_real_syscall) {
        errno = ENOSYS;
        return -1;
    }
    return g_real_syscall(number, a1, a2, a3, a4, a5, a6);
}
