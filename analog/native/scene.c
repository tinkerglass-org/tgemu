/* SPDX-License-Identifier: AGPL-3.0-or-later */
/* What a camera on a stored flight sees, field after field, and what is in the way.
 *
 *   scene FLIGHT OUT FIELD_SECONDS PAL TILT LIGHT    camera_field after camera_field, over the whole flight
 *   scene loss < "EAST NORTH UP" lines               dB lost between there and the pilot, a line each
 *   scene house NEAR FAR                             a tall house that far from home: middle, base, half sizes, height
 * FLIGHT: 8 doubles each, s, east, north, up, w x y z (world from body, front right down). */
#define main camera_main
#include "camera/camera.c"
#undef main

#include "sender.h"
#include "walls.h"

static void field_of(camera_field *to, int rows, int second) {
#pragma omp parallel for
    for (int r = 0; r < rows; r++) {
        const float y = ((float)(2 * r + second) + 0.5f) * VIDEO_H / (float)(2 * rows);
        const int j = y >= VIDEO_H - 1 ? VIDEO_H - 2 : (int)y;
        for (int x = 0; x < FIELD_COLS; x++) {
            const uint8_t *p = rgb[j][x * VIDEO_W / FIELD_COLS], *q = rgb[j + 1][x * VIDEO_W / FIELD_COLS];
            const int R = p[0] + q[0], G = p[1] + q[1], B = p[2] + q[2];
            to->y[r][x] = (uint8_t)(16 + ((66 * R + 129 * G + 25 * B + 256) >> 9));
            if (x & 1) continue;
            to->cb[r][x / 2] = (uint8_t)(128 + ((-38 * R - 74 * G + 112 * B + 256) >> 9));
            to->cr[r][x / 2] = (uint8_t)(128 + ((112 * R - 94 * G - 18 * B + 256) >> 9));
        }
    }
}

int main(int argc, char **argv) {
    float p[3], out[6];
    const float ear[3] = { 0, 0, 1.7f };
    walls_ready();
    if (argc == 2 && !strcmp(argv[1], "loss")) {
        while (scanf("%f %f %f", &p[0], &p[1], &p[2]) == 3) printf("%.2f\n", walls_loss(ear, p));
        return 0;
    }
    if (argc == 4 && !strcmp(argv[1], "house")) {
        if (!walls_house((float)atof(argv[2]), (float)atof(argv[3]), out)) return 1;
        printf("%f %f %f %f %f %f\n", out[0], out[1], 0.0, out[3], out[4], out[5]);
        return 0;
    }
    if (argc != 7) return 2;
    FILE *in = fopen(argv[1], "rb"), *to = fopen(argv[2], "wb");
    if (!in || !to) return 1;
    fseek(in, 0, SEEK_END);
    const long n = ftell(in) / 64;
    rewind(in);
    double *f = malloc((size_t)n * 64);
    if (fread(f, 64, (size_t)n, in) != (size_t)n) return 1;
    const double every = atof(argv[3]), step = f[8] - f[0];
    const int pal = atoi(argv[4]), rows = pal ? 288 : 243;
    const hh_q body_cam = hh_cam_q((float)atof(argv[5]) * HH_RAD);
    static camera_field one;
    ready();
    for (long k = 0; (double)k * every < f[8 * (n - 1)] - 0.1; k++) {
        const double t = (double)k * every;
        span o = { .n = 0 };
        for (long i = (long)fmax(0, (t - READOUT - f[0]) / step); i < n && o.n < 16; i++) {
            const double *s = f + 8 * i;
            o.s[o.n++] =
                (state){ s[0], { (float)s[1], (float)s[2], (float)s[3] }, { (float)s[4], (float)s[5], (float)s[6], (float)s[7] }, 0, 0 };
        }
        render(&o, t, body_cam, (float)atof(argv[6]));
        field_of(&one, rows, (int)(k & 1));
        fwrite(&one, sizeof one, 1, to);
    }
    return fclose(to) != 0;
}
