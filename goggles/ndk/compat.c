/* SPDX-License-Identifier: AGPL-3.0-or-later */
/* What bionic has and glibc has not: Android's properties. They are files in /dev/props; a change goes through init (goggles/init.py), which
 * answers when it has acted on it, as Android's init does. */
#include <fcntl.h>
#include <stdio.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <unistd.h>

#include <sys/system_properties.h>

int __system_property_get(const char *name, char *value) {
    char path[160];
    snprintf(path, sizeof path, "/dev/props/%s", name);
    value[0] = 0;
    const int fd = open(path, O_RDONLY | O_CLOEXEC);
    if (fd < 0) return 0;
    const ssize_t n = read(fd, value, PROP_VALUE_MAX - 1);
    close(fd);
    value[n > 0 ? n : 0] = 0;
    return n > 0 ? (int)n : 0;
}

int __system_property_set(const char *name, const char *value) {
    struct sockaddr_un a = { .sun_family = AF_UNIX, .sun_path = "/dev/socket/property_service" };
    char text[512], answer[8] = "";
    const int n = snprintf(text, sizeof text, "%s\n%s", name, value);
    const int fd = socket(AF_UNIX, SOCK_SEQPACKET | SOCK_CLOEXEC, 0);
    if (fd < 0) return -1;
    const int ok = n < (int)sizeof text && connect(fd, (struct sockaddr *)&a, sizeof a) == 0 &&
                   send(fd, text, (size_t)n, MSG_NOSIGNAL) == n && recv(fd, answer, sizeof answer, 0) > 0 && answer[0] == '0';
    close(fd);
    return ok ? 0 : -1;
}
