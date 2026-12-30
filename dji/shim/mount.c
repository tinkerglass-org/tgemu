/* SPDX-License-Identifier: AGPL-3.0-or-later */
/* The sandbox cannot remount /vendor (no CAP_SYS_ADMIN in the user
 * namespace); remember the read-only state in a side file for tgd's
 * plat_remount/plat_is_ro while /vendor stays writable for the install. */
#define _GNU_SOURCE
#include "shim.h"
#include <dlfcn.h>
#include <fcntl.h>
#include <stdarg.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mount.h>
#include <sys/statvfs.h>
#include <unistd.h>

#define MARKER "/tmp/vendor_ro"

EXPORT int mount(const char *source, const char *target, const char *fstype, unsigned long flags, const void *data) {
    if (target && !strcmp(target, "/vendor") && (flags & MS_REMOUNT)) {
        if (flags & MS_RDONLY) {
            int fd = open(MARKER, O_WRONLY | O_CREAT | O_TRUNC, 0644);
            if (fd >= 0) close(fd);
        } else {
            unlink(MARKER);
        }
        return 0;
    }
    static int (*real)(const char *, const char *, const char *, unsigned long, const void *);
    if (!real) real = dlsym(RTLD_NEXT, "mount");
    return real ? real(source, target, fstype, flags, data) : -1;
}

EXPORT int statvfs(const char *path, struct statvfs *buf) {
    static int (*real)(const char *, struct statvfs *);
    if (!real) real = dlsym(RTLD_NEXT, "statvfs");
    int r = real ? real(path, buf) : -1;
    if (r == 0 && buf && path && !strcmp(path, "/vendor")) {
        if (access(MARKER, F_OK) == 0) buf->f_flag |= ST_RDONLY;
        else buf->f_flag &= ~(unsigned long)ST_RDONLY;
    }
    return r;
}
