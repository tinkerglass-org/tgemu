/* SPDX-License-Identifier: AGPL-3.0-or-later */
/* The Analog mod's own viewer (view/view.c, whole and unchanged) fed by the made-up air one frame after the other, as fast as this PC can
 * and the same every time: no clock, no panel. What it decoded is held against the same flight without noise.
 *
 *   bench -v FIELDS [-p FLIGHT] [-c analog.conf] [-a "key=value ..."] [-e EVENTS] [-t SECONDS] -o DIR
 *         [-R] keep every field as a reference (DIR/ref)   [-r FILE] compare with one   [-s "SECONDS ..."] pictures   [-V] half size NV12 on standard output
 *         [-i FILE.iqp] a capture instead of the air        [-w FILE.iqp] writes the frames too
 *
 * FIELDS: camera_field after camera_field. FLIGHT: 8 doubles each, s, east, north, up, w x y z. EVENTS: lines "SECONDS key=value ...", with
 * channel=MHz for the goggles' own. DIR/fields.bin: a `row` for each field shown, DIR/lines.bin: a `line` about every second line. */
#include "fm_cvbs_demod.h"
static int seen(fm_cvbs_demod_t *d, const uint8_t *ph, uint32_t n);
#define fm_cvbs_process_phase8 seen
#define main                   view_main
#include "view/view.c"
#undef main
#undef fm_cvbs_process_phase8

#include <sys/mman.h>
#include <sys/stat.h>

#include "air.h"
#include "walls.h"

typedef struct {
    float t, field, luma, clicks, colour, colour_seen, clear, noise, on_time, weak, locked, cn, dbm, metres, wall, null, gain, height, pal,
        shift;
} row;
typedef struct {
    float field, line, truth, phase;
} line;

static struct {
    const camera_field *fields;
    size_t n_fields;
    const double *flight;
    size_t n_flight;
    FILE *rows, *lines, *keep, *iq;
    const uint8_t *ref;
    size_t n_ref;
    double shots[64];
    int n_shots, shot;
    int video, silent;
    const char *dir;
    double now;
    int left; /* samples of the block the decoder has not seen */
    uint64_t index[FIELDS];
    row at[FIELDS];
    unsigned jumps, steps, on_time, all;
    uint64_t cost[2];
} B;

#define REF_BYTES (FIELD_H * FIELD_W * 2)

/* ---- the stand-ins for what view.c gets from the goggles */
void radio_gain(int db) { air_gain(db); }
void radio_gain_again(int db) { air_gain(db); }
void radio_fields(uint32_t run, uint32_t at, uint32_t len) { (void)run, (void)at, (void)len; }
void radio_stats(radio_stats_t *s) { memset(s, 0, sizeof *s); }
int radio_open(void) { return -1; }
int radio_tune(int mhz) {
    air_tune(mhz);
    return 0;
}
int radio_start(int antennas, uint32_t flags) {
    (void)antennas, air_start(flags, g_gain);
    return 0;
}
radio_frame_t *radio_next(int ms) {
    (void)ms;
    return NULL;
}
void radio_done(void) {}
void radio_direct(void (*take)(radio_frame_t *)) { (void)take; }
int radio_small(void) { return 1; }
void radio_stop(void) {}
void radio_close(void) {}
uint64_t now_us(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (uint64_t)t.tv_sec * 1000000 + (uint64_t)t.tv_nsec / 1000;
}

static uint8_t g_y[PIC_H * PIC_WIDE], g_uv[PIC_H / 2 * PIC_WIDE];
static screen_buf_t g_buf = { g_y, g_uv, PIC_WIDE };
int screen_open(int w, int h, int (*wait)(void)) {
    (void)w, (void)h, (void)wait;
    return 0;
}
screen_buf_t *screen_get(void) { return &g_buf; }
screen_buf_t *screen_front(void) { return NULL; }
void screen_put_back(screen_buf_t *b) { (void)b; }
void screen_rows(screen_buf_t *b, int a, int z) { (void)b, (void)a, (void)z; }
int screen_vsync(void) { return -1; }
int screen_timing(int *h, int *v) {
    (void)h, (void)v;
    return -1;
}
#ifdef TGEMU_ANALOG_UPSTREAM
int screen_stop(int h, int v) {
#else
int screen_stop(int h, int v, int pal) {
    (void)pal;
#endif
    (void)h, (void)v;
    return -1;
}
int screen_start(void) { return -1; }
void screen_stats(screen_stats_t *s) { memset(s, 0, sizeof *s); }
void screen_close(void) {}
int screen_back(void) { return 0; }

static void save(const char *name, const void *p, size_t n) {
    char path[512];
    snprintf(path, sizeof path, "%s/%s", B.dir, name);
    FILE *f = fopen(path, "wb");
    if (f) fwrite(p, 1, n, f), fclose(f);
}

static void compare(const field_t *f, const uint8_t *ref, row *r) {
    const uint8_t *const c0 = ref + FIELD_H * FIELD_W;
    double sum = 0, cc = 0, rr = 0, ss = 0;
    int dots = 0, n = 0;
    for (int l = 4; l < f->h - 4; l++) {
        const uint8_t *a = f->y[l], *b = ref + l * FIELD_W;
        int run = 0;
        for (int x = 12; x < FIELD_W - 12; x++) {
            const int d = a[x] - b[x];
            sum += d * d, n++;
            /* a dot: far off, and its own row beside it is not */
            const int far = abs(d) > 45 && abs(a[x - 6] - b[x - 6]) < 25 + abs(d) / 3 && abs(a[x + 6] - b[x + 6]) < 25 + abs(d) / 3;
            dots += far && !run, run = far;
        }
        for (int p = 0; p < 2; p++)
            for (int x = 6; x < FIELD_W / 2 - 6; x += 2) {
                const double u = f->c[p][l][x] - 128.0, v = c0[(p * FIELD_H + l) * FIELD_W / 2 + x] - 128.0;
                cc += u * v, rr += v * v, ss += u * u;
            }
    }
    r->luma = (float)sqrt(sum / n), r->clicks = (float)dots, r->colour = rr > 0 ? (float)(cc / rr) : 0,
    r->colour_seen = (float)sqrt(rr / n);
    (void)ss;
}

int screen_push(screen_buf_t *b) {
    const unsigned i = P.taken % FIELDS;
    const field_t *f = &P.f[i];
    row r = B.at[i];
    static uint8_t mine[REF_BYTES];
    if (B.keep) {
        memcpy(mine, f->y, sizeof f->y), memcpy(mine + sizeof f->y, f->c, sizeof f->c);
        fseek(B.keep, (long)B.index[i] * REF_BYTES, SEEK_SET);
        fwrite(mine, 1, sizeof mine, B.keep);
    }
    if (B.ref && B.index[i] < B.n_ref) compare(f, B.ref + B.index[i] * REF_BYTES, &r);
    if (B.rows) fwrite(&r, sizeof r, 1, B.rows);
    if (B.shot < B.n_shots && r.t >= B.shots[B.shot]) {
        char name[64];
        snprintf(name, sizeof name, "%06.2f.nv12", B.shots[B.shot++]);
        static uint8_t all[PIC_W * PIC_H * 3 / 2];
        for (int y = 0; y < PIC_H; y++) memcpy(all + y * PIC_W, b->y + y * b->stride, PIC_W);
        for (int y = 0; y < PIC_H / 2; y++) memcpy(all + (PIC_H + y) * PIC_W, b->uv + y * b->stride, PIC_W);
        save(name, all, sizeof all);
    }
    if (B.video) {
        static uint8_t half[720 * 540 * 3 / 2];
        for (int y = 0; y < 540; y++)
            for (int x = 0; x < 720; x++) {
                const uint8_t *p = b->y + 2 * y * b->stride + 2 * x;
                half[y * 720 + x] = (uint8_t)((p[0] + p[1] + p[b->stride] + p[b->stride + 1] + 2) / 4);
            }
        for (int y = 0; y < 270; y++)
            for (int x = 0; x < 360; x++) memcpy(half + (540 + y) * 720 + 2 * x, b->uv + 2 * y * b->stride + 4 * x, 2);
        fwrite(half, 1, sizeof half, stdout);
    }
    return 0;
}

/* ---- the decoder's lines against the camera's */
static int seen(fm_cvbs_demod_t *d, const uint8_t *ph, uint32_t n) {
    const int ends = fm_cvbs_process_phase8(d, ph, n);
    B.left -= (int)n;
    if (B.silent) {
        if (ends > 0 && V.f)
            B.index[V.slot] = (uint64_t)(B.now * 59.94006),
            B.at[V.slot] = (row){ .t = (float)B.now,
                                  .on_time = 100.0f * (float)(d->hsync_on_time - B.on_time) / (float)(d->line_ctr - B.all + 1),
                                  .weak = (float)d->wk,
                                  .clear = V.jumps * 100ull < V.steps * (uint64_t)NOISE_CLEAR,
                                  .height = (float)V.f->h,
                                  .locked = (float)d->br.on,
                                  .noise = V.steps ? 100.0f * (float)V.jumps / (float)V.steps : 0 },
            B.on_time = d->hsync_on_time, B.all = d->line_ctr;
        return ends;
    }
    const double back = B.left + d->ph_pend_n + d->vb_len - (double)d->line_start;
    double at, whole;
    uint64_t field;
    air_line(back, &at, &whole, &field);
    const line l = { (float)field, (float)d->cur_line, (float)at, (float)(whole - floor(whole)) };
    if (B.lines && !ends) fwrite(&l, sizeof l, 1, B.lines);
    if (ends > 0 && V.f) {
        air_line(back + 120 * 976, &at, &whole, &field);
        air_state s;
        air_look(&s);
        const unsigned lines = d->hsync_count - V.hsync0;
        float best = -300;
        for (int a = 0; a < 4; a++) best = fmaxf(best, s.dbm[a]);
        B.index[V.slot] = field;
        B.at[V.slot] =
            (row){ .t = (float)B.now,
                   .field = (float)field,
                   .clear = lines > 200 && V.jumps * 100ull < V.steps * (uint64_t)NOISE_CLEAR,
                   .noise = V.steps ? 100.0f * (float)V.jumps / (float)V.steps : 0,
                   .on_time = 100.0f * (float)(d->hsync_on_time - B.on_time) / (float)(d->line_ctr - B.all + !(d->line_ctr - B.all)),
                   .weak = (float)d->wk,
                   .locked = (float)(d->br.on),
                   .cn = s.cn_db,
                   .dbm = best,
                   .metres = s.metres,
                   .wall = s.wall_db,
                   .null = s.null_db,
                   .gain = (float)s.gain,
                   .height = (float)V.f->h,
                   .pal = d->detected_std == CVBS_STD_PAL,
                   .shift = (float)d->v_locked + 2 * (float)d->hsync_locked };
        B.on_time = d->hsync_on_time, B.all = d->line_ctr;
    }
    return ends;
}

/* ---- the drone */
static const camera_field *look(void *arg, uint64_t field, double t) {
    (void)arg, (void)t;
    return &B.fields[B.n_fields > 2 ? (field < B.n_fields ? field : B.n_fields - 1) : field % B.n_fields];
}
static void place(double t, air_place *p) {
    if (!B.n_flight) {
        *p = (air_place){ { 0, 20, 5 }, { 0, 0.7071f, 0.7071f, 0 } };
        return;
    }
    const double step = B.flight[8] - B.flight[0], x = fmax(0, fmin((double)B.n_flight - 1.001, (t - B.flight[0]) / step));
    const double *a = B.flight + 8 * (size_t)x, *b = a + 8, k = x - floor(x);
    double side = 0, len = 0;
    for (int i = 0; i < 4; i++) side += a[4 + i] * b[4 + i];
    for (int i = 0; i < 3; i++) p->p[i] = (float)(a[1 + i] + k * (b[1 + i] - a[1 + i]));
    double q[4];
    for (int i = 0; i < 4; i++) q[i] = a[4 + i] + k * ((side < 0 ? -b[4 + i] : b[4 + i]) - a[4 + i]), len += q[i] * q[i];
    for (int i = 0; i < 4; i++) p->q[i] = (float)(q[i] / sqrt(len));
}

static const void *map(const char *path, size_t *bytes) {
    const int fd = open(path, O_RDONLY);
    struct stat st;
    if (fd < 0 || fstat(fd, &st)) {
        perror(path);
        exit(1);
    }
    const void *p = mmap(NULL, (size_t)st.st_size, PROT_READ, MAP_SHARED, fd, 0);
    close(fd);
    *bytes = (size_t)st.st_size;
    return p;
}

static void words(char *text, air_conf *c) {
    for (char *w = strtok(text, " \n"); w; w = strtok(NULL, " \n")) {
        char *v = strchr(w, '=');
        if (!v) {
            fprintf(stderr, "no value in %s\n", w);
            exit(2);
        }
        *v++ = 0;
        if (!strcmp(w, "channel")) air_tune(atof(v));
        else if (air_word(c, w, v)) {
            fprintf(stderr, "no setting %s\n", w);
            exit(2);
        }
    }
}

static void settings(const char *path, uint32_t *flags) {
    static analog_settings_t set;
    settings_read(path, &set);
#ifdef TGEMU_ANALOG_UPSTREAM
    settings_apply(&set, &D.despike, &D.steady_black, &g_calm, &g_lowpass, &g_follow, &D.flywheel, &g_hold_lost, &g_grain);
    D.xc_on = set.cross_colour; /* as view.c's main() sets it, which is not run here */
#else
    settings_apply(&set, &D.despike, &D.steady_black, &g_calm, &g_lowpass, &g_follow, &D.flywheel, &g_hold_lost, &g_picture_calm,
                   &D.chroma_lp, &D.film, &D.tune);
#endif
    D.no_weak = !set.weak_picture;
    D.late_core = g_calm;
    *flags = (set.wide ? RADIO_FLAGS_20 : RADIO_FLAGS) |
             (set.combine == 2 ? IQP_F_FOUR
              : set.combine    ? IQP_F_COMBINE
                               : 0u) |
             (set.combine == 2 && set.cp_offload ? IQP_F_CP_OFFLOAD : 0u) | IQP_F_FAST_GAIN;
    __atomic_store_n(&g_mrc4_dc, set.wide ? 3 : 2, __ATOMIC_RELAXED);
}

static void one(radio_frame_t *r) {
    frame_in(r);
    while (C.rd != C.wr) {
        B.left = C.b[C.rd % BLOCKS].n;
        decode(&C.b[C.rd % BLOCKS]);
        C.rd++;
    }
    /* the scaler keeps up: at most the field that grows is not on the screen */
    for (;;) {
        pthread_mutex_lock(&P.mu);
        const int done = P.begun - P.taken <= (V.f != NULL);
        pthread_mutex_unlock(&P.mu);
        if (done) return;
        usleep(20);
    }
}

int main(int argc, char **argv) {
    const char *fields = NULL, *flight = NULL, *conf = "/nonexistent", *ref = NULL, *in = NULL, *out = NULL;
    char *air = NULL, *shots = NULL;
    FILE *events = NULL;
    double secs = 1;
    int keep = 0;
    for (int c; (c = getopt(argc, argv, "v:p:c:a:e:t:o:r:s:i:w:RV")) != -1;) {
        if (c == 'v') fields = optarg;
        else if (c == 'p') flight = optarg;
        else if (c == 'c') conf = optarg;
        else if (c == 'a') air = strdup(optarg);
        else if (c == 'e') events = fopen(optarg, "r");
        else if (c == 't') secs = atof(optarg);
        else if (c == 'o') B.dir = optarg;
        else if (c == 'r') ref = optarg;
        else if (c == 's') shots = strdup(optarg);
        else if (c == 'i') in = optarg;
        else if (c == 'w') out = optarg;
        else if (c == 'R') keep = 1;
        else if (c == 'V') B.video = 1;
        else return 2;
    }
    if (!B.dir || (!fields && !in)) {
        fprintf(stderr, "bench -v FIELDS -o DIR ...: see analog/native/bench.c\n");
        return 2;
    }
    mkdir(B.dir, 0755);
    size_t bytes;
    if (fields) B.fields = map(fields, &bytes), B.n_fields = bytes / sizeof(camera_field);
    if (flight) B.flight = map(flight, &bytes), B.n_flight = bytes / 64;
    if (ref) B.ref = map(ref, &bytes), B.n_ref = bytes / REF_BYTES;
    for (char *s = shots ? strtok(shots, " ,") : NULL; s && B.n_shots < 64; s = strtok(NULL, " ,")) B.shots[B.n_shots++] = atof(s);
    char path[512];
#define OPEN(name) (snprintf(path, sizeof path, "%s/%s", B.dir, name), fopen(path, "wb"))
    B.rows = OPEN("fields.bin"), B.lines = in ? NULL : OPEN("lines.bin"), B.keep = keep ? OPEN("ref") : NULL, B.silent = in != NULL;
    if (out) B.iq = fopen(out, "wb");

    static air_conf now;
    air_defaults(&now);
    if (air) words(air, &now);
    if (!in) walls_ready(), air_init(&now, place, look, NULL);

    fm_cvbs_init(&D, RADIO_RATE, 1);
    uint32_t flags;
    settings(conf, &flags);
    g_flags = flags, g_gain = GAIN_FAST_START;
    picture_init(PIC_W, PIC_H);
    skew_init(&g_skew, PACE_SKEW, SKEW_GUESS);
    pace_init(&G.p, skew_now(&g_skew));
    if (!in) air_start(flags, g_gain);
    pthread_t th;
    pthread_create(&th, NULL, scaler, NULL);
    field_begin();

    static radio_frame_t r;
    r.body = r.u.bytes + sizeof r.u.h;
    FILE *capture = in ? fopen(in, "rb") : NULL;
    if (in && !capture) {
        perror(in);
        return 1;
    }
    char text[512] = "";
    double due = 1e18;
    if (events && fgets(text, sizeof text, events)) due = atof(text);
    while (B.now < secs) {
        int size;
        const uint64_t c0 = now_us();
        if (capture) {
            if (fread(&r.u.h, sizeof r.u.h, 1, capture) != 1) break;
#ifdef TGEMU_ANALOG_UPSTREAM
            /* iqp_payload_bytes() of the fork: upstream has no such call, and records and replays one-byte phase frames only */
            const uint32_t fm = r.u.h.fmt & IQP_FMT_MASK, n = r.u.h.n;
            const uint32_t pl = fm == IQP_FMT_IQ8X4      ? 8u * n
                                : fm == IQP_FMT_PH8X2    ? (n ? IQP_PH8X2_PRELUDE : 0) + 2u * n
                                : fm == IQP_FMT_IQ8_MRC4 ? (n ? IQP_IQ8_MRC4_PRELUDE : 0) + 2u * n
                                                         : n;
#else
            const uint32_t pl = iqp_payload_bytes(r.u.h.fmt, r.u.h.n);
#endif
            if (pl > sizeof r.u.bytes - sizeof r.u.h || fread(r.u.bytes + sizeof r.u.h, 1, pl, capture) != pl) break;
            r.gain = 0, r.led = 1;
            B.now += (double)(r.u.h.n + r.u.h.lost) / RADIO_RATE;
        } else {
            while (B.now >= due) {
                char *w = strchr(text, ' ');
                if (w) words(w, &now), air_change(&now);
                due = fgets(text, sizeof text, events) ? atof(text) : 1e18;
            }
            size = air_frame(r.u.bytes, &r.gain, &r.led, &r.gain_epoch);
            if (B.iq) fwrite(r.u.bytes, 1, (size_t)size, B.iq);
            B.now = air_time();
        }
        r.t_us = (uint64_t)(B.now * 1e6);
        r.pos += r.u.h.lost;
        const uint64_t c1 = now_us();
        one(&r);
        B.cost[0] += c1 - c0, B.cost[1] += now_us() - c1;
        r.pos += r.u.h.n;
    }
    fprintf(stderr, "%.3f s of air %.2f, decoder and picture %.2f\n", B.now, B.cost[0] / 1e6, B.cost[1] / 1e6);
    if (B.iq) fclose(B.iq);
    if (B.keep) fclose(B.keep);
    fclose(B.rows);
    if (B.lines) fclose(B.lines);
    fflush(NULL);
    _exit(0);
}
