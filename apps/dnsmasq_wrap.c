/* SPDX-License-Identifier: AGPL-3.0-or-later */
/* The chroot's dnsmasq caller: the network mod unsets LD_PRELOAD for its daemons and passes user=root;
 * in a user namespace setgroups() is denied, so dnsmasq exits 5. Load the shim that ignores that one
 * call, then exec the real dnsmasq with the original argv (so its comm stays dnsmasq). */
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>

int main(int argc, char **argv) {
    (void)argc;
    setenv("LD_PRELOAD", "/nochown.so", 1);
    execv("/usr/sbin/dnsmasq", argv);
    perror("dnsmasq");
    return 127;
}
