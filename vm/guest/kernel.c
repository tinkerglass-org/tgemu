/* SPDX-License-Identifier: AGPL-3.0-or-later */
/* What DJI's programs ask of their kernel and Google's does not give, in LD_PRELOAD of all of them: System V shared memory, through
 * which the services talk, as files in /dev/sysv; the right to read the processor's physical counter; and the file that tells a normal
 * start from one by the charger; and for tgd the memory of DJI's kernel (vm/guest/first.c). */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <signal.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ipc.h>
#include <sys/mman.h>
#include <sys/shm.h>
#include <sys/stat.h>
#include <ucontext.h>
#include <unistd.h>

#define EXPORT   __attribute__((visibility("default")))
#define MAPS     64
#define NAME     40
#define SHM_STAT 13
#define SHM_ANY  15

static struct {
    void *at;
    size_t size;
} maps[MAPS];
static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
static int mine = -1; /* the segment that this process made: nobody is attached to it yet */

static void name_of(char *name, int id) { snprintf(name, NAME, "/dev/sysv/%08x", (unsigned)id); }

EXPORT int shmget(key_t key, size_t size, int flags) {
    char name[NAME];
    struct stat is;
    const int id = key == IPC_PRIVATE ? (getpid() << 8 | 1) & 0x7fffffff : key & 0x7fffffff;
    name_of(name, id);
    const int fd = open(name, O_RDWR | O_CLOEXEC | (flags & IPC_CREAT ? O_CREAT : 0) | (flags & IPC_EXCL ? O_EXCL : 0), 0666);
    if (fd < 0) return -1;
    int bad = fstat(fd, &is);
    if (!bad && (size_t)is.st_size < size) {
        if (is.st_size) {
            errno = EINVAL;
            bad = -1;
        } else {
            bad = ftruncate(fd, (off_t)size);
            mine = id;
        }
    }
    const int why = errno;
    close(fd);
    errno = why;
    return bad ? -1 : id;
}

EXPORT void *shmat(int id, const void *at, int flags) {
    char name[NAME];
    struct stat is;
    name_of(name, id);
    const int only_read = flags & SHM_RDONLY, fd = open(name, (only_read ? O_RDONLY : O_RDWR) | O_CLOEXEC);
    if (fd < 0 || fstat(fd, &is)) {
        if (fd >= 0) close(fd);
        errno = EINVAL;
        return (void *)-1;
    }
    const int rights = only_read ? PROT_READ : PROT_READ | PROT_WRITE;
    void *map = mmap((void *)at, (size_t)is.st_size, rights, MAP_SHARED | (at ? MAP_FIXED : 0), fd, 0);
    close(fd);
    if (map == MAP_FAILED) return map;
    pthread_mutex_lock(&lock);
    for (int i = 0; i < MAPS; i++)
        if (!maps[i].at) {
            maps[i].at = map;
            maps[i].size = (size_t)is.st_size;
            break;
        }
    pthread_mutex_unlock(&lock);
    return map;
}

EXPORT int shmdt(const void *at) {
    int done = -1;
    pthread_mutex_lock(&lock);
    for (int i = 0; at && done && i < MAPS; i++)
        if (maps[i].at == at) {
            done = munmap(maps[i].at, maps[i].size);
            maps[i].at = NULL;
        }
    pthread_mutex_unlock(&lock);
    if (done) errno = EINVAL;
    return done;
}

EXPORT int shmctl(int id, int what, struct shmid_ds *about) {
    char name[NAME];
    struct stat is;
    name_of(name, id);
    if (what == IPC_RMID) return unlink(name);
    if (stat(name, &is)) {
        errno = EINVAL;
        return -1;
    }
    if ((what == IPC_STAT || what == SHM_STAT || what == SHM_ANY) && about) {
        memset(about, 0, sizeof *about);
        about->shm_segsz = (size_t)is.st_size;
        about->shm_nattch = id != mine;
    }
    return 0;
}

static const char *instead(const char *path) {
    if (!path) return path;
    if (!strcmp(path, "/sys/devices/platform/soc/soc:bootmode/bootmode")) return "/tgemu/bootmode";
    if (!strcmp(path, "/dev/mem")) {
        const char *name = strrchr(getprogname(), '/'); /* Android 9 gives the whole path */
        if (name && !strcmp(name, "/tgd")) return "/dev/tgemu_mem";
    }
    return path;
}

EXPORT int open(const char *path, int flags, ...) {
    va_list more;
    va_start(more, flags);
    const mode_t mode = flags & (O_CREAT | O_TMPFILE) ? (mode_t)va_arg(more, int) : 0;
    va_end(more);
    return openat(AT_FDCWD, instead(path), flags, mode);
}

EXPORT int __open_2(const char *path, int flags) { return openat(AT_FDCWD, instead(path), flags, 0); }

/* `mrs xN, cntpct_el0` is an illegal instruction for a program here. Without a hypervisor the virtual counter has the same value, so the
 * first time that one is met it becomes `mrs xN, cntvct_el0` in the memory of the program: a signal each time took most of the VM. */
static struct sigaction theirs; /* what the program itself wants to happen at an illegal instruction */
static int (*set)(int, const struct sigaction *, struct sigaction *);

static void illegal(int number, siginfo_t *info, void *context) {
    mcontext_t *at = &((ucontext_t *)context)->uc_mcontext;
    const uint32_t word = *(const uint32_t *)(uintptr_t)at->pc;
    (void)number;
    (void)info;
    if ((word & ~31u) == 0xd53be040) return; /* another thread met it at the same time and was faster */
    if ((word & ~31u) != 0xd53be020) {
        set(SIGILL, &theirs, NULL); /* the instruction runs again */
        return;
    }
    const uint32_t readable = 0xd53be040 | (word & 31);
    const int why = errno, memory = open("/proc/self/mem", O_WRONLY | O_CLOEXEC); /* writes where the program itself may not */
    const int done = memory >= 0 && pwrite(memory, &readable, sizeof readable, (off_t)at->pc) == sizeof readable;
    if (memory >= 0) close(memory);
    errno = why;
    if (done) return; /* the instruction runs again */
    uint64_t now;
    __asm__ volatile("isb\n mrs %0, cntvct_el0" : "=r"(now));
    if ((word & 31) != 31) at->regs[word & 31] = now;
    at->pc += 4;
}

__attribute__((constructor)) static void counter(void) {
    const struct sigaction ours = { .sa_sigaction = illegal, .sa_flags = SA_SIGINFO | SA_ONSTACK | SA_RESTART };
    set = (int (*)(int, const struct sigaction *, struct sigaction *))dlsym(RTLD_NEXT, "sigaction");
    if (set) set(SIGILL, &ours, &theirs);
}

EXPORT int sigaction(int number, const struct sigaction *new, struct sigaction *old) {
    if (!set) counter();
    if (!set) return -1;
    if (number != SIGILL) return set(number, new, old);
    const struct sigaction was = theirs;
    if (new) theirs = *new;
    if (old) *old = was;
    return 0;
}

EXPORT sighandler_t signal(int number, sighandler_t handler) {
    struct sigaction is = { .sa_handler = handler, .sa_flags = SA_RESTART };
    return sigaction(number, &is, &is) ? SIG_ERR : is.sa_handler;
}
