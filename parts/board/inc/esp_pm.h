/* SPDX-License-Identifier: AGPL-3.0-or-later */
#pragma once
#include <stdbool.h>
#include <stdio.h>
#include "esp_err.h"
typedef struct {
    int max_freq_mhz, min_freq_mhz;
    bool light_sleep_enable;
} esp_pm_config_t;
int esp_pm_configure(const void *);
int esp_pm_dump_locks(FILE *);
