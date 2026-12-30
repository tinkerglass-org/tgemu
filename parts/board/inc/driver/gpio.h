/* SPDX-License-Identifier: AGPL-3.0-or-later */
#pragma once
typedef int gpio_num_t;
enum { GPIO_NUM_20 = 20, GPIO_NUM_21 = 21, GPIO_MODE_OUTPUT = 1 };
int gpio_set_level(int, unsigned);
int gpio_set_direction(int, int);

int gpio_pulldown_en(int pin);
int gpio_pulldown_dis(int pin);

int gpio_pullup_en(int pin);
int gpio_pullup_dis(int pin);
