/* SPDX-License-Identifier: AGPL-3.0-or-later */
/* The way from a drone's video transmitter to the goggles' four antennas, and the radio's hook behind them: frames as the mod gets them.
 *
 * One transmitter (and up to two others), the ground's reflection, houses and trees in the way, scattered waves that fade by speed, the
 * antennas' own directions and polarizations, noise, Wi-Fi. The combining, the choice of antennas, the packing and the gain are the
 * mod's own headers (hook/cp_mrc4.h, view/antenna.h, view/iq_pack.h, view/fastgain.h). */
#ifndef TGEMU_AIR_H
#define TGEMU_AIR_H
#include <stdint.h>
#include "sender.h"

typedef struct {
    float p[3], q[4];
} air_place; /* the drone: m east north up of the pilot's feet, world from body (front right down) */

typedef struct {
    double power_mw, tx_mhz, error_khz, ppm;
    int standard, progressive, on, sound, emphasis, dipole; /* standard 0 NTSC, 1 PAL */
    double ground, scatter, gain_loss;                      /* 0..1; dB of the scattered waves under the direct; dB lost everywhere */
    double near_mhz, near_mw, near_m;                       /* the second pilot: 0 MHz none */
    double wifi_dbm, wifi_load;                             /* at the goggles; 0: none. Part of the time with data beside the beacons */
    double noise_dbm;                                       /* a receiver's own in 15.36 MHz */
    double lose;                                            /* frames the radio loses, a second */
    int head;                                               /* 1: looks after the drone, 0: north */
    double begun;                                           /* s the camera has been on when the goggles tune to it */
    double deviation, burst;                                /* of what real ones have: 1 */
    double light;                                           /* 1: the scene as it is */
    double grain;                                           /* the camera's own noise, IRE rms in 1 MHz */
    uint32_t seed;
} air_conf;

typedef struct {
    float dbm[4], noise_dbm[4], cn_db; /* each antenna's; of the best sum, in 10 MHz */
    float metres, wall_db, null_db;
    int gain;
} air_state;

void air_defaults(air_conf *c);
int air_word(air_conf *c, const char *key, const char *value); /* 0: taken */

/* place(t): where the drone is; look: its camera's fields */
void air_init(const air_conf *c, void (*place)(double t, air_place *p), const camera_field *(*look)(void *, uint64_t, double), void *arg);
void air_change(const air_conf *c);
const air_conf *air_now(void);

/* As radio_tune, radio_start with their flags. gain: used while the flags have no IQP_F_FAST_GAIN */
void air_tune(double mhz);
void air_start(uint32_t flags, int gain);
void air_gain(int gain);
/* The next frame, header and payload, as the hook sends it. Returns its bytes */
int air_frame(uint8_t *to, int *gain, int *led, uint32_t *epoch);
double air_time(void); /* s of the stream at that frame's end */
/* The camera `back` samples (15.36 MHz) before it: line since the vertical sync, lines since it was switched on, field */
void air_line(double back, double *line, double *whole, uint64_t *field);
void air_look(air_state *s);
#endif
