/* SPDX-License-Identifier: AGPL-3.0-or-later */
/* Fake /dev/input/eventN for EW's InputAgent: a pipe per open and its name.
 * A thread reads 24-byte input_event records from
 * /tmp/keys.fifo and writes them to the matching event's pipes. */
#define _GNU_SOURCE
#include "shim.h"
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <sys/sysmacros.h>
#include <unistd.h>

#define MAX_DEV       4
#define MAX_OPEN      64
#define EVIOCGNAME_80 0x804f4506

struct ev {
    int read_fd;
    int write_fd;
    unsigned long seq;
    int index;
};

struct route {
    uint16_t code;
    int index;
};

/* the goggles' own input devices, and which of them each key comes from (TinkerGlass's contract/device.json) */
static const char *const devname[MAX_DEV] = { "gpio_keys", "ext_touch", "ext_key", "omc_keys" };
static const struct route routes[] = { { 158, 0 }, { 28, 0 }, { 108, 3 }, { 103, 3 }, { 106, 3 }, { 105, 3 } };
static struct ev opens[MAX_OPEN];
static int nopens;
static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
static int thread_started;
static int mirror_fd[MAX_DEV];

static int (*real_open)(const char *, int, ...);
static int (*real_open_2)(const char *, int);

static int evdev_open(const char *path, int flags) {
    (void)flags;
    int idx = -1;
    if (path && sscanf(path, "/dev/input/event%d", &idx) == 1 && idx >= 0 && idx < MAX_DEV) {
        int p[2];
        if (pipe(p) != 0) return -1;
        pthread_mutex_lock(&lock);
        /* Each open gets its own pipe; close() frees the entry so a reused
         * numeric fd can never alias an old pipe. */
        if (nopens < MAX_OPEN) {
            opens[nopens++] = (struct ev){ p[0], p[1], 0, idx };
        } else {
            syscall(SYS_close, p[0]);
            syscall(SYS_close, p[1]);
            pthread_mutex_unlock(&lock);
            errno = EMFILE;
            return -1;
        }
        pthread_mutex_unlock(&lock);
        return p[0];
    }
    return -2;
}

static void start_thread(void);

EXPORT int tgemu_evdev_open_path(const char *path) {
    if (!path || strncmp(path, "/dev/input/event", 16) != 0) return -2;
    int r = evdev_open(path, O_RDONLY);
    if (r >= 0) start_thread();
    return r;
}

static void *key_thread(void *arg) {
    (void)arg;
    int fd = -1;
    while (fd < 0) {
        fd = open("/tmp/keys.fifo", O_RDONLY);
        if (fd < 0) usleep(100000);
    }
    unsigned char rec[24];
    size_t have = 0;
    for (;;) {
        ssize_t r = read(fd, rec + have, sizeof(rec) - have);
        if (r <= 0) {
            if (r == 0) {
                close(fd);
                fd = -1;
                while (fd < 0) {
                    fd = open("/tmp/keys.fifo", O_RDONLY);
                    if (fd < 0) usleep(100000);
                }
                have = 0;
            } else if (errno != EINTR) usleep(10000);
            continue;
        }
        have += (size_t)r;
        if (have < sizeof(rec)) continue;
        have = 0;
        uint16_t type, code;
        int32_t value;
        memcpy(&type, rec + 16, 2);
        memcpy(&code, rec + 18, 2);
        memcpy(&value, rec + 20, 4);
        int target = -1;
        if (type == 3 || type == 0) {
            target = 1;
        } else if (type == 1) {
            for (int i = 0; i < (int)(sizeof routes / sizeof *routes); i++)
                if (routes[i].code == code) {
                    target = routes[i].index;
                    break;
                }
        }
        if (target < 0) continue;
        int fds[MAX_OPEN];
        int nf = 0;
        pthread_mutex_lock(&lock);
        for (int i = 0; i < nopens && nf < MAX_OPEN; i++)
            if (opens[i].read_fd >= 0 && opens[i].index == target && opens[i].write_fd >= 0) fds[nf++] = opens[i].write_fd;
        pthread_mutex_unlock(&lock);
        unsigned char out[24];
        memset(out, 0, 16);
        memcpy(out + 16, &type, 2);
        memcpy(out + 18, &code, 2);
        memcpy(out + 20, &value, 4);
        for (int k = 0; k < nf; k++) {
            long w = syscall(SYS_write, fds[k], out, sizeof(out));
            if (w != (long)sizeof(out)) {
                pthread_mutex_lock(&lock);
                for (int i = 0; i < nopens; i++)
                    if (opens[i].write_fd == fds[k]) {
                        syscall(SYS_close, opens[i].write_fd);
                        opens[i].write_fd = -1;
                        opens[i].read_fd = -1;
                    }
                pthread_mutex_unlock(&lock);
            }
        }
        /* Settings reads the same fake evdev nodes in its own process; mirror
         * each record into the real FIFOs bound at /dev/input/eventN. */
        if ((type == 1 || type == 3 || type == 0) && target >= 0 && target < MAX_DEV && mirror_fd[target] >= 0)
            syscall(SYS_write, mirror_fd[target], out, sizeof(out));
    }
    return NULL;
}

static void start_thread(void) {
    if (thread_started) return;
    if (!real_open) real_open = dlsym(RTLD_NEXT, "open");
    for (int i = 0; i < MAX_DEV; i++) mirror_fd[i] = -1;
    for (int i = 0; i < MAX_DEV; i++) {
        char path[48];
        snprintf(path, sizeof path, "/dev/input/event%d", i);
        if (real_open) mirror_fd[i] = real_open(path, O_RDWR | O_NONBLOCK);
    }
    thread_started = 1;
    pthread_t t;
    if (pthread_create(&t, NULL, key_thread, NULL) == 0) pthread_detach(t);
}

static int is_ui_process(void) {
    char cmd[256];
    int fd = (int)syscall(SYS_openat, AT_FDCWD, "/proc/self/cmdline", O_RDONLY | O_CLOEXEC, 0);
    if (fd < 0) return 0;
    long r = syscall(SYS_read, fd, cmd, sizeof cmd - 1);
    syscall(SYS_close, fd);
    if (r <= 0) return 0;
    cmd[r] = 0;
    const char *base = strrchr(cmd, '/');
    base = base ? base + 1 : cmd;
    return strcmp(base, "dji_glasses") == 0;
}

__attribute__((constructor)) static void input_ctor(void) {
    if (is_ui_process()) start_thread();
}

EXPORT int __open_2(const char *path, int flags) {
    int r = evdev_open(path, flags);
    if (r >= 0) {
        start_thread();
        return r;
    }
    if (r == -2) {
        if (!real_open_2) real_open_2 = dlsym(RTLD_NEXT, "__open_2");
        if (!real_open_2) real_open_2 = dlsym(RTLD_NEXT, "open");
        if (real_open_2) return real_open_2(path, flags);
    }
    return -1;
}

EXPORT int open(const char *path, int flags, ...) {
    mode_t mode = 0;
    if (flags & O_CREAT) {
        va_list ap;
        va_start(ap, flags);
        mode = va_arg(ap, int);
        va_end(ap);
    }
    int r = evdev_open(path, flags);
    if (r >= 0) {
        start_thread();
        return r;
    }
    if (r == -2) {
        if (!real_open) real_open = dlsym(RTLD_NEXT, "open");
        if (real_open) return real_open(path, flags, mode);
    }
    return -1;
}

/* The UI closes fake evdev fds when its input agents change; free the pipe
 * pair then, so later opens can never inherit a stale numeric fd entry. */
EXPORT int close(int fd) {
    static int (*real_close)(int);
    if (!real_close) real_close = (int (*)(int))dlsym(RTLD_NEXT, "close");
    if (fd >= 0) {
        pthread_mutex_lock(&lock);
        for (int i = 0; i < nopens; i++) {
            if (opens[i].read_fd == fd) {
                if (opens[i].write_fd >= 0) syscall(SYS_close, opens[i].write_fd);
                opens[i].write_fd = -1;
                opens[i].read_fd = -1;
                break;
            }
        }
        pthread_mutex_unlock(&lock);
    }
    if (real_close) return real_close(fd);
    return (int)syscall(SYS_close, fd);
}

EXPORT int tgemu_evdev_index_of(int fd) {
    pthread_mutex_lock(&lock);
    int idx = -1;
    for (int i = 0; i < nopens; i++)
        if (opens[i].read_fd == fd && opens[i].write_fd >= 0) {
            idx = opens[i].index;
            break;
        }
    pthread_mutex_unlock(&lock);
    return idx;
}

EXPORT int fstat(int fd, struct stat *st) {
    static int (*real)(int, struct stat *);
    if (!real) real = (int (*)(int, struct stat *))dlsym(RTLD_NEXT, "fstat");
    int r = real ? real(fd, st) : -1;
    if (r == 0 && st) {
        int idx = tgemu_evdev_index_of(fd);
        if (idx >= 0) {
            st->st_mode = (st->st_mode & ~S_IFMT) | S_IFCHR;
            st->st_rdev = makedev(13, 64 + idx);
        }
    }
    return r;
}

EXPORT int tgemu_evdev_ioctl(int fd, int req, void *arg, int *ret) {
    if ((uint32_t)req != EVIOCGNAME_80) return 0;
    pthread_mutex_lock(&lock);
    int idx = -1;
    for (int i = nopens - 1; i >= 0; i--)
        if (opens[i].read_fd == fd && opens[i].write_fd >= 0) {
            idx = opens[i].index;
            break;
        }
    pthread_mutex_unlock(&lock);
    if (idx < 0) return 0;
    size_t n = strlen(devname[idx]) + 1;
    if (arg) memcpy(arg, devname[idx], n);
    *ret = (int)n;
    return 1;
}
