/* SPDX-License-Identifier: AGPL-3.0-or-later */
/* No service here says which aircraft is connected: tell the UI the chosen one, so that it draws that one's OSD. */
#define _GNU_SOURCE
#include "shim.h"
#include <dlfcn.h>
#include <stdlib.h>

extern void real_push_product(void *, int) __asm__("_ZN14ProductManager19pushProductCodeToEWE16DJI_PRODUCT_CODE");
EXPORT void push_product(void *, int) __asm__("_ZN14ProductManager19pushProductCodeToEWE16DJI_PRODUCT_CODE");

EXPORT void push_product(void *self, int code) {
    static void (*real)(void *, int);
    if (!real) real = (void (*)(void *, int))dlsym(RTLD_NEXT, "_ZN14ProductManager19pushProductCodeToEWE16DJI_PRODUCT_CODE");
    if (code == 0) {
        const char *s = getenv("TGEMU_PRODUCT_CODE");
        code = (s && *s) ? atoi(s) : 141;
    }
    if (real) real(self, code);
}
