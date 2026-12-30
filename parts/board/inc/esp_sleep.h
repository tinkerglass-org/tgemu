/* SPDX-License-Identifier: AGPL-3.0-or-later */
#pragma once
#include <stdint.h>
#include "esp_err.h"
enum { ESP_SLEEP_WAKEUP_UNDEFINED, ESP_SLEEP_WAKEUP_ALL, ESP_SLEEP_WAKEUP_EXT0, ESP_SLEEP_WAKEUP_EXT1, ESP_SLEEP_WAKEUP_TIMER };
uint32_t esp_sleep_get_wakeup_causes(void);
int esp_sleep_enable_ext0_wakeup(int gpio, int level);
int esp_sleep_enable_timer_wakeup(uint64_t us);
int esp_sleep_disable_wakeup_source(int source);
#define ESP_SLEEP_WAKEUP_ALL 99
void esp_set_deep_sleep_wake_stub(void (*stub)(void));
_Noreturn void esp_deep_sleep_start(void);
