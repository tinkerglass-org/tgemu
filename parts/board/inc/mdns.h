/* SPDX-License-Identifier: AGPL-3.0-or-later */
#pragma once
#include "esp_err.h"
esp_err_t mdns_init(void);
esp_err_t mdns_hostname_set(const char *);
