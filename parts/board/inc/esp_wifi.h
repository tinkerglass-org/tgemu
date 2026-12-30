/* SPDX-License-Identifier: AGPL-3.0-or-later */
#pragma once
#include <stdbool.h>
#include <stdint.h>
#include "esp_event.h"
typedef struct {
    int x;
} wifi_init_config_t;
#define WIFI_INIT_CONFIG_DEFAULT() { 0 }
typedef struct {
    struct {
        uint8_t ssid[32], password[64];
        uint8_t channel;
        uint16_t listen_interval;
    } sta;
} wifi_config_t;
typedef struct {
    uint8_t reason;
} wifi_event_sta_disconnected_t;
typedef struct {
    uint8_t ssid[33];
    uint8_t primary;
    int8_t rssi;
} wifi_ap_record_t;
typedef struct {
    uint8_t *ssid;
    uint8_t channel;
    struct {
        struct {
            uint32_t min, max;
        } active;
    } scan_time;
    uint8_t home_chan_dwell_time;
} wifi_scan_config_t;
int esp_wifi_scan_stop(void);
int esp_wifi_disconnect(void);
int esp_wifi_sta_get_ap_info(wifi_ap_record_t *);
enum { WIFI_STORAGE_RAM, WIFI_MODE_STA, WIFI_IF_STA };
typedef enum { WIFI_PS_NONE, WIFI_PS_MIN_MODEM, WIFI_PS_MAX_MODEM } wifi_ps_type_t;
int esp_wifi_init(const wifi_init_config_t *);
int esp_wifi_set_storage(int);
int esp_wifi_set_mode(int);
int esp_wifi_set_config(int, wifi_config_t *);
int esp_wifi_start(void);
int esp_wifi_stop(void);
int esp_wifi_set_ps(wifi_ps_type_t);
int esp_wifi_set_max_tx_power(int8_t);
int esp_wifi_connect(void);
int esp_wifi_scan_start(const wifi_scan_config_t *, bool);
int esp_wifi_scan_get_ap_record(wifi_ap_record_t *);
int esp_wifi_clear_ap_list(void);
