/* SPDX-License-Identifier: AGPL-3.0-or-later */
/* The DJI OSD shim's home vector: where the aircraft is from home, north and east in metres; and what it reads without a flight. */
#include <math.h>
#include <stdio.h>

#include "../dji/shim/telemetry.c"

int main(void) {
    telemetry_t t = { .lat = 36.0, .lon = -75.0, .home_lat = 36.001, .home_lon = -75.002 };
    float x, y;
    home_vector(&t, &x, &y);
    const double rad = 3.14159265358979323846 / 180.0;
    const double metres = 111194.92664455873;
    const double want_x = (t.lat - t.home_lat) * metres;
    const double want_y = (t.lon - t.home_lon) * metres * cos(t.home_lat * rad);
    if (fabs(x - want_x) > 0.01 || fabs(y - want_y) > 0.01 || x > 0 || y < 0) {
        fprintf(stderr, "home vector: %.3f %.3f, wanted %.3f %.3f\n", x, y, want_x, want_y);
        return 1;
    }
    memset(&t, 0xff, sizeof t);
    read_telemetry(&t);
    if (t.home_valid || t.armed || t.lat != 0) {
        fprintf(stderr, "without a flight the telemetry is not empty\n");
        return 1;
    }
    printf("all good\n");
    return 0;
}
