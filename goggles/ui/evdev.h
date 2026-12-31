/* SPDX-License-Identifier: AGPL-3.0-or-later */
/* An input device as a program has it here: a socket to goggles/inputs.py, which keeps the readers, the grabs and the keys that are
 * down. Part of the rig's shim (shim.c) and of that for DJI's UI (dji/shim/input.c). */
#ifndef TGEMU_EVDEV_H
#define TGEMU_EVDEV_H
#include <errno.h>
#include <fcntl.h>
#include <linux/input.h>
#include <stdint.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <sys/sysmacros.h>
#include <sys/un.h>
#include <unistd.h>

#include "rig.h"

#define FDS 1024
enum { NOT_OURS = 0, UINPUT = 1, STICK = 2, EVENT = 3 }; /* EVENT + n */
static unsigned char what[FDS];
static int32_t ticket[FDS]; /* the server's name for what is open */

/* Past every hook of open(), ioctl() and syscall(), ours too. */
static long kernel(long n, long a, long b, long c, long d, long e, long f) {
    long r;
#if defined __x86_64__
    register long r10 __asm__("r10") = d;
    register long r8 __asm__("r8") = e;
    register long r9 __asm__("r9") = f;
    __asm__ volatile("syscall" : "=a"(r) : "a"(n), "D"(a), "S"(b), "d"(c), "r"(r10), "r"(r8), "r"(r9) : "rcx", "r11", "memory");
#elif defined __aarch64__
    register long x8 __asm__("x8") = n;
    register long x0 __asm__("x0") = a;
    register long x1 __asm__("x1") = b;
    register long x2 __asm__("x2") = c;
    register long x3 __asm__("x3") = d;
    register long x4 __asm__("x4") = e;
    register long x5 __asm__("x5") = f;
    __asm__ volatile("svc #0" : "+r"(x0) : "r"(x8), "r"(x1), "r"(x2), "r"(x3), "r"(x4), "r"(x5) : "memory");
    r = x0;
#endif
    if (r < 0 && r > -4096) {
        errno = (int)-r;
        return -1;
    }
    return r;
}
#define K(n, a, b, c, d) kernel(n, (long)(a), (long)(b), (long)(c), (long)(d), 0, 0)

/* A connection whose first line is `type code value`, and the server's answer to it. */
static int evdev_say(int type, int code, int value, int cloexec, int32_t *answer) {
    const struct sockaddr_un a = { .sun_family = AF_UNIX, .sun_path = RIG_INPUT_SOCKET };
    const struct input_event line = { .type = (unsigned short)type, .code = (unsigned short)code, .value = value };
    const int fd = (int)K(SYS_socket, AF_UNIX, SOCK_STREAM | (cloexec ? SOCK_CLOEXEC : 0), 0, 0);
    if (fd < 0) return -1;
    if (fd < FDS && K(SYS_connect, fd, &a, sizeof a, 0) >= 0 && K(SYS_write, fd, &line, sizeof line, 0) == sizeof line &&
        K(SYS_read, fd, answer, sizeof *answer, 0) == sizeof *answer)
        return fd;
    K(SYS_close, fd, 0, 0, 0);
    errno = ENODEV;
    return -1;
}

static int evdev_open(const char *path, int flags) {
    int kind = !strcmp(path, "/dev/uinput") ? UINPUT : STICK;
    if (!strncmp(path, "/dev/input/event", 16)) {
        if (K(SYS_faccessat, AT_FDCWD, path, F_OK, 0) < 0) return -1;
        kind = EVENT + (path[16] - '0') * (path[17] ? 10 : 0) + (path[17] ? path[17] : path[16]) - '0';
    }
    int32_t mine;
    /* once it has answered, no event is missed */
    const int fd = evdev_say(RIG_HELLO, kind, (flags & O_ACCMODE) != O_WRONLY, flags & O_CLOEXEC, &mine);
    if (fd < 0) return -1;
    if (flags & O_NONBLOCK) K(SYS_fcntl, fd, F_SETFL, O_RDWR | O_NONBLOCK, 0);
    what[fd] = (unsigned char)kind, ticket[fd] = mine;
    return fd;
}

static void evdev_close(int fd) {
    if (fd >= 0 && fd < FDS) what[fd] = NOT_OURS;
}

static const char *evdev_state(void) { /* RIG_NAME bytes of name, then the keys that are down, for each event device */
    static const char *map;
    if (map) return map;
    const int fd = (int)K(SYS_openat, AT_FDCWD, RIG_INPUT_STATE, O_RDONLY | O_CLOEXEC, 0);
    void *m = fd < 0 ? MAP_FAILED : mmap(NULL, RIG_STATE * RIG_DEVICES, PROT_READ, MAP_SHARED, fd, 0);
    if (fd >= 0) K(SYS_close, fd, 0, 0, 0);
    return map = m == MAP_FAILED ? NULL : m;
}

static int evdev_grab(int fd, int on) {
    int32_t why = ENODEV;
    const int asked = evdev_say(RIG_GRAB, on, ticket[fd], 1, &why);
    if (asked >= 0) K(SYS_close, asked, 0, 0, 0);
    if (!why) return 0;
    errno = why;
    return -1;
}

/* 1: it was for one of ours, with the answer in *out. */
static int evdev_ioctl(int fd, unsigned long request, void *arg, int *out) {
    const unsigned r = (unsigned)request;
    if (fd < 0 || fd >= FDS || what[fd] < EVENT || _IOC_TYPE(r) != 'E') return 0;
    const char *state = evdev_state();
    size_t n = _IOC_SIZE(r);
    *out = 0;
    if (!state) {
        errno = ENODEV;
        *out = -1;
        return 1;
    }
    state += (what[fd] - EVENT) * RIG_STATE;
    if (r == EVIOCGRAB) {
        *out = evdev_grab(fd, arg != NULL);
    } else if (_IOC_NR(r) == _IOC_NR(EVIOCGNAME(0))) {
        if (n > strlen(state) + 1) n = strlen(state) + 1;
        memcpy(arg, state, n);
        *out = (int)n;
    } else if (_IOC_NR(r) == _IOC_NR(EVIOCGKEY(0))) {
        /* the kernel drops the key events that wait in this one's queue: the state has them. First, so that none gets lost between */
        struct input_event waits;
        while (K(SYS_recvfrom, fd, &waits, sizeof waits, MSG_DONTWAIT) == sizeof waits) {}
        if (n > RIG_STATE - RIG_NAME) n = RIG_STATE - RIG_NAME;
        memcpy(arg, state + RIG_NAME, n);
        *out = (int)n;
    } else if (_IOC_NR(r) == _IOC_NR(EVIOCGVERSION)) {
        *(int *)arg = EV_VERSION;
    } else {
        memset(arg, 0, n);
    }
    return 1;
}

static void evdev_stat(int fd, struct stat *st) {
    if (fd < 0 || fd >= FDS || !what[fd]) return;
    st->st_mode = S_IFCHR | 0660;
    st->st_rdev = what[fd] == UINPUT ? makedev(10, 223) : what[fd] == STICK ? makedev(10, 1) : makedev(13, 64 + what[fd] - EVENT);
}
#endif
