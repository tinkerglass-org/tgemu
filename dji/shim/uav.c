/* SPDX-License-Identifier: AGPL-3.0-or-later */
/* The absent O4 Air Unit and its HDVT service: answer the UI's periodic
 * modem state question and other live-view checks. */
#define _GNU_SOURCE
#include "shim.h"
#include <dlfcn.h>
#include <stdlib.h>

EXPORT int modem_request_state(void *self, unsigned char *out) __asm__("_ZN11HdvtManager17modemRequestStateERh");

EXPORT int modem_request_state(void *self, unsigned char *out) {
    (void)self;
    if (out) *out = 4;
    return 1;
}
