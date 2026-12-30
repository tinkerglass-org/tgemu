/* SPDX-License-Identifier: AGPL-3.0-or-later */
/* What view.c calls only when the goggles' service runs it as something else than the picture: not here. */
#include <stdint.h>

#include "view/gfsk.h"
#include "view/load.h"
#include "view/scan.h"
#include "view/service.h"
#include "view/trim.h"

int service(const char *dir, const char *self, const char *hook, volatile int *stop) {
    (void)dir, (void)self, (void)hook, (void)stop;
    return 1;
}
int scan(const char *path, int common, const volatile int *stop) {
    (void)path, (void)common, (void)stop;
    return -1;
}
int scan_live(const char *path, int common, uint64_t id, const volatile int *stop) {
    (void)path, (void)common, (void)id, (void)stop;
    return -1;
}
int radio_load(const char *hook, const volatile int *stop) {
    (void)hook, (void)stop;
    return -1;
}
int radio_stock(int wait) {
    (void)wait;
    return -1;
}
int trim_open(void) { return -1; }
void trim_set(double ppm) { (void)ppm; }
void trim_base(double ppm) { (void)ppm; }
void trim_own(void) {}
void trim_close(void) {}
void gfsk_back(void) {}
int trim_back(void) { return -1; }
