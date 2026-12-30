/* SPDX-License-Identifier: AGPL-3.0-or-later */
#pragma once
#include "esp_err.h"
enum { LEDC_LOW_SPEED_MODE, LEDC_TIMER_10_BIT = 10, LEDC_TIMER_0 = 0, LEDC_AUTO_CLK = 0, LEDC_CHANNEL_0 = 0 };
typedef struct {
    int speed_mode, duty_resolution, timer_num, freq_hz, clk_cfg;
} ledc_timer_config_t;
typedef struct {
    int gpio_num, speed_mode, channel, timer_sel;
    struct {
        unsigned output_invert;
    } flags;
} ledc_channel_config_t;
esp_err_t ledc_timer_config(const ledc_timer_config_t *);
esp_err_t ledc_channel_config(const ledc_channel_config_t *);
esp_err_t ledc_set_duty(int mode, int channel, int duty);
esp_err_t ledc_update_duty(int mode, int channel);
