/* SPDX-License-Identifier: AGPL-3.0-or-later */
#pragma once
#include "esp_err.h"
typedef void *adc_oneshot_unit_handle_t;
typedef struct {
    int unit_id, ulp_mode;
} adc_oneshot_unit_init_cfg_t;
typedef struct {
    int atten, bitwidth;
} adc_oneshot_chan_cfg_t;
typedef int adc_channel_t;
enum { ADC_UNIT_1, ADC_ULP_MODE_DISABLE = 0, ADC_ATTEN_DB_12 = 3, ADC_BITWIDTH_12 = 12, ADC_CHANNEL_0 = 0, ADC_CHANNEL_1 };
esp_err_t adc_oneshot_new_unit(const adc_oneshot_unit_init_cfg_t *, adc_oneshot_unit_handle_t *);
esp_err_t adc_oneshot_config_channel(adc_oneshot_unit_handle_t, int, const adc_oneshot_chan_cfg_t *);
esp_err_t adc_oneshot_read(adc_oneshot_unit_handle_t, int, int *);
