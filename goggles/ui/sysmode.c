/* SPDX-License-Identifier: AGPL-3.0-or-later */
/* Stands in for DJI's power manager: level 6 is off. init (goggles/init.py) does it. */
#include <sys/system_properties.h>
#include "goggles/ndk/compat.c"

__attribute__((visibility("default"))) int sysmode_create_lpc_client_handle(void **h, unsigned id) {
    (void)id;
    *h = h;
    return 0;
}
__attribute__((visibility("default"))) int sysmode_set_system_power_level(void *h, unsigned level, int ms) {
    (void)h;
    (void)ms;
    return level == 6 ? __system_property_set("sys.powerctl", "off") : -1;
}
