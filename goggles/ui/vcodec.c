/* SPDX-License-Identifier: AGPL-3.0-or-later */
/* Stands in for DJI's decoder library, with ffmpeg behind the calls that PC Display makes: a buffer with one picture's stream in, one picture out.
 *
 * Kept from the real one, as measured on goggles with our own streams (docs/display.md): it takes one buffer after the other, 2.6 ms each and
 * 0.02 ms more per Mbit/s at 100 a second; a picture with a part missing comes back with size 0 and without an error; after a picture that is
 * missing altogether the next ones are wrong, without a word, until a keyframe; with every output buffer out it waits; HEVC comes with all lines
 * that are coded. ffmpeg hides damage in its own way, so how a wrong picture looks is not the real decoder's.
 */
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <pthread.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/prctl.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#include "vdec.h"

#define EXPORT   __attribute__((visibility("default")))
#define BUFFERS  32
#define STEP     10 /* between the times that ffmpeg gets */
#define START_MS 5000
#define SLOW_US  9000
#define LOST_MS  500 /* ffmpeg gives no picture for what it cannot make sense of */

int duss_hal_mem_map(void *mem, void **va);

typedef struct __attribute__((packed)) {
    uint32_t codec, one;
    int (*empty)(void *user, void *descriptor);
    int (*begins)(void *user, void *descriptor);
    int (*full)(void *user, void *descriptor);
    int (*error)(void *user, void *descriptor, uint32_t event);
    void *user[4];
} opening;

/* the fields that both sides use of a stream's and a picture's descriptor */
enum { MEM = 0x20, LEN = 0x40, STREAM_PTS = 0x1c0 };
enum { FORMAT = 0x28, PTS = 0x30, WIDTH = 0x38, HEIGHT = 0x3c, STRIDE = 0x40, LINES = 0x4c, SIZE = 0x50, STRIDE_2 = 0x5c, OFFSET_2 = 0x60 };
enum { LINES_2 = 0x68, SIZE_2 = 0x6c };
#define U32(p, at) (*(uint32_t *)(void *)((char *)(p) + (at)))
#define U64(p, at) (*(uint64_t *)(void *)((char *)(p) + (at)))

static opening O;
static struct {
    pthread_mutex_t mu;
    pthread_cond_t changed;
    void *stream[BUFFERS], *picture[BUFFERS];
    int streams, pictures, over;
    uint32_t align;
    double decode_us; /* 0: as measured */
    pid_t child;
    int in, out, says;
    char line[1024];
    size_t line_len;
} D = { .mu = PTHREAD_MUTEX_INITIALIZER, .changed = PTHREAD_COND_INITIALIZER };

static int64_t now_us(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (int64_t)t.tv_sec * 1000000 + t.tv_nsec / 1000;
}

static int start_ffmpeg(void) {
    int in[2], out[2], says[2];
    if (pipe2(in, O_CLOEXEC) || pipe2(out, O_CLOEXEC) || pipe2(says, O_CLOEXEC)) return -1;
    const pid_t parent = getpid();
    const char *program = getenv("TGEMU_FFMPEG");
    if (!program) program = "ffmpeg";
    /* no guessing at the start, one thread for the pictures and one for the output: with more it holds some back */
    const char *argv[] = { program,
                           "-hide_banner",
                           "-loglevel",
                           "repeat+info",
                           "-nostats",
                           "-nostdin",
                           "-probesize",
                           "32",
                           "-analyzeduration",
                           "0",
                           "-fpsprobesize",
                           "0",
                           "-max_probe_packets",
                           "1",
                           "-threads",
                           "1",
                           "-flags",
                           "low_delay",
                           "-flags2",
                           O.codec ? "+ignorecrop" : "-ignorecrop",
                           "-c:v",
                           O.codec ? "hevc" : "h264",
                           "-f",
                           "ivf",
                           "-i",
                           "pipe:0",
                           "-vf",
                           "showinfo=checksum=0",
                           "-fps_mode",
                           "passthrough",
                           "-enc_time_base",
                           "demux",
                           "-threads",
                           "1",
                           "-pix_fmt",
                           "nv12",
                           "-f",
                           "rawvideo",
                           "-flush_packets",
                           "1",
                           "pipe:1",
                           NULL };
    D.child = fork();
    if (D.child < 0) return -1;
    if (!D.child) {
        prctl(PR_SET_PDEATHSIG, SIGKILL);
        if (getppid() != parent) _exit(1);
        dup2(in[0], 0), dup2(out[1], 1), dup2(says[1], 2);
        unsetenv("LD_PRELOAD");
        execvp(program, (char *const *)(uintptr_t)argv);
        _exit(127);
    }
    close(in[0]), close(out[1]), close(says[1]);
    D.in = in[1], D.out = out[0], D.says = says[0];
    fcntl(D.out, F_SETPIPE_SZ, 1 << 20);
    uint8_t head[32] = "DKIF";
    head[6] = sizeof head;
    memcpy(head + 8, O.codec ? "HEVC" : "H264", 4);
    U32(head, 16) = 1000, U32(head, 20) = 1;
    return write(D.in, head, sizeof head) == sizeof head ? 0 : -1;
}

static int write_all(const void *data, size_t n) {
    for (const char *at = data; n;) {
        const ssize_t k = write(D.in, at, n);
        if (k < 0 && errno == EINTR) continue;
        if (k <= 0) return -1;
        at += k, n -= (size_t)k;
    }
    return 0;
}

static int read_all(uint8_t *to, size_t n) {
    while (n) {
        const ssize_t k = read(D.out, to, n);
        if (k < 0 && errno == EINTR) continue;
        if (k <= 0) return -1;
        to += k, n -= (size_t)k;
    }
    return 0;
}

/* The next line that ffmpeg says, NULL: none in that time. */
static const char *said(int64_t until) {
    static char out[sizeof D.line];
    for (;;) {
        char *end = memchr(D.line, '\n', D.line_len);
        if (!end && D.line_len == sizeof D.line) D.line_len = 0; /* a long one: nothing we read */
        if (end) {
            const size_t n = (size_t)(end - D.line);
            memcpy(out, D.line, n);
            out[n] = 0;
            memmove(D.line, end + 1, D.line_len -= n + 1);
            return out;
        }
        const int64_t left = until - now_us();
        struct pollfd p = { .fd = D.says, .events = POLLIN };
        if (left <= 0 || poll(&p, 1, (int)(left / 1000) + 1) <= 0) return NULL;
        const ssize_t k = read(D.says, D.line + D.line_len, sizeof D.line - D.line_len);
        if (k <= 0) return NULL;
        D.line_len += (size_t)k;
    }
}

static const char *in_folder(const char *name, char path[200]) {
    const char *folder = getenv("TGEMU_DISPLAY");
    snprintf(path, 200, "%s/%s", folder && *folder ? folder : "/dev/display", name);
    return path;
}

static uint32_t align_up(uint32_t v, uint32_t to) { return (v + to - 1) / to * to; }

/* Puts the picture of one buffer into a free one of the program's. 0: whole. */
static int decode(void *stream, void *picture, uint64_t number) {
    void *from, *to;
    const uint32_t len = U32(stream, LEN), room_w = U32(picture, WIDTH), room_h = U32(picture, HEIGHT);
    duss_hal_mem_map(*(void **)((char *)stream + MEM), &from);
    duss_hal_mem_map(*(void **)((char *)picture + MEM), &to);
    U32(picture, SIZE) = U32(picture, SIZE_2) = 0;
    U64(picture, PTS) = U64(stream, STREAM_PTS);
    struct __attribute__((packed)) {
        uint32_t len;
        uint64_t pts;
    } head = { len, number * STEP };
    if (write_all(&head, sizeof head) || write_all(from, len)) return -1;
    const int64_t until = now_us() + (number ? LOST_MS : START_MS) * 1000;
    int damaged = 0;
    for (const char *line; (line = said(until));) {
        const char *pts = strstr(line, " pts:"), *size = strstr(line, " s:");
        damaged |= strstr(line, "concealing") != NULL;
        unsigned w, h;
        if (!pts || !size || sscanf(size, " s:%ux%u", &w, &h) != 2) continue;
        static uint8_t skipped[8192];
        const int right = strtoull(pts + 5, NULL, 10) == number * STEP;
        const int fits = right && w == room_w && h <= align_up(room_h, 16) && w <= sizeof skipped;
        const uint32_t stride = align_up(align_up(w, 16), D.align ? D.align : 64);
        for (uint32_t y = 0; y < h + h / 2; y++)
            if (read_all(fits ? (uint8_t *)to + (size_t)y * stride : skipped, w)) return -1;
        if (!right) continue; /* one that came too late */
        if (!fits) fprintf(stderr, "stand-in decoder: %ux%u does not fit the buffers for %ux%u\n", w, h, room_w, room_h);
        if (!fits || damaged) return 0;
        U32(picture, FORMAT) = 2, U32(picture, HEIGHT) = h, U32(picture, STRIDE) = U32(picture, STRIDE_2) = stride;
        U32(picture, LINES) = h, U32(picture, LINES_2) = h / 2, U32(picture, OFFSET_2) = stride * h;
        U32(picture, SIZE) = stride * h, U32(picture, SIZE_2) = stride * h / 2;
        return 0;
    }
    return waitpid(D.child, NULL, WNOHANG) ? -1 : 0;
}

/* The file "decoder" of the display's folder: whether this PC keeps up with 100 pictures a second. */
static void tell(unsigned pictures, unsigned slow) {
    char path[200];
    FILE *f = fopen(in_folder("decoder", path), "we");
    if (!f) return;
    fprintf(f, "pictures=%u slow=%u\n", pictures, slow);
    fclose(f);
}

static void *work(void *arg) {
    (void)arg;
    sigset_t pipes;
    sigemptyset(&pipes), sigaddset(&pipes, SIGPIPE);
    pthread_sigmask(SIG_BLOCK, &pipes, NULL);
    unsigned pictures = 0, slow = 0;
    for (uint64_t number = 0;; number++) {
        pthread_mutex_lock(&D.mu);
        while (!D.over && !(D.streams && D.pictures)) pthread_cond_wait(&D.changed, &D.mu);
        if (D.over) break;
        void *stream = D.stream[0], *picture = D.picture[0];
        memmove(D.stream, D.stream + 1, (size_t)--D.streams * sizeof *D.stream);
        memmove(D.picture, D.picture + 1, (size_t)--D.pictures * sizeof *D.picture);
        pthread_mutex_unlock(&D.mu);
        const int64_t began = now_us();
        if (O.begins) O.begins(O.user[1], picture);
        if (decode(stream, picture, number)) {
            fprintf(stderr, "stand-in decoder: ffmpeg ended\n");
            if (O.error) O.error(O.user[3], picture, 1);
            return NULL;
        }
        const double mbit = U32(stream, LEN) * 8 * 100 / 1e6;
        const int64_t left = began + (int64_t)(D.decode_us > 0 ? D.decode_us : 2600 + 20 * mbit) - now_us();
        if (left > 0) usleep((useconds_t)left);
        pictures++, slow += now_us() - began > SLOW_US;
        if (pictures % 50 == 0) tell(pictures, slow);
        O.empty(O.user[0], stream);
        O.full(O.user[2], picture);
    }
    pthread_mutex_unlock(&D.mu);
    return NULL;
}

static int vdec_open(const void *cfg) {
    O = *(const opening *)cfg;
    return O.codec > 1 || !O.empty || !O.full ? -1 : 0;
}

static int vdec_start(const void *cfg) {
    memcpy(&D.align, (const char *)cfg + 0x20, 4);
    char path[200], line[200] = "";
    const char *at;
    FILE *f = fopen(in_folder("settings", path), "re");
    if (f) {
        if (fgets(line, sizeof line, f) && (at = strstr(line, "decode_us="))) D.decode_us = atof(at + 10);
        fclose(f);
    }
    if (start_ffmpeg()) return -1;
    pthread_t t;
    if (pthread_create(&t, NULL, work, NULL)) return -1;
    return pthread_detach(t);
}

static int vdec_stop(void) {
    pthread_mutex_lock(&D.mu);
    D.over = 1;
    pthread_cond_broadcast(&D.changed);
    pthread_mutex_unlock(&D.mu);
    if (D.child > 0) kill(D.child, SIGKILL);
    return 0;
}

EXPORT const vdec_calls tgemu_vdec = { vdec_open, vdec_start, vdec_stop };
EXPORT int duss_hal_attach_vdec(void) { return 0; }
EXPORT int duss_hal_detach_vdec(void) { return 0; }

/* {picture, NULL} gives an output buffer back, {NULL, stream} hands a picture's stream over. */
EXPORT int duss_hal_vdec_decstrm(void *vdec, void *request) {
    (void)vdec;
    void **r = request;
    int full = 0;
    pthread_mutex_lock(&D.mu);
    if (r[0] && !(full = D.pictures == BUFFERS)) D.picture[D.pictures++] = r[0];
    if (r[1] && !(full |= D.streams == BUFFERS)) D.stream[D.streams++] = r[1];
    pthread_cond_broadcast(&D.changed);
    pthread_mutex_unlock(&D.mu);
    return full ? -1 : 0;
}
