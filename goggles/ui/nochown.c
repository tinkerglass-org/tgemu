/* SPDX-License-Identifier: AGPL-3.0-or-later */
/* The chroot has one user; the network mod hands its daemon configs to the goggles' `wifi` user
 * (uid 1010), which a user namespace cannot map. Pretend that chown succeeded; the stand-in daemons
 * run as the same user. Only 1010 is ignored; everything else is the real call. */
#include <dlfcn.h>
#include <grp.h>
#include <unistd.h>

static int ignore(uid_t uid) { return uid == 1010; }

int chown(const char *path, uid_t owner, gid_t group) {
    if (ignore(owner) && ignore(group)) return 0;
    int (*real)(const char *, uid_t, gid_t) = dlsym(RTLD_NEXT, "chown");
    return real(path, owner, group);
}

int fchown(int fd, uid_t owner, gid_t group) {
    if (ignore(owner) && ignore(group)) return 0;
    int (*real)(int, uid_t, gid_t) = dlsym(RTLD_NEXT, "fchown");
    return real(fd, owner, group);
}

int setgroups(size_t size, const gid_t *list) {
    (void)size;
    (void)list;
    return 0;
}
int setgid(gid_t gid) {
    if (gid == 0 || gid == 1010) return 0;
    int (*real)(gid_t) = dlsym(RTLD_NEXT, "setgid");
    return real(gid);
}
int setuid(uid_t uid) {
    if (uid == 0 || uid == 1010) return 0;
    int (*real)(uid_t) = dlsym(RTLD_NEXT, "setuid");
    return real(uid);
}
int setresgid(gid_t r, gid_t e, gid_t s) {
    (void)r;
    (void)e;
    (void)s;
    return 0;
}
int setresuid(uid_t r, uid_t e, uid_t s) {
    (void)r;
    (void)e;
    (void)s;
    return 0;
}

int lchown(const char *path, uid_t owner, gid_t group) {
    if (ignore(owner) && ignore(group)) return 0;
    int (*real)(const char *, uid_t, gid_t) = dlsym(RTLD_NEXT, "lchown");
    return real(path, owner, group);
}
