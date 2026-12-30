/* SPDX-License-Identifier: AGPL-3.0-or-later */
/*
 * The made-up world that camera.c draws.
 */
#ifndef TGEMU_WORLD_H
#define TGEMU_WORLD_H

#include <stdint.h>

#include "camera/geo.h"

typedef struct {
    double t;
    float px, py, pz, vx, vy, vz;
    hh_q q;     /* world from body */
    hh_v3 rate; /* body */
} sim_state;

float sim_rand(uint32_t *rng); /* 0..1 */
float sim_gauss(uint32_t *rng);

/* Take the trees and houses out of the flight's way; before sim_look. */
void sim_clear_path(const sim_state *s, int n);
/* What a ray from `o` toward `d` (unit) meets: red, green, blue 0..1. */
void sim_look(hh_v3 o, hh_v3 d, float rgb[3]);

#endif
