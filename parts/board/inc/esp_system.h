/* SPDX-License-Identifier: AGPL-3.0-or-later */
#pragma once
_Noreturn void esp_restart(void);
enum { ESP_RST_POWERON = 1, ESP_RST_SW = 3, ESP_RST_PANIC = 4, ESP_RST_DEEPSLEEP = 8, ESP_RST_BROWNOUT = 9 };
int esp_reset_reason(void);
