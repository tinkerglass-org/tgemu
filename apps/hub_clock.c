/* SPDX-License-Identifier: AGPL-3.0-or-later */
/* Stand-in for the platform's clock program (core.hub --set-clock) in the chroot: records the time
 * the Network mod's `network ntp` hands it in /clock (UTC seconds and zone minutes, kept when "keep"),
 * as the platform's host test does. The mod's NTP request and route are its own real code. */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

int main(int argc, char **argv) {
    if (argc < 5 || strcmp(argv[1], "--set-clock")) {
        fprintf(stderr, "fake_hub: --set-clock UTC_MS ZONE|keep AT_MS\n");
        return 2;
    }
    long long utc_ms = atoll(argv[2]);
    int zone = 0;
    if (!strcmp(argv[3], "keep")) {
        FILE *f = fopen("/clock", "r");
        long long old_s;
        if (!f || fscanf(f, "%lld %d", &old_s, &zone) != 2) {
            if (f) fclose(f);
            return 5;
        }
        fclose(f);
    } else {
        zone = atoi(argv[3]);
    }
    FILE *out = fopen("/clock", "w");
    if (!out) return 5;
    fprintf(out, "%lld %d\n", utc_ms / 1000, zone);
    fclose(out);
    printf("clock: set\n");
    return 0;
}
