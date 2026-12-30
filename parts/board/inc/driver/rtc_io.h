/* SPDX-License-Identifier: AGPL-3.0-or-later */
#pragma once
enum { RTC_GPIO_MODE_INPUT_ONLY, RTC_GPIO_MODE_DISABLED };
int rtc_gpio_init(int);
int rtc_gpio_deinit(int);
int rtc_gpio_set_direction(int, int);
int rtc_gpio_pullup_dis(int);
int rtc_gpio_pulldown_en(int);
int rtc_gpio_pulldown_dis(int);
int rtc_gpio_get_level(int);
