/* SPDX-License-Identifier: AGPL-3.0-or-later */
#pragma once
#include <stdint.h>
typedef struct {
    uint32_t addr;
} sim_ip4_t;
typedef struct {
    struct {
        sim_ip4_t ip, netmask, gw;
    } ip_info;
} ip_event_got_ip_t;
#define IPSTR     "%u.%u.%u.%u"
#define IP2STR(a) ((a)->addr & 255), ((a)->addr >> 8 & 255), ((a)->addr >> 16 & 255), ((a)->addr >> 24)
int esp_netif_init(void);
void *esp_netif_create_default_wifi_sta(void);
extern const char *const IP_EVENT, *const WIFI_EVENT;
enum { IP_EVENT_STA_GOT_IP = 1, WIFI_EVENT_STA_START = 2, WIFI_EVENT_STA_DISCONNECTED = 3, WIFI_EVENT_SCAN_DONE = 4 };
