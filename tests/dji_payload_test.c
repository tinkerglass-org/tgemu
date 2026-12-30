/* SPDX-License-Identifier: AGPL-3.0-or-later */
/* The DJI OSD shim's home vector: home relative to the aircraft, east and north in metres. */
#include <math.h>
#include <stdio.h>

#include "../dji/shim/telemetry.c"

int main(void) {
    telemetry_t t = { .lat = 36.0, .lon = -75.0, .home_lat = 36.001, .home_lon = -75.002 };
    float x, y;
    home_vector(&t, &x, &y);
    const double rad = 3.14159265358979323846 / 180.0;
    const double metres = 111194.92664455873;
    const double want_x = (t.home_lon - t.lon) * metres * cos(t.home_lat * rad);
    const double want_y = (t.home_lat - t.lat) * metres;
    if (fabs(x - want_x) > 0.01 || fabs(y - want_y) > 0.01 || x > 0 || y < 0) {
        fprintf(stderr, "home vector: %.3f %.3f, wanted %.3f %.3f\n", x, y, want_x, want_y);
        return 1;
    }
    printf("all good\n");
    return 0;
}
