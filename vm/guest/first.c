/* SPDX-License-Identifier: AGPL-3.0-or-later */
/* The VM's first program (rdinit=/tgemu/first). DJI's kernel makes the device files itself (devtmpfs) and Google's does not, so this
 * makes them, now and later, names the drives as the goggles' partitions, and becomes DJI's /init. */
#define _GNU_SOURCE
#include <dirent.h>
#include <fcntl.h>
#include <inttypes.h>
#include <linux/netlink.h>
#include <net/if.h>
#include <netinet/in.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mount.h>
#include <sys/prctl.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <sys/sysmacros.h>
#include <unistd.h>

static void say(const char *what, const char *which) {
    const int log = open("/dev/kmsg", O_WRONLY | O_CLOEXEC);
    if (log < 0) return;
    dprintf(log, "tgemu: %s %s: %m\n", what, which);
    close(log);
}

static void module(const char *file) {
    const int fd = open(file, O_RDONLY | O_CLOEXEC);
    if (fd < 0 || syscall(SYS_finit_module, fd, "", 0)) say("cannot load", file);
    if (fd >= 0) close(fd);
}

/* A line of a file in /sys, without its end. */
static int line(const char *folder, const char *name, const char *file, char *out, size_t size) {
    char path[512];
    snprintf(path, sizeof path, "%s/%s/%s", folder, name, file);
    const int fd = open(path, O_RDONLY | O_CLOEXEC);
    if (fd < 0) return 0;
    const ssize_t n = read(fd, out, size - 1);
    close(fd);
    out[n > 0 ? n : 0] = 0;
    return n > 0;
}

static void node(const char *path, mode_t kind, unsigned major, unsigned minor) {
    char folder[512];
    for (const char *at = strchr(path + 1, '/'); at; at = strchr(at + 1, '/')) {
        snprintf(folder, sizeof folder, "%.*s", (int)(at - path), path);
        mkdir(folder, 0755);
    }
    mknod(path, kind | 0660, makedev(major, minor));
}

/* Every device that the kernel knows, under the kernel's own name. ueventd gives them their rights later. */
static void nodes(const char *folder, mode_t kind) {
    DIR *all = opendir(folder);
    if (!all) return;
    for (struct dirent *one; (one = readdir(all));) {
        char about[1024], path[512], serial[64];
        unsigned major, minor;
        if (sscanf(one->d_name, "%u:%u", &major, &minor) != 2 || !line(folder, one->d_name, "uevent", about, sizeof about)) continue;
        char *name = strstr(about, "DEVNAME=");
        if (!name) continue;
        name += strlen("DEVNAME=");
        name[strcspn(name, "\n")] = 0;
        snprintf(path, sizeof path, "/dev/%s%s", kind == S_IFBLK ? "block/" : "", name);
        node(path, kind, major, minor);
        if (kind == S_IFBLK && line(folder, one->d_name, "serial", serial, sizeof serial)) { /* its partition, from vm/machine.py */
            snprintf(path, sizeof path, "/dev/block/by-name/%.60s", serial);
            node(path, kind, major, minor);
        }
    }
    closedir(all);
}

/* The same for each device that comes later: the kernel tells of it. */
static void later(void) {
    const struct sockaddr_nl all = { .nl_family = AF_NETLINK, .nl_groups = 1 };
    const int news = socket(AF_NETLINK, SOCK_DGRAM | SOCK_CLOEXEC, NETLINK_KOBJECT_UEVENT);
    if (news < 0 || bind(news, (const struct sockaddr *)&all, sizeof all)) {
        say("cannot hear of", "new devices");
        return;
    }
    if (fork()) {
        close(news);
        return;
    }
    prctl(PR_SET_NAME, "tgemu_devices");
    for (char about[8192];;) {
        const ssize_t n = recv(news, about, sizeof about - 1, 0);
        if (n <= 0) continue;
        about[n] = 0;
        const char *name = NULL, *major = NULL, *minor = NULL;
        int add = 0, block = 0;
        for (const char *word = about; word < about + n; word += strlen(word) + 1) {
            add |= !strcmp(word, "ACTION=add");
            block |= !strcmp(word, "SUBSYSTEM=block");
            if (!strncmp(word, "DEVNAME=", 8)) name = word + 8;
            if (!strncmp(word, "MAJOR=", 6)) major = word + 6;
            if (!strncmp(word, "MINOR=", 6)) minor = word + 6;
        }
        char path[512];
        if (!name || !major || !minor) continue;
        snprintf(path, sizeof path, "/dev/%s%s", block ? "block/" : "", name);
        if (add) node(path, block ? S_IFBLK : S_IFCHR, (unsigned)atoi(major), (unsigned)atoi(minor));
        else if (strstr(about, "remove@") == about) unlink(path);
    }
}

/* The word in the memory of DJI's kernel by which tgd knows where SELinux keeps its mode: in a file, as this kernel has it elsewhere, and
 * reports only from the start on. */
static void memory(void) {
    long at = 0;
    uint32_t word = 0;
    FILE *about = fopen("/tgemu/selinux", "re");
    const int known = about && fscanf(about, "%ld %" SCNu32, &at, &word) == 2;
    if (about) fclose(about);
    const int fd = open("/dev/tgemu_mem", O_RDWR | O_CREAT | O_CLOEXEC, 0600);
    if (!known || ftruncate(fd, at + 4096) || pwrite(fd, &word, sizeof word, at) != sizeof word) say("cannot make", "/dev/tgemu_mem");
    if (fd >= 0) close(fd);
}

/* The address that QEMU's own network expects of its guest. adbd listens on it. */
static void network(void) {
    struct ifreq card = { .ifr_name = "eth0" };
    struct sockaddr_in *address = (struct sockaddr_in *)&card.ifr_addr;
    const int fd = socket(AF_INET, SOCK_DGRAM | SOCK_CLOEXEC, 0);
    address->sin_family = AF_INET;
    address->sin_addr.s_addr = htonl(0x0a00020f); /* 10.0.2.15 */
    int bad = ioctl(fd, SIOCSIFADDR, &card);
    address->sin_addr.s_addr = htonl(0xffffff00);
    bad |= ioctl(fd, SIOCSIFNETMASK, &card);
    card.ifr_flags = IFF_UP | IFF_RUNNING;
    bad |= ioctl(fd, SIOCSIFFLAGS, &card);
    if (bad) say("cannot set up", "eth0");
    close(fd);
}

int main(int argc, char **argv) {
    (void)argc;
    umask(0);
    mount("proc", "/proc", "proc", 0, NULL);
    mount("sysfs", "/sys", "sysfs", 0, NULL);
    mount("tmpfs", "/dev", "tmpfs", MS_NOSUID, "mode=0755");
    node("/dev/kmsg", S_IFCHR, 1, 11);
    const int unbind = open("/sys/bus/platform/drivers/gpio-keys/unbind", O_WRONLY | O_CLOEXEC); /* QEMU's power button: event0 is DJI's */
    if (unbind < 0 || write(unbind, "gpio-keys", 9) < 0) say("cannot remove", "gpio-keys");
    if (unbind >= 0) close(unbind);
    for (const char *const *name = (const char *const[]){ "virtio_mmio", "virtio_blk", "failover", "net_failover", "virtio_net", NULL };
         *name; name++) {
        char file[64];
        snprintf(file, sizeof file, "/tgemu/%s.ko", *name);
        module(file);
    }
    network();
    later();
    nodes("/sys/dev/char", S_IFCHR);
    nodes("/sys/dev/block", S_IFBLK);
    memory();
    mkdir("/dev/binderfs", 0755);
    if (mount("binder", "/dev/binderfs", "binder", 0, NULL)) say("cannot mount", "binder");
    for (const char *const *name = (const char *const[]){ "binder", "hwbinder", "vndbinder", NULL }; *name; name++) {
        char there[64], here[64];
        snprintf(there, sizeof there, "/dev/binderfs/%s", *name);
        snprintf(here, sizeof here, "/dev/%s", *name);
        chmod(there, 0666);
        symlink(there, here);
    }
    const int c2d = open("/dev/dji_c2d", O_RDWR | O_CREAT | O_CLOEXEC, 0666); /* the UI maps it and leaves the work to dji/shim/media.c */
    if (c2d < 0 || ftruncate(c2d, 1 << 20)) say("cannot make", "/dev/dji_c2d");
    if (c2d >= 0) close(c2d);
    umount2("/sys", MNT_DETACH);
    umount2("/proc", MNT_DETACH);
    umask(022);
    argv[0] = (char *)"/init";
    execv("/init", argv);
    say("cannot start", "/init");
    return 1;
}
