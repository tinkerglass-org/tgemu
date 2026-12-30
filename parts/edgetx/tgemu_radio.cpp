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
#include <errno.h>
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
#include <vector>

#include "edgetx.h"
#include "globals.h"
#include "pulses/crossfire.h"
#include "simpgmspace.h"
#include "simu.h"
#include "simulcd.h"
#include "telemetry/telemetry.h"

extern volatile rotenc_t rotencValue;

// The TX15 screen bridge's USB link (optional, TGEMU_USB=HOST:PORT): the same E S packets as EdgeTX's screen console,
// a STATE every 200 ms, and the drone's telemetry for the bridge to pass over Wi-Fi. See parts/board.
namespace {
constexpr int SCREEN_W = 480, SCREEN_H = 320, TILE_W = 32, TILE_H = 16;
constexpr int TILE_COLS = SCREEN_W / TILE_W, TILE_ROWS = SCREEN_H / TILE_H, TILE_PIXELS = TILE_W * TILE_H;
constexpr uint32_t SCREEN_STATE_MS = 200, SCREEN_FRAME_MS = 100;
constexpr uint8_t PACKET_HELLO = 0, PACKET_TILE = 1, PACKET_FRAME_END = 2, PACKET_STATE = 3, PACKET_TAKES = 5, PACKET_TELEMETRY = 7;
constexpr uint8_t ENCODING_RAW = 0, ENCODING_RLE = 1;
constexpr size_t PACKET_MAX = 5 + 3 + TILE_PIXELS * 2 + 2;

uint16_t crc16_ccitt(const uint8_t *data, size_t len) {
    uint16_t crc = 0xFFFF;
    for (size_t i = 0; i < len; i++) {
        crc ^= (uint16_t)data[i] << 8;
        for (int bit = 0; bit < 8; bit++) crc = (crc & 0x8000) ? (uint16_t)((crc << 1) ^ 0x1021) : (uint16_t)(crc << 1);
    }
    return crc;
}

uint8_t crc8_crsf(const uint8_t *data, size_t len) {
    uint8_t crc = 0;
    for (size_t i = 0; i < len; i++) {
        crc ^= data[i];
        for (int bit = 0; bit < 8; bit++) crc = (crc & 0x80) ? (uint8_t)((crc << 1) ^ 0xD5) : (uint8_t)(crc << 1);
    }
    return crc;
}

uint32_t hash_pixels(const uint16_t *p, size_t n) {
    uint32_t h = 2166136261u;
    for (size_t i = 0; i < n; i++) h = (h ^ p[i]) * 16777619u;
    return h;
}

class BoardUsb {
  public:
    int listen_fd = -1, fd = -1;
    std::vector<uint8_t> out, lcd, stream_buf;
    size_t out_at = 0;
    bool streaming = false, have_lcd = false, all = true;
    uint16_t frame = 0;
    uint32_t hashes[TILE_COLS * TILE_ROWS] = {};
    uint32_t next_frame = 0, next_state = 0;
    std::string line;
    uint8_t relay_buf[256] = {};
    size_t relay_len = 0;

    void open(const char *spec) {
        if (!spec || !*spec) return;
        const char *colon = strrchr(spec, ':');
        if (!colon) return;
        char host[64] = {};
        snprintf(host, sizeof host, "%.*s", (int)(colon - spec), spec);
        sockaddr_in local{};
        local.sin_family = AF_INET;
        local.sin_port = htons((uint16_t)atoi(colon + 1));
        if (inet_pton(AF_INET, host, &local.sin_addr) != 1) return;
        listen_fd = socket(AF_INET, SOCK_STREAM, 0);
        if (listen_fd < 0) return;
        int one = 1;
        setsockopt(listen_fd, SOL_SOCKET, SO_REUSEADDR, &one, sizeof one);
        if (bind(listen_fd, (sockaddr *)&local, sizeof local) < 0 || listen(listen_fd, 1) < 0) {
            close(listen_fd);
            listen_fd = -1;
            return;
        }
        fcntl(listen_fd, F_SETFL, fcntl(listen_fd, F_GETFL, 0) | O_NONBLOCK);
        out.reserve(400000);
        lcd.resize(SCREEN_W * SCREEN_H);
    }

    void close_fd() {
        if (fd >= 0) close(fd);
        fd = -1;
        out.clear();
        out_at = 0;
        stream_buf.clear();
        line.clear();
        relay_len = 0;
        streaming = false;
    }

    void accept_fd() {
        if (listen_fd < 0 || fd >= 0) return;
        int got = accept(listen_fd, nullptr, nullptr);
        if (got < 0) return;
        fd = got;
        fcntl(fd, F_SETFL, fcntl(fd, F_GETFL, 0) | O_NONBLOCK);
        int small = 4096;
        setsockopt(fd, SOL_SOCKET, SO_SNDBUF, &small, sizeof small);
        int one = 1;
        setsockopt(fd, IPPROTO_TCP, TCP_NODELAY, &one, sizeof one);
        streaming = false;
        all = true;
        line.clear();
        stream_buf.clear();
        relay_len = 0;
        out.clear();
        out_at = 0;
    }

    void queue_packet(uint8_t type, const uint8_t *payload, size_t len) {
        if (fd < 0) return;
        const size_t at = out.size();
        out.resize(at + 7 + len);
        uint8_t *p = out.data() + at;
        p[0] = 'E', p[1] = 'S', p[2] = type, p[3] = (uint8_t)(len & 255), p[4] = (uint8_t)(len >> 8);
        if (len) memcpy(p + 5, payload, len);
        const uint16_t crc = crc16_ccitt(p + 2, len + 3);
        p[5 + len] = (uint8_t)(crc & 255);
        p[6 + len] = (uint8_t)(crc >> 8);
    }

    void flush() {
        while (fd >= 0 && out_at < out.size()) {
            const ssize_t sent = send(fd, out.data() + out_at, out.size() - out_at, MSG_NOSIGNAL | MSG_DONTWAIT);
            if (sent > 0) out_at += (size_t)sent;
            else if (sent < 0 && (errno == EAGAIN || errno == EWOULDBLOCK || errno == EINTR)) return;
            else {
                close_fd();
                return;
            }
        }
        if (out_at == out.size()) out.clear(), out_at = 0;
    }

    void start_stream() {
        streaming = true;
        all = true;
        frame = 0;
        stream_buf.clear();
        const uint32_t now = simuTimerMicros() / 1000;
        next_frame = now;
        next_state = now;
        uint8_t payload[7] = { 1,
                               (uint8_t)(SCREEN_W & 255),
                               (uint8_t)(SCREEN_W >> 8),
                               (uint8_t)(SCREEN_H & 255),
                               (uint8_t)(SCREEN_H >> 8),
                               (uint8_t)TILE_W,
                               (uint8_t)TILE_H };
        queue_packet(PACKET_HELLO, payload, sizeof payload);
        const uint8_t takes = 1; // SCREEN_PACKET_TAKES_BRIDGE
        queue_packet(PACKET_TAKES, &takes, 1);
    }

    void end_stream() {
        streaming = false;
        stream_buf.clear();
    }

    void stream_byte(uint8_t c) {
        static const uint8_t prefix[5] = { 'E', 'S', 4, 4, 0 }; // the board's battery packet, type 4, 4 byte payload
        if (stream_buf.empty()) {
            if (c != 'E') {
                end_stream();
                return;
            }
            stream_buf.push_back(c);
            return;
        }
        stream_buf.push_back(c);
        const size_t n = stream_buf.size();
        if (n <= sizeof prefix && c != prefix[n - 1]) {
            end_stream();
            return;
        }
        if (n == 11) stream_buf.clear();
    }

    void console_byte(uint8_t c) {
        if (c == '\r') return;
        if (c == '\n') {
            if (line == "screen") start_stream();
            line.clear();
            return;
        }
        line.push_back((char)c);
        if (line.size() > 64) line.clear();
    }

    void read() {
        if (fd < 0) return;
        for (;;) {
            uint8_t bytes[512];
            const ssize_t got = recv(fd, bytes, sizeof bytes, MSG_DONTWAIT);
            if (got > 0) {
                for (ssize_t i = 0; i < got; i++) {
                    if (streaming) stream_byte(bytes[i]);
                    else console_byte(bytes[i]);
                }
            } else if (got == 0) {
                close_fd();
                return;
            } else if (errno == EAGAIN || errno == EWOULDBLOCK || errno == EINTR) {
                return;
            } else {
                close_fd();
                return;
            }
        }
    }

    void send_state() {
        if (!streaming || fd < 0) return;
        uint8_t p[4];
        const int16_t ch5 = channelOutputs[4];
        const uint8_t link = TELEMETRY_STREAMING() ? 1 : 0;
        const uint8_t battery = g_vbat100mV;
        p[0] = (uint8_t)(ch5 & 255), p[1] = (uint8_t)(ch5 >> 8), p[2] = link, p[3] = battery;
        queue_packet(PACKET_STATE, p, sizeof p);
    }

    void relay_feed(const uint8_t *data, size_t len) {
        for (size_t i = 0; i < len; i++) {
            if (relay_len >= sizeof relay_buf) relay_len = 0;
            relay_buf[relay_len++] = data[i];
            while (relay_len >= 2) {
                const uint8_t address = relay_buf[0];
                if (address != 0xC8 && address != 0xEA && address != 0xEC && address != 0xEE) {
                    memmove(relay_buf, relay_buf + 1, --relay_len);
                    continue;
                }
                const size_t size = (size_t)relay_buf[1] + 2;
                if (size < 5 || size > 64) {
                    memmove(relay_buf, relay_buf + 1, --relay_len);
                    continue;
                }
                if (relay_len < size) break;
                if (crc8_crsf(relay_buf + 2, size - 3) != relay_buf[size - 1]) {
                    memmove(relay_buf, relay_buf + 1, --relay_len);
                    continue;
                }
                const uint8_t type = relay_buf[2];
                if (streaming && fd >= 0 && (type == 0x1E || type == 0x02 || type == 0x21 || type == 0x14 || type == 0x08 || type == 0x09))
                    queue_packet(PACKET_TELEMETRY, relay_buf, size);
                relay_len -= size;
                memmove(relay_buf, relay_buf + size, relay_len);
            }
        }
    }

    size_t encode_tile(const uint16_t *tile, uint8_t *dst) {
        const size_t raw = TILE_PIXELS * sizeof(uint16_t);
        size_t len = 0;
        for (size_t i = 0; i < TILE_PIXELS;) {
            size_t run = 1;
            while (run < 255 && i + run < TILE_PIXELS && tile[i + run] == tile[i]) run++;
            if (len + 3 >= raw) {
                memcpy(dst, tile, raw);
                return raw;
            }
            dst[len] = (uint8_t)run;
            dst[len + 1] = (uint8_t)(tile[i] & 255);
            dst[len + 2] = (uint8_t)(tile[i] >> 8);
            len += 3;
            i += run;
        }
        return len | ((size_t)1 << 63); // bit 63 marks RLE
    }

    void send_frame() {
        if (!streaming || fd < 0 || !have_lcd) return;
        uint8_t payload[PACKET_MAX] = {};
        uint16_t tile[TILE_PIXELS];
        uint16_t sent = 0;
        for (int row = 0; row < TILE_ROWS; row++) {
            for (int col = 0; col < TILE_COLS; col++) {
                for (int y = 0; y < TILE_H; y++)
                    memcpy(tile + y * TILE_W, lcd.data() + (row * TILE_H + y) * SCREEN_W + col * TILE_W, TILE_W * sizeof(uint16_t));
                const uint32_t hash = hash_pixels(tile, TILE_PIXELS);
                const int index = row * TILE_COLS + col;
                if (!all && hash == hashes[index]) continue;
                const size_t encoded = encode_tile(tile, payload + 3);
                const bool rle = (encoded >> 63) != 0;
                const size_t len = rle ? (encoded & ~((size_t)1 << 63)) : encoded;
                payload[0] = (uint8_t)col, payload[1] = (uint8_t)row, payload[2] = rle ? ENCODING_RLE : ENCODING_RAW;
                queue_packet(PACKET_TILE, payload, len + 3);
                hashes[index] = hash;
                sent++;
            }
        }
        all = false;
        if (sent) {
            ++frame;
            payload[0] = (uint8_t)(frame & 255), payload[1] = (uint8_t)(frame >> 8);
            payload[2] = (uint8_t)(sent & 255), payload[3] = (uint8_t)(sent >> 8);
            queue_packet(PACKET_FRAME_END, payload, 4);
        }
    }

    void tick() {
        accept_fd();
        if (fd >= 0) {
            read();
            if (fd < 0) return;
            const uint32_t now = simuTimerMicros() / 1000;
            if (streaming) {
                if ((int32_t)(now - next_state) >= 0) {
                    send_state();
                    next_state = now + SCREEN_STATE_MS;
                }
                if ((int32_t)(now - next_frame) >= 0 && out.size() - out_at < 8192) {
                    send_frame();
                    next_frame = now + SCREEN_FRAME_MS;
                }
            }
            flush();
        }
    }
};

BoardUsb board_usb;
} // namespace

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
    board_usb.relay_feed(data, (size_t)got);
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
    board_usb.open(getenv("TGEMU_USB"));

    pollfd wait[2] = { { 0, POLLIN, 0 }, { module_fd, POLLIN, 0 } };
    uint32_t shown = 0;
    for (;;) {
        const bool more = whole_frame();
        if (more) telemetryFrameTrigger_ISR(INTERNAL_MODULE, &CrossfireDriver);
        poll(wait, 2, more ? 1 : 5);
        if (wait[0].revents) commands();
        if (wait[1].revents) from_module();
        board_usb.tick();
        const uint32_t now = simuTimerMicros() / 1000;
        if (simuLcdRefresh && simuLcdBuf && now - shown >= 20) {
            simuLcdRefresh = false;
            shown = now;
            ++*counter;
            memcpy(frame + 4, simuLcdBuf, pixels);
            board_usb.lcd.assign(simuLcdBuf, simuLcdBuf + SCREEN_W * SCREEN_H);
            board_usb.have_lcd = true;
            ++*counter;
            lcdFlushed(); // the menus wait for this before they draw on
        }
    }
}
