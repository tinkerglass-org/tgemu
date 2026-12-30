/* SPDX-License-Identifier: AGPL-3.0-or-later */
/* The Analog mod's viewer as the goggles run it, its own main() and threads, with the made-up air for a radio and shared memory for a panel.
 *
 *   analog_live RUN_FOLDER     (then in it: `air`, key=value lines for the air and channel=MHz; `analog/analog.conf`, the mod's settings) */
#include "tg_contract.h"
#undef TG_PATH_CONFIG
#define TG_PATH_CONFIG "analog"
#define main           view_main
#include "view/view.c"
#undef main

#include <sys/prctl.h>
#include <sys/stat.h>

#define STB_IMAGE_WRITE_IMPLEMENTATION
#define STBI_WRITE_NO_STDIO
#include "stb_image_write.h"

#include "air.h"
#define now_us video_now_us
#include "live.h"
#undef now_us
#include "walls.h"

#define BEHIND 60000 /* us: the camera's picture is drawn by then */
#define LATE   200000

static video *V_;
static raw_pictures *R_;
static seen_picture *S_;
static int64_t g_zero; /* the monotonic clock at the air's 0 */

/* ---- the drone and its camera */
static void place(double t, air_place *p) {
    const int64_t at = g_zero + (int64_t)(t * 1e6);
    const uint32_t newest = __atomic_load_n(&V_->newest, __ATOMIC_ACQUIRE);
    const video_slot *a = NULL, *b = NULL;
    for (uint32_t n = newest; n && n + 12 > newest; n--) {
        const video_slot *s = &V_->slot[n % VIDEO_SLOTS];
        if (s->number != n) break;
        a = s;
        if (s->taken_us <= at) break;
        b = s;
    }
    if (!a) {
        *p = (air_place){ { 0, 5, 1 }, { 0, 0.7071f, 0.7071f, 0 } };
        return;
    }
    if (!b || b->taken_us <= a->taken_us) b = a;
    const float k = b == a ? 0 : (float)fmax(0, fmin(1, (double)(at - a->taken_us) / (double)(b->taken_us - a->taken_us)));
    float side = 0, len = 0;
    for (int i = 0; i < 4; i++) side += a->mid_body[i] * b->mid_body[i];
    for (int i = 0; i < 3; i++) p->p[i] = a->mid_from[i] + k * (b->mid_from[i] - a->mid_from[i]);
    for (int i = 0; i < 4; i++)
        p->q[i] = a->mid_body[i] + k * ((side < 0 ? -b->mid_body[i] : b->mid_body[i]) - a->mid_body[i]), len += p->q[i] * p->q[i];
    for (int i = 0; i < 4; i++) p->q[i] /= sqrtf(len);
}

static const camera_field *look(void *arg, uint64_t field, double t) {
    static camera_field f[2];
    static uint32_t had[2];
    (void)arg, (void)t;
    /* the newest: the camera's clock is its own */
    const uint32_t n = __atomic_load_n(&R_->newest, __ATOMIC_ACQUIRE);
    const raw_slot *s = &R_->slot[n % RAW_SLOTS];
    camera_field *const to = &f[field & 1];
    if (n == had[field & 1]) return to;
    had[field & 1] = n;
    const int rows = air_now()->standard ? 288 : 243, second = (int)(field & 1);
    for (int r = 0; r < rows; r++) {
        const float y = ((float)(2 * r + second) + 1) * VIDEO_H / (float)(2 * rows);
        const int j = y >= VIDEO_H - 1 ? VIDEO_H - 2 : (int)y;
        for (int x = 0; x < FIELD_COLS; x++) {
            const int c = x * VIDEO_W / FIELD_COLS;
            const uint8_t *p = s->rgb[j][c], *q = s->rgb[j + 1][c];
            const int R = p[0] + q[0], G = p[1] + q[1], B = p[2] + q[2];
            to->y[r][x] = (uint8_t)(16 + ((66 * R + 129 * G + 25 * B + 256) >> 9));
            if (x & 1) continue;
            to->cb[r][x / 2] = (uint8_t)(128 + ((-38 * R - 74 * G + 112 * B + 256) >> 9));
            to->cr[r][x / 2] = (uint8_t)(128 + ((112 * R - 94 * G - 18 * B + 256) >> 9));
        }
    }
    return to;
}

/* ---- the radio */
#define FRAMES 32 /* 4 ms */
static struct {
    pthread_mutex_t mu;
    pthread_cond_t cv;
    radio_frame_t f[FRAMES];
    int64_t at[FRAMES];
    unsigned made, taken;
    void (*direct)(radio_frame_t *);
    pthread_t th, make;
    int on, quit;
    uint32_t flags;
    radio_stats_t st;
    air_conf conf;
    int channel;
    char capture[400]; /* an .iqp recording instead of the air, replayed by view/view.c */
    time_t read;
} Q_ = { .mu = PTHREAD_MUTEX_INITIALIZER, .cv = PTHREAD_COND_INITIALIZER };

static void words_read(void) {
    struct stat st;
    if (stat("air", &st) || st.st_mtim.tv_sec * 1000 + st.st_mtim.tv_nsec / 1000000 == Q_.read) return;
    Q_.read = st.st_mtim.tv_sec * 1000 + st.st_mtim.tv_nsec / 1000000;
    FILE *f = fopen("air", "r");
    char line[128];
    air_conf c;
    air_defaults(&c);
    while (f && fgets(line, sizeof line, f)) {
        char *v = strchr(line, '=');
        if (!v) continue;
        *v++ = 0, v[strcspn(v, "\n")] = 0;
        if (!strcmp(line, "channel")) Q_.channel = atoi(v);
        else if (!strcmp(line, "capture")) snprintf(Q_.capture, sizeof Q_.capture, "%s", v);
        else if (air_word(&c, line, v)) fprintf(stderr, "air: no setting %s\n", line);
    }
    if (f) fclose(f);
    Q_.conf = c;
}

/* Makes frames ahead of their time, on a thread of its own: what the mod does with one takes a third of a core */
static void *maker(void *arg) {
    (void)arg;
    prctl(PR_SET_NAME, "air");
    uint32_t pos = 0;
    while (!Q_.quit) {
        pthread_mutex_lock(&Q_.mu);
        while (Q_.made - Q_.taken >= FRAMES && !Q_.quit) pthread_cond_wait(&Q_.cv, &Q_.mu);
        pthread_mutex_unlock(&Q_.mu);
        const time_t was = Q_.read;
        if (Q_.made % 8 == 0) words_read();
        if (Q_.read != was) air_change(&Q_.conf);
        radio_frame_t *r = &Q_.f[Q_.made % FRAMES];
        air_frame(r->u.bytes, &r->gain, &r->led, &r->gain_epoch);
        pos += r->u.h.lost;
        r->body = r->u.bytes + sizeof r->u.h, r->pos = pos, r->run = 1;
        pos += r->u.h.n;
        Q_.at[Q_.made % FRAMES] = (int64_t)(air_time() * 1e6);
        pthread_mutex_lock(&Q_.mu);
        Q_.made++;
        pthread_cond_broadcast(&Q_.cv);
        pthread_mutex_unlock(&Q_.mu);
    }
    return NULL;
}

/* The next frame when its time has come; NULL after `ms` */
static radio_frame_t *due(int ms) {
    const int64_t until = (int64_t)now_us() + ms * 1000;
    pthread_mutex_lock(&Q_.mu);
    while (Q_.made == Q_.taken && !Q_.quit && (int64_t)now_us() < until) {
        struct timespec ts;
        clock_gettime(CLOCK_REALTIME, &ts);
        ts.tv_nsec += 20000000, ts.tv_sec += ts.tv_nsec / 1000000000, ts.tv_nsec %= 1000000000;
        pthread_cond_timedwait(&Q_.cv, &Q_.mu, &ts);
    }
    const int have = Q_.made != Q_.taken;
    pthread_mutex_unlock(&Q_.mu);
    if (!have) return NULL;
    radio_frame_t *r = &Q_.f[Q_.taken % FRAMES];
    const int64_t at = Q_.at[Q_.taken % FRAMES];
    const int64_t late = (int64_t)now_us() - BEHIND - g_zero - at;
    if (late > LATE) g_zero += late, Q_.st.overruns++, fprintf(stderr, "air: %.0f ms late, goes on from now\n", (double)late / 1e3);
    for (int64_t d; (d = g_zero + BEHIND + at - (int64_t)now_us()) > 300;) usleep((useconds_t)d);
    r->t_us = now_us();
    Q_.st.frames++;
    return r;
}

static void *reader(void *arg) {
    (void)arg;
    prctl(PR_SET_NAME, "radio");
    while (!Q_.quit) {
        void (*direct)(radio_frame_t *) = __atomic_load_n(&Q_.direct, __ATOMIC_ACQUIRE);
        if (!direct) {
            usleep(1000);
            continue;
        }
        radio_frame_t *r = due(100);
        if (r) direct(r), radio_done();
    }
    void (*direct)(radio_frame_t *) = __atomic_load_n(&Q_.direct, __ATOMIC_ACQUIRE);
    if (direct) direct(NULL);
    return NULL;
}

int radio_open(void) { return 0; }
int radio_tune(int mhz) {
    air_tune(mhz);
    return 0;
}
void radio_gain(int db) {
    if (Q_.on) air_gain(db);
}
void radio_gain_again(int db) { radio_gain(db); }
void radio_fields(uint32_t run, uint32_t at, uint32_t len) { (void)run, (void)at, (void)len; }
void radio_stats(radio_stats_t *s) { *s = Q_.st; }
int radio_start(int antennas, uint32_t flags) {
    (void)antennas;
    Q_.flags = flags, Q_.quit = 0, Q_.on = 1;
    air_start(flags, g_gain);
    if (!g_zero) g_zero = (int64_t)now_us() - BEHIND + 20000 - (int64_t)(air_time() * 1e6);
    return pthread_create(&Q_.make, NULL, maker, NULL) || pthread_create(&Q_.th, NULL, reader, NULL) ? -1 : 0;
}
radio_frame_t *radio_next(int ms) { return due(ms); }
void radio_done(void) { pthread_mutex_lock(&Q_.mu), Q_.taken++, pthread_cond_broadcast(&Q_.cv), pthread_mutex_unlock(&Q_.mu); }
void radio_direct(void (*take)(radio_frame_t *)) { __atomic_store_n(&Q_.direct, take, __ATOMIC_RELEASE); }
int radio_small(void) { return (Q_.flags & IQP_F_CP_OFFLOAD) != 0; }
void radio_stop(void) {
    if (Q_.on) Q_.quit = 1, pthread_join(Q_.th, NULL), pthread_join(Q_.make, NULL), Q_.on = 0;
}
void radio_close(void) { radio_stop(); }
uint64_t now_us(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (uint64_t)t.tv_sec * 1000000 + (uint64_t)t.tv_nsec / 1000;
}

/* ---- the panel: every other field goes to the page while somebody looks */
static uint8_t g_y[PIC_H * PIC_WIDE], g_uv[PIC_H / 2 * PIC_WIDE], g_half[540][720][3];
static screen_buf_t g_buf = { g_y, g_uv, PIC_WIDE };
static struct {
    pthread_mutex_t mu;
    pthread_cond_t cv;
    unsigned asked;
    int w, h;
} J_ = { .mu = PTHREAD_MUTEX_INITIALIZER, .cv = PTHREAD_COND_INITIALIZER };

typedef struct {
    uint8_t *to;
    uint32_t len;
} jpeg_out;
static void jpeg_put(void *ctx, void *data, int n) {
    jpeg_out *o = ctx;
    if (o->len + (uint32_t)n <= SEEN_JPEG) memcpy(o->to + o->len, data, (size_t)n);
    o->len += (uint32_t)n;
}
static void *jpegs(void *arg) {
    (void)arg;
    static uint8_t mine[540][720][3];
    prctl(PR_SET_NAME, "jpeg");
    for (unsigned done = 0;;) {
        pthread_mutex_lock(&J_.mu);
        while (J_.asked == done) pthread_cond_wait(&J_.cv, &J_.mu);
        done = J_.asked;
        memcpy(mine, g_half, sizeof mine);
        pthread_mutex_unlock(&J_.mu);
        air_state a;
        air_look(&a);
        __atomic_fetch_add(&S_->number, 1, __ATOMIC_ACQ_REL);
        jpeg_out out = { S_->jpeg, 0 };
        stbi_write_jpg_to_func(jpeg_put, &out, 720, 540, 3, mine, 85);
        S_->len = out.len <= SEEN_JPEG ? out.len : 0;
        S_->metres = a.metres, S_->wall_db = a.wall_db, S_->null_db = a.null_db, S_->cn_db = a.cn_db, S_->gain = (float)a.gain;
        S_->dbm = fmaxf(fmaxf(a.dbm[0], a.dbm[1]), fmaxf(a.dbm[2], a.dbm[3]));
        __atomic_fetch_add(&S_->number, 1, __ATOMIC_ACQ_REL);
    }
    return NULL;
}

static inline uint8_t clip(int v) { return (uint8_t)(v < 0 ? 0 : v > 255 ? 255 : v); }
int screen_open(int w, int h, int (*wait)(void)) {
    (void)wait;
    J_.w = w, J_.h = h;
    pthread_t t;
    return pthread_create(&t, NULL, jpegs, NULL);
}
screen_buf_t *screen_get(void) { return &g_buf; }
int screen_push(screen_buf_t *b) {
    static unsigned n;
    if (n++ % 2 || now_us() - (uint64_t)V_->watched_us > 2000000 || pthread_mutex_trylock(&J_.mu)) return 0;
    for (int y = 0; y < 540; y++)
        for (int x = 0; x < 720; x++) {
            const int sx = x * J_.w / 720, sy = y * J_.h / 540;
            const uint8_t *p = b->y + sy * b->stride + sx, *c = b->uv + sy / 2 * b->stride + (sx & ~1);
            const int Y = 298 * ((p[0] + p[1] + p[b->stride] + p[b->stride + 1] + 2) / 4 - 16) + 128, u = c[0] - 128, v = c[1] - 128;
            g_half[y][x][0] = clip((Y + 459 * v) >> 8), g_half[y][x][1] = clip((Y - 55 * u - 136 * v) >> 8),
            g_half[y][x][2] = clip((Y + 541 * u) >> 8);
        }
    J_.asked++;
    pthread_cond_signal(&J_.cv);
    pthread_mutex_unlock(&J_.mu);
    return 0;
}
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

int main(int argc, char **argv) {
    if (argc != 2 || chdir(argv[1])) return 2;
    mkdir("analog", 0755), mkdir("analog/run", 0755), mkdir("analog/run/analog", 0755), mkdir("analog/run/display", 0755);
    setenv("TG_RUN_ROOT", "analog/run", 1);
    V_ = video_open("video", 0);
    R_ = shared("raw", sizeof *R_, 1), S_ = shared("seen", sizeof *S_, 1);
    if (!V_ || !R_ || !S_) return 1;
    S_->number &= ~1u;
    for (int i = 0; i < 400 && !__atomic_load_n(&R_->newest, __ATOMIC_ACQUIRE); i++) usleep(50000);
    walls_ready();
    air_defaults(&Q_.conf);
    Q_.channel = 5695;
    words_read();
    air_init(&Q_.conf, place, look, NULL);
    if (Q_.capture[0]) {
        char *args[] = { argv[0], "-r", Q_.capture, "-n", "R2", "-s", "analog/analog.status", NULL };
        return view_main(7, args);
    }
    char mhz[16];
    snprintf(mhz, sizeof mhz, "%d", Q_.channel);
    char *args[] = { argv[0], "-f", mhz, "-n", "R2", "-s", "analog/analog.status", NULL };
    return view_main(7, args);
}
