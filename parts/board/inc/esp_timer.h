/* SPDX-License-Identifier: AGPL-3.0-or-later */
#pragma once
#include <stdint.h>
#include "esp_err.h"
int64_t esp_timer_get_time(void);
typedef struct sim_timer *esp_timer_handle_t;
typedef struct {
    void (*callback)(void *);
    const char *name;
} esp_timer_create_args_t;
esp_err_t esp_timer_create(const esp_timer_create_args_t *, esp_timer_handle_t *);
esp_err_t esp_timer_start_once(esp_timer_handle_t, uint64_t us);
esp_err_t esp_timer_stop(esp_timer_handle_t);
