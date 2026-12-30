/* SPDX-License-Identifier: AGPL-3.0-or-later */
#pragma once
#include <stdio.h>
long long sim_ms(void);
#define SIM_LOG(l, tag, fmt, ...) (printf("%6lld " l " %s: " fmt "\n", sim_ms(), tag, ##__VA_ARGS__), fflush(stdout))
#define ESP_LOGI(tag, fmt, ...)   SIM_LOG("I", tag, fmt, ##__VA_ARGS__)
#define ESP_LOGW(tag, fmt, ...)   SIM_LOG("W", tag, fmt, ##__VA_ARGS__)
#define ESP_LOGE(tag, fmt, ...)   SIM_LOG("E", tag, fmt, ##__VA_ARGS__)
