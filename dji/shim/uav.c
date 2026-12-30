/* SPDX-License-Identifier: AGPL-3.0-or-later */
/* The absent O4 Air Unit and its HDVT service: answer the UI's periodic
 * modem state question and other live-view checks. State 6 is what the real
 * goggles report with no aircraft linked (IsPlayerUavConnected false and the
 * Connection failed / Connecting banners); 4 means an O4 is connected. */
#define _GNU_SOURCE
#include "shim.h"
#include <dlfcn.h>
#include <stdlib.h>

static int state(void) {
    const char *s = getenv("TGEMU_UAV_MODEM_STATE");
    return (s && *s) ? atoi(s) : 6;
}

EXPORT int modem_request_state(void *self, unsigned char *out) __asm__("_ZN11HdvtManager17modemRequestStateERh");

EXPORT int modem_request_state(void *self, unsigned char *out) {
    (void)self;
    if (out) *out = (unsigned char)state();
    return 1;
}
