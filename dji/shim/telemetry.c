/* SPDX-License-Identifier: AGPL-3.0-or-later */
/* Feeds DJI's own OSD handlers from the flight telemetry of dji/feed.py. The UI has mcu.c's DUSS, which carries no flight
 * controller messages, so the FlyCtrlManager handlers that decode the FC's OSD and home messages never run. The feed writes the
 * decoded state to /tmp/telemetry; this thread calls those two handlers with the same 0x43 and 0x44 payloads they would get
 * over DUSS, and DJI's widgets, protobuf pushes and the home point do the drawing. Without a flight an aircraft can still be connected
 * and armed by hand (/tmp/flight): then the first of them goes out with nothing but that in it. */
#define _GNU_SOURCE
#include "shim.h"
#include <dlfcn.h>
#include <math.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

typedef struct __attribute__((packed)) {
    double lat, lon, home_lat, home_lon;     /* degrees */
    float yaw, alt, speed, course, home_alt; /* degrees, metres, metres a second, degrees, metres above sea level */
    int32_t armed, home_valid, sats;
} telemetry_t;

static int is_ui(void) {
    char buf[512] = "";
    int fd = open("/proc/self/cmdline", O_RDONLY | O_CLOEXEC);
    if (fd < 0) return 0;
    ssize_t n = read(fd, buf, sizeof buf - 1);
    close(fd);
    buf[n > 0 ? n : 0] = 0;
    return strstr(buf, "dji_glasses") != NULL;
}

/* With Home HUD installed, its native hook calls FlyCtrlManager itself from the UDP telemetry; this shim only keeps the
 * video downlink signal quality nonzero. */
static int homehud_installed(void) {
    char buf[65536];
    int fd = open("/vendor/tinkerglass/current/index", O_RDONLY | O_CLOEXEC);
    if (fd < 0) return 0;
    ssize_t n = read(fd, buf, sizeof buf - 1);
    close(fd);
    if (n <= 0) return 0;
    buf[n] = 0;
    return strstr(buf, "mod dgalants_homehud ") != NULL;
}

static void read_telemetry(telemetry_t *t) {
    static const size_t size = sizeof(telemetry_t);
    memset(t, 0, size);
    int fd = open("/tmp/telemetry", O_RDONLY | O_CLOEXEC);
    if (fd < 0) return;
    ssize_t n = read(fd, t, size);
    close(fd);
    if (n != (ssize_t)size) memset(t, 0, size);
}

/* 1 when /tmp/flight says so by itself: "11". "10" is connected, "00" gone (goggles/control.py). */
static int read_flight(int *connected) {
    char said[2] = "00";
    int fd = open("/tmp/flight", O_RDONLY | O_CLOEXEC);
    if (fd >= 0) {
        if (read(fd, said, sizeof said) < 0) said[0] = 0;
        close(fd);
    }
    *connected = said[0] == '1';
    return *connected && said[1] == '1';
}

static void event(void *buffer, uint32_t len, const uint8_t *payload) {
    memset(buffer, 0, 0x14 + 96);
    memcpy((uint8_t *)buffer + 0x10, &len, sizeof len);
    memcpy((uint8_t *)buffer + 0x14, payload, len);
}

/* D2H: where the aircraft is from home, north and east in metres, as Home HUD's native hook sends it. */
static void home_vector(const telemetry_t *t, float *x, float *y) {
    const double rad = 3.14159265358979323846 / 180.0;
    const double metres = 111194.92664455873;
    *x = (float)((t->lat - t->home_lat) * metres);
    *y = (float)((t->lon - t->home_lon) * metres * cos(t->home_lat * rad));
}

static void *lookup_in(void *library, const char *name) { return library ? dlsym(library, name) : NULL; }

static void *lookup(const char *name) {
    void *p = dlsym(RTLD_DEFAULT, name);
    if (p) return p;
    static void *app_util, *ew_gls;
    if (!app_util) {
        app_util = dlopen("libapp_util.so", RTLD_LAZY | RTLD_NOLOAD);
        if (!app_util) app_util = dlopen("/system/lib64/libapp_util.so", RTLD_LAZY | RTLD_NOLOAD);
    }
    if ((p = lookup_in(app_util, name)) != NULL) return p;
    if (!ew_gls) {
        ew_gls = dlopen("libew_gls.so", RTLD_LAZY | RTLD_NOLOAD);
        if (!ew_gls) ew_gls = dlopen("/system/lib64/libew_gls.so", RTLD_LAZY | RTLD_NOLOAD);
    }
    return lookup_in(ew_gls, name);
}

static void *runner(void *arg) {
    (void)arg;
    static int waited;
    void *manager = NULL;
    void *(*get_instance)(void) = NULL;
    void (*push_osd)(void *, void *, void *, void *) = NULL;
    void (*push_home)(void *, void *, void *, void *) = NULL;
    void (*push_signal)(int) = NULL;
    void (*push_unit_armed)(_Bool) = NULL;
    int unit_armed = 0;
    const int homehud = homehud_installed();
    if (!homehud) {
        while (!manager) {
            if (!get_instance) get_instance = lookup("_ZN14FlyCtrlManager11getInstanceEv");
            if (!push_osd) push_osd = lookup("_ZN14FlyCtrlManager17handlePushOsdDataEP17duss_event_clientP10duss_eventPv");
            if (!push_home) push_home = lookup("_ZN14FlyCtrlManager23handleFcPushOsdHomeDataEP17duss_event_clientP10duss_eventPv");
            if (!get_instance || !push_osd || !push_home) {
                usleep(200000);
                continue;
            }
            manager = get_instance();
            if (!manager) usleep(200000);
        }
    }
    static double sent_lat, sent_lon;
    static uint8_t home_count;
    static int sent_home;
    const double rad = 3.14159265358979323846 / 180.0;
    for (;;) {
        usleep(100000);
        telemetry_t t;
        int connected;
        const int by_hand = read_flight(&connected);
        read_telemetry(&t);
        const int somewhere = t.home_valid && t.lat != 0.0 && t.lon != 0.0;
        t.armed |= by_hand;
        /* For an air unit the UI takes this one from another message than the OSD data. */
        if (!push_unit_armed) push_unit_armed = lookup("DeviceFlycontrolAirUnitStatusArmFlightMode_Push");
        if (push_unit_armed && unit_armed != (connected && t.armed)) push_unit_armed(unit_armed = connected && t.armed);
        if (!connected || (homehud && !somewhere)) continue;
        if (!waited) {
            waited = 1;
            usleep(500000); /* let the UI build its OSD views */
        }
        /* No modem VT link in the sandbox: its periodic clear leaves the video downlink quality at 0, and DJI's own
         * speed/distance formatters print dashes while it is. Keep it nonzero so the native readouts show the feed. */
        if (!push_signal) push_signal = lookup("DeviceVTSignalQualityDown_PushData");
        if (push_signal) push_signal(100);
        if (homehud) continue;
        if (somewhere && (!sent_home || fabs(t.home_lat - sent_lat) > 1e-9 || fabs(t.home_lon - sent_lon) > 1e-9)) {
            uint8_t payload[83] = { 0 };
            double lon = t.home_lon * rad, lat = t.home_lat * rad;
            memcpy(payload + 0x00, &lon, 8);
            memcpy(payload + 0x08, &lat, 8);
            uint16_t flags = 1; /* bit 0: home point is set */
            memcpy(payload + 0x14, &flags, 2);
            payload[0x52] = ++home_count;
            uint8_t buf[0x14 + 96];
            event(buf, sizeof payload, payload);
            push_home(manager, NULL, buf, NULL);
            sent_lat = t.home_lat, sent_lon = t.home_lon, sent_home = 1;
        }
        {
            uint8_t p[82] = { 0 };
            double lon = t.lon * rad, lat = t.lat * rad;
            memcpy(p + 0x00, &lon, 8);
            memcpy(p + 0x08, &lat, 8);
            float heading = fmodf(t.yaw, 360.0f);
            if (heading > 180.0f) heading -= 360.0f;
            if (heading < -180.0f) heading += 360.0f;
            const float course = t.course * (float)rad;
            int16_t height = (int16_t)lroundf((t.alt - t.home_alt) * 10.0f), yaw = (int16_t)lroundf(heading * 10.0f);
            int16_t north = (int16_t)lroundf(t.speed * cosf(course) * 10.0f);
            int16_t east = (int16_t)lroundf(t.speed * sinf(course) * 10.0f);
            memcpy(p + 0x10, &height, 2);
            memcpy(p + 0x12, &north, 2);
            memcpy(p + 0x14, &east, 2);
            memcpy(p + 0x16, (int16_t[]){ 0 }, 2);
            memcpy(p + 0x1c, &yaw, 2);
            p[0x1e] = 1; /* fc_mode */
            uint32_t status = ((uint32_t)4 << 18) | (1u << 15) | ((uint32_t)t.armed << 3);
            memcpy(p + 0x20, &status, 4);
            p[0x24] = (unsigned char)t.sats; /* satellites in view */
            p[0x49] = (uint8_t)somewhere;    /* D2H valid: X/Y to home follow */
            float x, y;
            home_vector(&t, &x, &y);
            memcpy(p + 0x4a, &x, 4);
            memcpy(p + 0x4e, &y, 4);
            uint8_t buf[0x14 + 96];
            event(buf, sizeof p, p);
            push_osd(manager, NULL, buf, NULL);
        }
    }
    return NULL;
}

__attribute__((constructor)) static void telemetry_ctor(void) {
    if (!is_ui()) return;
    pthread_t t;
    if (pthread_create(&t, NULL, runner, NULL) == 0) pthread_detach(t);
}
