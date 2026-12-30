/* SPDX-License-Identifier: AGPL-3.0-or-later */
/* An analog camera and a video transmitter, as complex samples at SENDER_RATE around the channel the receiver is on.
 *
 * The numbers are those of real captures of a Goggles 3: deviation, burst, edges, the
 * sound carrier, the transmitter's AC coupling and its phase noise. */
#ifndef TGEMU_SENDER_H
#define TGEMU_SENDER_H
#include <stdint.h>
#include "noise.h"

#define RING_RATE   30720000 /* what the radio's ring gets, the hook averages two */
#define SENDER_OVER 2
#define SENDER_ROOM 32768

#define FIELD_ROWS 288
#define FIELD_COLS 720
/* One field of the camera, video range as in a file: Y 16..235, Cb and Cr around 128 */
typedef struct {
    uint8_t y[FIELD_ROWS][FIELD_COLS], cb[FIELD_ROWS][FIELD_COLS / 2], cr[FIELD_ROWS][FIELD_COLS / 2];
} camera_field;

typedef struct {
    int pal, on, sound, emphasis, progressive;
    double ppm;         /* the camera's crystal */
    double khz_per_ire; /* deviation */
    double burst;       /* of the standard's: burst and colour */
    double error_mhz;   /* transmitter against receiver, the receiver's own -0.54 not in it */
    double hum;         /* kHz rms of white frequency noise in 1 MHz */
    double sharpen;
    double light; /* the scene's, 1: as it is in the file */
    double grain; /* the camera's noise, IRE rms in 1 MHz: 1.2 in a dark room, a quarter of that outside */
} sender_conf;

typedef struct sender {
    sender_conf c;
    const camera_field *(*look)(void *arg, uint64_t field, double t);
    void *arg;
    /* camera */
    double at;      /* of the next sample, in the camera's seconds since it was switched on */
    double line_at; /* where the present line began */
    uint64_t line;  /* since then */
    uint64_t fields;
    const camera_field *f;
    int row; /* of f in this line, -1: none */
    float yr[FIELD_COLS + 4], ur[FIELD_COLS / 2 + 4], vr[FIELD_COLS / 2 + 4];
    float past[32], soft[15]; /* the video filter's */
    /* transmitter */
    double level; /* the coupling's */
    float em_x, em_y;
    double phase, sound_phase;
    hisser n, specks;
    float fm[4][32]; /* the channel filter's: I even, odd, Q even, odd */
    int warm, fresh;
} sender;

/* taps of a low-pass, `cut` as a part of the sample rate; they add up to 1 */
void low_pass(float *h, int taps, double cut);
void sender_init(sender *s, const sender_conf *c, uint64_t seed);
void sender_restart(sender *s); /* the transmitter and the camera, switched on anew */
/* n (even, at most SENDER_ROOM) samples at RING_RATE of the filtered transmitter, `offset` MHz from the receiver's channel */
void sender_run(sender *s, float *re, float *im, int n, double offset_mhz, const float *rx, int rx_n);
/* Where the camera was `back` samples before the last one made: line since the vertical sync, lines since it was switched on, field */
void sender_where(const sender *s, double back, double *line, double *whole, uint64_t *field);
double sender_line(const sender *s); /* s */
int sender_lines(const sender *s);   /* a frame */
#endif
