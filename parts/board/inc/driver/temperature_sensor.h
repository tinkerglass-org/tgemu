/* SPDX-License-Identifier: AGPL-3.0-or-later */
#pragma once
#include "esp_err.h"
typedef void *temperature_sensor_handle_t;
typedef struct {
    int range_min, range_max;
} temperature_sensor_config_t;
#define TEMPERATURE_SENSOR_CONFIG_DEFAULT(min, max) { min, max }
esp_err_t temperature_sensor_install(const temperature_sensor_config_t *, temperature_sensor_handle_t *);
esp_err_t temperature_sensor_enable(temperature_sensor_handle_t);
esp_err_t temperature_sensor_get_celsius(temperature_sensor_handle_t, float *);
