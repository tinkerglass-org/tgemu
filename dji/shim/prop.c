/* SPDX-License-Identifier: AGPL-3.0-or-later */
/* Android properties for DJI's programs without init's property service: KEY=VALUE lines of the file /shims/props, and what this
 * process sets itself. Only those with which TinkerGlass and init hand over the stock UI are the same for all: files in
 * /tmp/props, which dji/services.c reads and writes. */
#include "shim.h"
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#define MAXPROPS       512
#define NAMEMAX        128
#define VALUEMAX       256
#define PROP_VALUE_MAX 92

struct prop_info {
    uint32_t serial;
    char name[NAMEMAX];
    char value[VALUEMAX];
};

static struct prop_info props[MAXPROPS];
static int nprops = -1;

static void load(void) {
    char buf[65536];
    int fd = open("/shims/props", O_RDONLY);
    if (fd < 0) return;
    int n = read(fd, buf, sizeof(buf) - 1);
    close(fd);
    if (n <= 0) return;
    buf[n] = 0;
    char *p = buf;
    while (*p && nprops < MAXPROPS) {
        char *line = p;
        while (*p && *p != '\n') p++;
        if (*p) *p++ = 0;
        char *eq = strchr(line, '=');
        if (!eq) continue;
        *eq = 0;
        struct prop_info *pi = &props[nprops];
        snprintf(pi->name, sizeof(pi->name), "%s", line);
        snprintf(pi->value, sizeof(pi->value), "%s", eq + 1);
        pi->serial = 1;
        nprops++;
    }
}

static struct prop_info *find(const char *name) {
    if (nprops < 0) {
        nprops = 0;
        load();
    }
    if (!name) return NULL;
    for (int i = 0; i < nprops; i++)
        if (strcmp(props[i].name, name) == 0) return &props[i];
    return NULL;
}

static int everybodys(const char *name) { return !strcmp(name, "dji.glasses_service") || !strcmp(name, "init.svc.dji_glasses"); }

/* 1: it has a value in /tmp/props. */
static int read_everybodys(const char *name, char value[PROP_VALUE_MAX]) {
    char path[NAMEMAX + 16];
    if (!name || !everybodys(name)) return 0;
    snprintf(path, sizeof path, "/tmp/props/%s", name);
    const int fd = open(path, O_RDONLY | O_CLOEXEC);
    if (fd < 0) return 0;
    const ssize_t n = read(fd, value, PROP_VALUE_MAX - 1);
    close(fd);
    value[n > 0 ? n : 0] = 0;
    return n > 0;
}

static void write_everybodys(const char *name, const char *value) {
    char path[NAMEMAX + 16];
    if (!strncmp(name, "ctl.st", 6) && !strcmp(value, "dji_glasses")) { /* to init: ctl.start, ctl.stop */
        value = !strcmp(name, "ctl.start") ? "1" : "0";
        name = "dji.glasses_service";
    }
    if (!everybodys(name)) return;
    snprintf(path, sizeof path, "/tmp/props/%s", name);
    const int fd = open(path, O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC, 0644);
    if (fd < 0) return;
    if (write(fd, value, strlen(value)) < 0) note("%s: not written\n", path);
    close(fd);
}

EXPORT uint32_t __system_property_serial(const struct prop_info *pi) { return pi ? pi->serial : 0; }
EXPORT uint32_t __system_property_area_serial(void) { return 1; }
EXPORT int __system_property_area_init(void) { return 0; }
EXPORT const struct prop_info *__system_property_find(const char *name) { return find(name); }
EXPORT const struct prop_info *__system_property_find_nth(unsigned n) {
    if (nprops < 0) {
        nprops = 0;
        load();
    }
    return n < (unsigned)nprops ? &props[n] : NULL;
}
EXPORT void __system_property_read(const struct prop_info *pi, char *name, char *value) {
    if (name) strncpy(name, pi ? pi->name : "", NAMEMAX - 1), name[NAMEMAX - 1] = 0;
    if (value) strncpy(value, pi ? pi->value : "", PROP_VALUE_MAX - 1), value[PROP_VALUE_MAX - 1] = 0;
}
EXPORT int __system_property_get(const char *name, char *value) {
    char shared[PROP_VALUE_MAX];
    if (value && read_everybodys(name, shared)) return (int)strlen(strcpy(value, shared));
    struct prop_info *pi = find(name);
    if (!pi) {
        if (value) *value = 0;
        return 0;
    }
    int n = (int)strlen(pi->value);
    if (value) strncpy(value, pi->value, PROP_VALUE_MAX - 1), value[PROP_VALUE_MAX - 1] = 0;
    return n > PROP_VALUE_MAX - 1 ? PROP_VALUE_MAX - 1 : n;
}
EXPORT void __system_property_read_callback(const struct prop_info *pi, void (*cb)(void *, const char *, const char *, uint32_t),
                                            void *cookie) {
    if (pi && cb) cb(cookie, pi->name, pi->value, pi->serial);
}
EXPORT void __system_property_foreach(void (*cb)(const struct prop_info *, void *), void *cookie) {
    if (nprops < 0) {
        nprops = 0;
        load();
    }
    for (int i = 0; i < nprops && cb; i++) cb(&props[i], cookie);
}
EXPORT int __system_property_wait(const struct prop_info *pi, uint32_t old, uint32_t *now, const struct timespec *t) {
    (void)old;
    (void)t;
    if (now) *now = pi ? pi->serial : 0;
    return 0;
}
EXPORT int __system_property_set(const char *name, const char *value) {
    write_everybodys(name, value ? value : "");
    struct prop_info *pi = find(name);
    if (pi) {
        snprintf(pi->value, sizeof(pi->value), "%s", value ? value : "");
        return 0;
    }
    if (nprops >= MAXPROPS) return -1;
    pi = &props[nprops++];
    snprintf(pi->name, sizeof(pi->name), "%s", name);
    snprintf(pi->value, sizeof(pi->value), "%s", value ? value : "");
    pi->serial = 1;
    return 0;
}

EXPORT int property_get(const char *name, char *value, const char *def) {
    if (!find(name)) {
        snprintf(value, PROP_VALUE_MAX, "%s", def ? def : "");
        return (int)strlen(value);
    }
    return __system_property_get(name, value);
}
EXPORT int property_set(const char *name, const char *value) { return __system_property_set(name, value); }

static int truthy(const char *v, int def) {
    if (!strcmp(v, "1") || !strcasecmp(v, "y") || !strcasecmp(v, "yes") || !strcasecmp(v, "on") || !strcasecmp(v, "true")) return 1;
    if (!strcmp(v, "0") || !strcasecmp(v, "n") || !strcasecmp(v, "no") || !strcasecmp(v, "off") || !strcasecmp(v, "false")) return 0;
    return def;
}
EXPORT int property_get_bool(const char *name, int def) {
    char v[PROP_VALUE_MAX];
    if (!find(name)) return def;
    __system_property_get(name, v);
    return truthy(v, def);
}
EXPORT int32_t property_get_int32(const char *name, int32_t def) {
    char v[PROP_VALUE_MAX];
    if (!find(name)) return def;
    __system_property_get(name, v);
    return (int32_t)strtol(v, NULL, 0);
}
EXPORT int64_t property_get_int64(const char *name, int64_t def) {
    char v[PROP_VALUE_MAX];
    if (!find(name)) return def;
    __system_property_get(name, v);
    return (int64_t)strtoll(v, NULL, 0);
}
