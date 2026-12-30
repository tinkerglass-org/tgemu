/* SPDX-License-Identifier: AGPL-3.0-or-later */
#ifndef TGEMU_WALLS_H
#define TGEMU_WALLS_H
/* dB lost between two points of the made-up world (m, east north up) at 5.8 GHz: bent over and around its houses, and in its trees */
void walls_ready(void);
float walls_loss(const float a[3], const float b[3]);
/* A house whose far side, seen from home, is `near` to `far` m away: its place and half sizes. 0: none */
int walls_house(float near, float far, float out[6]);
#endif
