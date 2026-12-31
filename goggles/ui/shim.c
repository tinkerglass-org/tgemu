/* SPDX-License-Identifier: AGPL-3.0-or-later */
/* Under every program of the rig (/etc/ld.so.preload in its root): the few devices that a PC cannot give without being root of the real machine.
 *
 *   /dev/input/event*, /dev/uinput, /dev/stick   sockets to the input server (evdev.h), which acts like evdev and uinput
 *   the kernel's boot id                         that of this boot of the rig
 *   SELinux domains                              can be asked for, and change nothing
 *   sync(), syncfs() and a remount to read-only  told to the flash (goggles/flash.c), which a FUSE file system does not hear of
 *   a handler for crashes under everybody's      as bionic's linker gives every program: it ends the process, also after a raise()
 *   the wall clock                               shifted by what the goggles' own clock was set to
 *
 * Mods call the kernel through syscall() too, past every hook of open(): that one is here as well.
 */
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/mount.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <sys/sysmacros.h>
#include <sys/time.h>
#include <sys/un.h>
#include <time.h>
#include <unistd.h>

#include "evdev.h"

#define EXPORT __attribute__((visibility("default")))
static int evdev_is(const char *path) {
    return path && !strncmp(path, "/dev/", 5) &&
           (!strncmp(path, "/dev/input/event", 16) || !strcmp(path, "/dev/uinput") || !strcmp(path, "/dev/stick"));
}

static int do_open(int dir, const char *path, int flags, int mode) {
    if (evdev_is(path)) return evdev_open(path, flags);
    if (path && path[0] == '/') {
        if (!strcmp(path, "/proc/sys/kernel/random/boot_id")) path = "/dev/boot_id";
        if (!strncmp(path, "/proc/self/attr/", 16)) path = !strcmp(path + 16, "exec") ? "/dev/null" : "/dev/domain";
    }
    return (int)K(SYS_openat, dir, path, flags, mode);
}

#define MODE(flags)                                                                                                                        \
    int mode = 0;                                                                                                                          \
    if ((flags) & (O_CREAT | (O_TMPFILE & ~O_DIRECTORY))) {                                                                                \
        va_list ap;                                                                                                                        \
        va_start(ap, flags);                                                                                                               \
        mode = va_arg(ap, int);                                                                                                            \
        va_end(ap);                                                                                                                        \
    }
EXPORT int open(const char *path, int flags, ...) { MODE(flags) return do_open(AT_FDCWD, path, flags, mode); }
EXPORT int open64(const char *path, int flags, ...) { MODE(flags) return do_open(AT_FDCWD, path, flags, mode); }
EXPORT int openat(int dir, const char *path, int flags, ...) { MODE(flags) return do_open(dir, path, flags, mode); }
EXPORT int openat64(int dir, const char *path, int flags, ...) { MODE(flags) return do_open(dir, path, flags, mode); }
EXPORT int __open_2(const char *path, int flags) { return do_open(AT_FDCWD, path, flags, 0); }
EXPORT int __open64_2(const char *path, int flags) { return do_open(AT_FDCWD, path, flags, 0); }

EXPORT int close(int fd) {
    evdev_close(fd);
    return (int)K(SYS_close, fd, 0, 0, 0);
}

static int do_ioctl(int fd, unsigned long request, long arg) {
    int out;
    return evdev_ioctl(fd, request, (void *)arg, &out) ? out : (int)K(SYS_ioctl, fd, request, arg, 0);
}
EXPORT int ioctl(int fd, unsigned long request, ...) {
    va_list ap;
    va_start(ap, request);
    const long arg = va_arg(ap, long);
    va_end(ap);
    return do_ioctl(fd, request, arg);
}

EXPORT int fstat(int fd, struct stat *st) {
    const int r = (int)K(SYS_fstat, fd, st, 0, 0);
    if (!r) evdev_stat(fd, st);
    return r;
}
EXPORT int fstat64(int fd, struct stat64 *st) { return fstat(fd, (struct stat *)st); }

EXPORT long syscall(long n, ...) {
    va_list ap;
    va_start(ap, n);
    const long a = va_arg(ap, long), b = va_arg(ap, long), c = va_arg(ap, long), d = va_arg(ap, long), e = va_arg(ap, long),
               f = va_arg(ap, long);
    va_end(ap);
    if (n == SYS_openat) return do_open((int)a, (const char *)b, (int)c, (int)d);
    if (n == SYS_ioctl) return do_ioctl((int)a, (unsigned long)b, c);
    if (n == SYS_close) return close((int)a);
    return kernel(n, a, b, c, d, e, f);
}

/* ---- crashes ---- */
static void die(int sig) {
    signal(sig, SIG_DFL);
    raise(sig);
}
__attribute__((constructor(101))) static void bionic(void) {
    static const int sigs[] = { SIGSEGV, SIGBUS, SIGILL, SIGFPE, SIGABRT };
    for (size_t i = 0; i < sizeof sigs / sizeof *sigs; i++) {
        struct sigaction had;
        if (!sigaction(sigs[i], NULL, &had) && had.sa_handler == SIG_DFL) signal(sigs[i], die);
    }
}

/* ---- the goggles' flash ---- */
#define TELL(call, where) K(call, where, "user.sync", NULL, 0)
EXPORT void sync(void) {
    TELL(SYS_getxattr, "/vendor");
    TELL(SYS_getxattr, "/data");
    TELL(SYS_getxattr, "/cache");
}
EXPORT int syncfs(int fd) {
    TELL(SYS_fgetxattr, fd);
    return (int)K(SYS_syncfs, fd, 0, 0, 0);
}
EXPORT int mount(const char *source, const char *target, const char *kind, unsigned long flags, const void *data) {
    if ((flags & (MS_REMOUNT | MS_RDONLY)) == (MS_REMOUNT | MS_RDONLY)) TELL(SYS_getxattr, target);
    return (int)kernel(SYS_mount, (long)source, (long)target, (long)kind, (long)flags, (long)data, 0);
}

/* ---- the goggles' clock ---- */
static int64_t shift_ns(void) {
    static const int64_t *map;
    static int tried;
    if (!tried) {
        const int fd = (int)K(SYS_openat, AT_FDCWD, RIG_CLOCK, O_RDONLY | O_CLOEXEC, 0);
        void *m = fd < 0 ? MAP_FAILED : mmap(NULL, sizeof *map, PROT_READ, MAP_SHARED, fd, 0);
        if (fd >= 0) K(SYS_close, fd, 0, 0, 0);
        if (m != MAP_FAILED) map = m;
        tried = 1;
    }
    return map ? __atomic_load_n(map, __ATOMIC_RELAXED) : 0;
}

EXPORT int clock_gettime(clockid_t id, struct timespec *t) {
    static int (*real)(clockid_t, struct timespec *);
    if (!real) *(void **)&real = dlsym(RTLD_NEXT, "clock_gettime");
    const int r = real(id, t);
    if (r || (id != CLOCK_REALTIME && id != CLOCK_REALTIME_COARSE)) return r;
    const int64_t shift = shift_ns();
    if (!shift) return 0;
    const int64_t ns = (int64_t)t->tv_sec * 1000000000 + t->tv_nsec + shift;
    t->tv_sec = ns / 1000000000;
    t->tv_nsec = ns % 1000000000;
    return 0;
}
EXPORT time_t time(time_t *out) {
    struct timespec t;
    clock_gettime(CLOCK_REALTIME, &t);
    if (out) *out = t.tv_sec;
    return t.tv_sec;
}
EXPORT int gettimeofday(struct timeval *out, void *zone) {
    (void)zone;
    struct timespec t;
    clock_gettime(CLOCK_REALTIME, &t);
    out->tv_sec = t.tv_sec;
    out->tv_usec = t.tv_nsec / 1000;
    return 0;
}
