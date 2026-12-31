/* SPDX-License-Identifier: AGPL-3.0-or-later */
/* The absent O4 Air Unit and its HDVT service: answer the UI's periodic
 * modem state question and other live-view checks. State 6 is what the real
 * goggles report with no aircraft linked (IsPlayerUavConnected false and the
 * Connection failed / Connecting banners); 4 means an O4 is connected. It can come and go while the UI runs. */
#define _GNU_SOURCE
#include "shim.h"

static int state(void) {
    char connected = 0;
    const int fd = open("/tmp/flight", O_RDONLY | O_CLOEXEC); /* as goggles/init.py has it: "10" is connected, not armed */
    if (fd < 0) return 6;
    if (read(fd, &connected, 1) != 1) connected = 0;
    close(fd);
    return connected == '1' ? 4 : 6;
}

EXPORT int modem_request_state(void *self, unsigned char *out) __asm__("_ZN11HdvtManager17modemRequestStateERh");

EXPORT int modem_request_state(void *self, unsigned char *out) {
    (void)self;
    if (out) *out = (unsigned char)state();
    return 1;
}
