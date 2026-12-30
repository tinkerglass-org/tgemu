/* SPDX-License-Identifier: AGPL-3.0-or-later */
/* SELinux labels for the sandbox: security.selinux xattr writes succeed and
 * read back what was written, in a small side file, so tgd's tree checks and
 * install labels behave as on a permissive-labelled unit. */
#define _GNU_SOURCE
#include "shim.h"
#include <dlfcn.h>
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define STORE "/tmp/selinux"

static int is_selinux(const char *name) { return name && !strcmp(name, "security.selinux"); }

EXPORT int lsetxattr(const char *path, const char *name, const void *value, size_t size, int flags) {
    if (!is_selinux(name)) {
        static int (*real)(const char *, const char *, const void *, size_t, int);
        if (!real) real = dlsym(RTLD_NEXT, "lsetxattr");
        return real ? real(path, name, value, size, flags) : -1;
    }
    if (!path || !value) return -1;
    char label[256];
    size_t n = size;
    if (n && ((const char *)value)[n - 1] == 0) n--;
    if (n >= sizeof(label)) n = sizeof(label) - 1;
    memcpy(label, value, n);
    label[n] = 0;
    FILE *f = fopen(STORE, "a");
    if (!f) return -1;
    fprintf(f, "%s\t%s\n", path, label);
    fclose(f);
    return 0;
}

EXPORT ssize_t lgetxattr(const char *path, const char *name, void *value, size_t size) {
    if (!is_selinux(name)) {
        static ssize_t (*real)(const char *, const char *, void *, size_t);
        if (!real) real = dlsym(RTLD_NEXT, "lgetxattr");
        return real ? real(path, name, value, size) : -1;
    }
    if (!path) {
        errno = EINVAL;
        return -1;
    }
    FILE *f = fopen(STORE, "r");
    if (!f) {
        errno = ENODATA;
        return -1;
    }
    char line[600], found[260] = "";
    while (fgets(line, sizeof line, f)) {
        char *tab = strchr(line, '\t');
        if (!tab) continue;
        *tab++ = 0;
        if (strcmp(line, path)) continue;
        tab[strcspn(tab, "\r\n")] = 0;
        snprintf(found, sizeof found, "%s", tab);
    }
    fclose(f);
    if (!found[0]) {
        errno = ENODATA;
        return -1;
    }
    size_t n = strlen(found);
    if (size) {
        if (n >= size) {
            errno = ERANGE;
            return -1;
        }
        memcpy(value, found, n);
        ((char *)value)[n] = 0;
    }
    return (ssize_t)n;
}

EXPORT int setxattr(const char *path, const char *name, const void *value, size_t size, int flags) {
    if (is_selinux(name)) return lsetxattr(path, name, value, size, flags);
    static int (*real)(const char *, const char *, const void *, size_t, int);
    if (!real) real = dlsym(RTLD_NEXT, "setxattr");
    return real ? real(path, name, value, size, flags) : -1;
}

EXPORT ssize_t getxattr(const char *path, const char *name, void *value, size_t size) {
    if (is_selinux(name)) return lgetxattr(path, name, value, size);
    static ssize_t (*real)(const char *, const char *, void *, size_t);
    if (!real) real = dlsym(RTLD_NEXT, "getxattr");
    return real ? real(path, name, value, size) : -1;
}
