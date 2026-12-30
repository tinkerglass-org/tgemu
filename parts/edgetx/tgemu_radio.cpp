/* SPDX-License-Identifier: GPL-2.0-only */
/*
 * EdgeTX's simulator build of the TX15 without a window: tgemu_radio SD_CARD SETTINGS MODULE_PORT FRAME
 *
 * MODULE_PORT: TCP port on 127.0.0.1 with the ELRS module's serial port behind it (module_drivers.cpp, patches/edgetx.patch).
 * FRAME: file for the screen, uint32 counter (odd while it is written), then 480 x 320 RGB565.
 * Lines on standard input: adc LH LV RV RH (0..4095), switch N -1|0|1, key N 0|1, turn STEPS, touch X Y 0|1
 * N counts as in the TX15's hardware description: switches SA SB SC SD SE SF, keys as in hal/key_driver.h.
 */
#include <arpa/inet.h>
#include <fcntl.h>
#include <netinet/tcp.h>
#include <poll.h>
#include <sys/mman.h>
#include <sys/socket.h>
#include <unistd.h>

#include <atomic>
#include <cstdio>
#include <cstring>
#include <mutex>

#include "edgetx.h"
#include "pulses/crossfire.h"
#include "simpgmspace.h"
#include "simu.h"
#include "simulcd.h"
#include "telemetry/telemetry.h"

extern volatile rotenc_t rotencValue;

static std::atomic<uint16_t> sticks[4] = { 2048, 2048, 0, 2048 };
static int module_fd = -1;
static std::mutex received_lock;
static uint8_t received[4096];
static uint32_t received_len;

uint16_t simu_get_analog(uint8_t n) { return n < 4 ? sticks[n].load() : 2048; }

void tgemu_module_send(const uint8_t *data, uint32_t len) {
    if (send(module_fd, data, len, MSG_NOSIGNAL | MSG_DONTWAIT) < 0 && errno != EAGAIN) _exit(3);
}

// One whole frame at a time: on the radio, the UART's idle interrupt comes between two frames
int tgemu_module_read(uint8_t *data, uint32_t len) {
    std::lock_guard<std::mutex> hold(received_lock);
    if (received_len < 2 || received_len < received[1] + 2u) return 0;
    const uint32_t size = received[1] + 2u;
    if (size > len) return received_len = 0;
    memcpy(data, received, size);
    received_len -= size;
    memmove(received, received + size, received_len);
    return (int)size;
}

static void from_module() {
    uint8_t data[1024];
    const ssize_t got = recv(module_fd, data, sizeof data, 0);
    if (got <= 0) _exit(3);
    std::lock_guard<std::mutex> hold(received_lock);
    if (received_len + got > sizeof received) received_len = 0;
    memcpy(received + received_len, data, got);
    received_len += got;
}

static bool whole_frame() {
    std::lock_guard<std::mutex> hold(received_lock);
    return received_len >= 2 && received_len >= received[1] + 2u;
}

static void command(const char *line) {
    int a, b, c, d;
    if (sscanf(line, "adc %d %d %d %d", &a, &b, &c, &d) == 4) {
        sticks[0] = a, sticks[1] = b, sticks[2] = c, sticks[3] = d;
    } else if (sscanf(line, "switch %d %d", &a, &b) == 2 && a >= 0 && a < switchGetMaxAllSwitches()) {
        simuSetSwitch(a, b);
    } else if (sscanf(line, "key %d %d", &a, &b) == 2 && a >= 0 && a < MAX_KEYS) {
        simuSetKey(a, b);
    } else if (sscanf(line, "turn %d", &a) == 1) {
        rotencValue += a * ROTARY_ENCODER_GRANULARITY;
    } else if (sscanf(line, "touch %d %d %d", &a, &b, &c) == 3) {
        if (c) touchPanelDown(a, b);
        else touchPanelUp();
    } else {
        fprintf(stderr, "not understood: %s\n", line);
    }
}

static void commands() {
    static char text[4096];
    static size_t len;
    const ssize_t got = read(0, text + len, sizeof text - len - 1);
    if (got <= 0) _exit(0);
    len += got;
    char *from = text;
    text[len] = 0;
    for (char *end; (end = strchr(from, '\n')); from = end + 1) {
        *end = 0;
        command(from);
    }
    len -= from - text;
    memmove(text, from, len);
    if (len == sizeof text - 1) len = 0;
}

int main(int argc, char **argv) {
    if (argc != 5) return fprintf(stderr, "usage: tgemu_radio SD_CARD SETTINGS MODULE_PORT FRAME\n"), 2;
    module_fd = socket(AF_INET, SOCK_STREAM, 0);
    sockaddr_in to{};
    to.sin_family = AF_INET, to.sin_port = htons(atoi(argv[3])), to.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    if (connect(module_fd, (sockaddr *)&to, sizeof to)) return perror("the module's port"), 1;
    int one = 1;
    setsockopt(module_fd, IPPROTO_TCP, TCP_NODELAY, &one, sizeof one);

    const size_t pixels = LCD_W * LCD_H * sizeof(pixel_t);
    const int file = open(argv[4], O_RDWR | O_CREAT, 0644);
    if (file < 0 || ftruncate(file, 4 + pixels)) return perror(argv[4]), 1;
    auto frame = (uint8_t *)mmap(nullptr, 4 + pixels, PROT_READ | PROT_WRITE, MAP_SHARED, file, 0);
    auto counter = (std::atomic<uint32_t> *)frame;

    // A radio has been on for some seconds when its module wakes up. From 0, EdgeTX takes a module that never spoke for one that is alive,
    // and does not send it the model number again: ELRS waits for that before it transmits
    g_tmr10ms = 500;
    simuInit();
    simuStart(false, argv[1], argv[2]);
    allowNewSensors = true;

    pollfd wait[2] = { { 0, POLLIN, 0 }, { module_fd, POLLIN, 0 } };
    uint32_t shown = 0;
    for (;;) {
        const bool more = whole_frame();
        if (more) telemetryFrameTrigger_ISR(INTERNAL_MODULE, &CrossfireDriver);
        poll(wait, 2, more ? 1 : 5);
        if (wait[0].revents) commands();
        if (wait[1].revents) from_module();
        const uint32_t now = simuTimerMicros() / 1000;
        if (simuLcdRefresh && simuLcdBuf && now - shown >= 20) {
            simuLcdRefresh = false;
            shown = now;
            ++*counter;
            memcpy(frame + 4, simuLcdBuf, pixels);
            ++*counter;
            lcdFlushed(); // the menus wait for this before they draw on
        }
    }
}
