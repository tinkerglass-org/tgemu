/* SPDX-License-Identifier: AGPL-3.0-or-later */
/* The buttons, the touch pad and the wear sensor for DJI's UI and for TinkerGlass's programs: goggles/ui/evdev.h behind the calls that
 * open and ask an input device. An app gets this library too, although it is started without the UI's: what it takes with EVIOCGRAB has to stay away
 * from the UI, as on the goggles. */
#define _GNU_SOURCE
#include "../../goggles/ui/evdev.h"
#include "shim.h"
#include <dlfcn.h>
#include <stdarg.h>
#include <stdlib.h>

#define SENSOR     "/dev/apm16d24-dev"
#define SENSOR_GET 0xc0044122u
#define ALONE      "LD_PRELOAD=/shims/lib/loader.so/input.so"

/* Not /dev/uinput: the UI's own devices are there from the start. */
static int is_event(const char *path) { return path && !strncmp(path, "/dev/input/event", 16); }

#define MODE(flags)                                                                                                                        \
    int mode = 0;                                                                                                                          \
    if ((flags) & O_CREAT) {                                                                                                               \
        va_list ap;                                                                                                                        \
        va_start(ap, flags);                                                                                                               \
        mode = va_arg(ap, int);                                                                                                            \
        va_end(ap);                                                                                                                        \
    }

/* By the kernel's own calls: between fork() and exec() a program comes through here too, and dlsym() would wait there for ever, for a
 * lock that a thread of its parent had. */
static int do_open(int dir, const char *path, int flags, int mode) {
    if (is_event(path)) return evdev_open(path, flags);
    if (path && !strcmp(path, SENSOR)) path = "/tmp/wear";
    /* a session that `tg start` starts asks for the UI's SELinux domain: it gets it, and nothing changes */
    if (path && !strncmp(path, "/proc/self/attr/", 16)) path = !strcmp(path + 16, "exec") ? "/dev/null" : "/shims/domain";
    return (int)K(SYS_openat, dir, path, flags, mode);
}
EXPORT int openat(int dir, const char *path, int flags, ...) { MODE(flags) return do_open(dir, path, flags, mode); }
EXPORT int open(const char *path, int flags, ...) { MODE(flags) return do_open(AT_FDCWD, path, flags, mode); }
EXPORT int __open_2(const char *path, int flags) { return do_open(AT_FDCWD, path, flags, 0); }
EXPORT int __openat_2(int dir, const char *path, int flags) { return do_open(dir, path, flags, 0); }

EXPORT int close(int fd) {
    evdev_close(fd);
    return (int)K(SYS_close, fd, 0, 0, 0);
}

EXPORT int fstat(int fd, struct stat *st) {
    const int r = (int)K(SYS_fstat, fd, st, 0, 0);
    if (!r) evdev_stat(fd, st);
    return r;
}

/* The wear sensor's value, from /tmp/wear: a number that grows as the face comes near. What a real one says was not measured. */
static int sensor(int fd, unsigned request, void *arg) {
    char said[16] = "";
    if (request != SENSOR_GET) return 0;
    if (K(SYS_pread64, fd, said, sizeof said - 1, 0) < 0) return 0;
    *(uint32_t *)arg = (uint32_t)atoi(said);
    return 1;
}

static int (*next_ioctl)(int, int, ...); /* binder.c's */
static long (*next_syscall)(long, ...);
__attribute__((constructor)) static void look_up(void) {
    next_ioctl = (int (*)(int, int, ...))dlsym(RTLD_NEXT, "ioctl");
    next_syscall = (long (*)(long, ...))dlsym(RTLD_NEXT, "syscall");
}

EXPORT int ioctl(int fd, int request, ...) {
    va_list ap;
    va_start(ap, request);
    void *arg = va_arg(ap, void *);
    va_end(ap);
    int out;
    if (evdev_ioctl(fd, (unsigned)request, arg, &out)) return out;
    if (sensor(fd, (unsigned)request, arg)) return 0;
    if (!next_ioctl) look_up();
    return next_ioctl(fd, request, arg);
}

/* TinkerGlass's modules lie before this library, and those that hook these calls too go on with syscall(). */
EXPORT long syscall(long number, ...) {
    va_list ap;
    va_start(ap, number);
    const long a = va_arg(ap, long), b = va_arg(ap, long), c = va_arg(ap, long), d = va_arg(ap, long), e = va_arg(ap, long),
               f = va_arg(ap, long);
    va_end(ap);
    int out;
    if (number == SYS_openat) return do_open((int)a, (const char *)b, (int)c, (int)d);
    if (number == SYS_ioctl && evdev_ioctl((int)a, (unsigned long)b, (void *)c, &out)) return out;
    if (number == SYS_ioctl && sensor((int)a, (unsigned)b, (void *)c)) return 0;
    if (number == SYS_close) {
        evdev_close((int)a);
        return K(SYS_close, a, 0, 0, 0);
    }
    if (!next_syscall) look_up();
    return next_syscall(number, a, b, c, d, e, f);
}

/* core.menu starts an app without LD_PRELOAD. */
EXPORT int execve(const char *path, char *const argv[], char *const envp[]) {
    size_t n = 0;
    int has = !strstr(path, "/tinkerglass/");
    for (; envp && envp[n]; n++) has |= !strncmp(envp[n], ALONE, sizeof "LD_PRELOAD");
    if (has || n > 500) return (int)K(SYS_execve, path, argv, envp, 0);
    char *more[n + 2];
    memcpy(more, envp, n * sizeof *more);
    more[n] = ALONE, more[n + 1] = NULL;
    return (int)K(SYS_execve, path, argv, more, 0);
}
