/* SPDX-License-Identifier: AGPL-3.0-or-later */
/* The made-up world without trees and houses around home, so that nobody hovers in one: the camera's and the air's are the same. */
#ifndef TGEMU_FIELD_H
#define TGEMU_FIELD_H
#include "camera/world.h"

static void clear_field(void) {
    static sim_state s[50 * 21 * 21];
    int n = 0;
    for (int y = -10; y <= 10; y++)
        for (int x = -10; x <= 10; x++) {
            if (x * x + y * y > 81) continue;
            for (int k = 0; k < 50; k++) s[n++] = (sim_state){ .px = 7.0f * (float)x, .py = 7.0f * (float)y, .pz = 1 };
        }
    sim_clear_path(s, n);
}
#endif
