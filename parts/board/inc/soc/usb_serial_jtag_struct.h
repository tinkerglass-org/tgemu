/* SPDX-License-Identifier: AGPL-3.0-or-later */
#pragma once
#include <stdint.h>
typedef struct {
    struct {
        uint32_t val;
    } conf0;
} sim_usj_t;
extern sim_usj_t USB_SERIAL_JTAG;
