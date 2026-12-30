/* SPDX-License-Identifier: AGPL-3.0-or-later */
/* Host stand-ins for ESP-IDF, the flash, the bootloader and the radio, so that the firmware's
 * main.c, net.c, store.c, updater.c and components/bridge run unchanged. Scratch only.
 * State lives in $SIM_DIR so that a restart (exit 42) really restarts.
 * The bootloader model follows ESP-IDF's rollback rules: NEW boots as PENDING_VERIFY, a
 * PENDING_VERIFY found at boot is ABORTED and the other slot runs. */
#include <arpa/inet.h>
#include <assert.h>
#include <errno.h>
#include <fcntl.h>
#include <netinet/in.h>
#include <poll.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/random.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <signal.h>
#include <time.h>
#include <unistd.h>

#include "driver/rtc_io.h"
#include "esp_adc/adc_cali_scheme.h"
#include "esp_adc/adc_oneshot.h"
#include "soc/sens_struct.h"
#include "esp_app_desc.h"
#include "esp_sleep.h"
#include "esp_system.h"
#include "soc/usb_serial_jtag_struct.h"
#include "esp_event.h"
#include "esp_netif.h"
#include "esp_ota_ops.h"
#include "esp_timer.h"
#include "esp_wifi.h"
#include "driver/ledc.h"
#include <dirent.h>
#include <sys/stat.h>
#include "driver/temperature_sensor.h"
#include "freertos/idf_additions.h"
#include "mbedtls/sha256.h"
#include "nvs.h"
#include "nvs_flash.h"
#include "usb_link.h"

#define UNDEF -1

static void rtc_keep(void);

int64_t esp_timer_get_time(void) {
    static struct timespec start;
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    if (!start.tv_sec) start = t;
    rtc_keep();
    return (t.tv_sec - start.tv_sec) * 1000000LL + (t.tv_nsec - start.tv_nsec) / 1000;
}
long long sim_ms(void) { return esp_timer_get_time() / 1000; }

static const char *path(const char *name) {
    static char p[4][512];
    static int i;
    i = (i + 1) % 4;
    snprintf(p[i], sizeof(p[i]), "%s/%s", getenv("SIM_DIR"), name);
    return p[i];
}

static bool exists(const char *name) { return access(path(name), F_OK) == 0; }

static size_t slurp(const char *name, void *out, size_t size) {
    FILE *f = fopen(path(name), "rb");
    if (!f) return 0;
    size_t n = fread(out, 1, size, f);
    fclose(f);
    return n;
}

static void spit(const char *name, const void *data, size_t size) {
    char tmp[600];
    snprintf(tmp, sizeof(tmp), "%s.tmp", path(name));
    FILE *f = fopen(tmp, "wb");
    assert(f);
    fwrite(data, 1, size, f);
    fclose(f);
    assert(!rename(tmp, path(name)));
}

/* RTC_NOINIT_ATTR variables (section rtc_noinit) survive a reset like RTC RAM: kept in a file, and
 * a power-on starts with noise. Flushed as soon as the firmware changes them. */
extern char __start_rtc_noinit[], __stop_rtc_noinit[];
static unsigned char *rtc_shadow;
static int rtc_ready;

static size_t rtc_length(void) { return (size_t)(__stop_rtc_noinit - __start_rtc_noinit); }

static void rtc_load(void) {
    const size_t n = rtc_length();
    const int reason = getenv("SIM_REASON") ? atoi(getenv("SIM_REASON")) : ESP_RST_POWERON;
    rtc_shadow = malloc(n ? n : 1);
    assert(rtc_shadow);
    if (reason == ESP_RST_POWERON || n == 0 || slurp("rtc_noinit", __start_rtc_noinit, n) != n) {
        assert(getrandom(__start_rtc_noinit, n, 0) == (ssize_t)n);
        spit("rtc_noinit", __start_rtc_noinit, n);
    }
    memcpy(rtc_shadow, __start_rtc_noinit, n);
    rtc_ready = 1;
}

static void rtc_keep(void) {
    if (!rtc_ready) return;
    const size_t n = rtc_length();
    if (memcmp(__start_rtc_noinit, rtc_shadow, n) == 0) return;
    memcpy(rtc_shadow, __start_rtc_noinit, n);
    spit("rtc_noinit", __start_rtc_noinit, n);
}

/* ---- USB: the radio over TCP ($SIM_USB=HOST:PORT). Connected is plugged in, closed is unplugged. ---- */
static int usb_started, usb_stopped, usb_live, usb_fd = -1;
static unsigned usb_opened;
static long long usb_dial_at;

static void usb_close(void) {
    if (usb_fd >= 0) close(usb_fd);
    usb_fd = -1;
    usb_live = 0;
    usb_dial_at = sim_ms() + 200;
}

static void usb_dial(void) {
    const char *spec = getenv("SIM_USB");
    if (!spec || usb_stopped) return;
    char host[64];
    snprintf(host, sizeof(host), "%s", spec);
    char *colon = strrchr(host, ':');
    if (!colon) {
        usb_dial_at = sim_ms() + 200;
        return;
    }
    *colon = 0;
    struct sockaddr_in addr = { 0 };
    addr.sin_family = AF_INET;
    addr.sin_port = htons((uint16_t)atoi(colon + 1));
    if (inet_pton(AF_INET, host, &addr.sin_addr) != 1) {
        usb_dial_at = sim_ms() + 200;
        return;
    }
    const int fd = socket(AF_INET, SOCK_STREAM, 0);
    if (fd < 0) {
        usb_dial_at = sim_ms() + 200;
        return;
    }
    if (connect(fd, (const struct sockaddr *)&addr, sizeof(addr)) != 0) {
        close(fd);
        usb_dial_at = sim_ms() + 200;
        return;
    }
    usb_fd = fd;
    usb_live = 1;
    usb_opened++;
}

static void usb_service(void) {
    if (!usb_started || usb_stopped) return;
    if (!usb_live) {
        if (sim_ms() >= usb_dial_at) usb_dial();
        return;
    }
    char probe;
    const ssize_t n = recv(usb_fd, &probe, 1, MSG_PEEK | MSG_DONTWAIT);
    if (n == 0 || (n < 0 && errno != EAGAIN && errno != EWOULDBLOCK && errno != EINTR)) usb_close();
}

/* ---- flash and bootloader ---- */
static int boot, state[2] = { UNDEF, UNDEF }, running;
static esp_partition_t slots[2] = { { 0, 3 << 20 }, { 1, 3 << 20 } };
static esp_app_desc_t app;
static const char *const state_names[] = { "undefined", "new", "pending", "valid", "aborted" };

static void save_otadata(void) {
    char text[64];
    int n = snprintf(text, sizeof(text), "%d %d %d\n", boot, state[0], state[1]);
    spit("otadata", text, (size_t)n);
}

static const char *slot_name(int i) { return i ? "slot1.bin" : "slot0.bin"; }

static void bootloader(void) {
    char text[64] = { 0 };
    if (slurp("otadata", text, sizeof(text) - 1)) sscanf(text, "%d %d %d", &boot, &state[0], &state[1]);
    if (state[boot] == ESP_OTA_IMG_PENDING_VERIFY) {
        state[boot] = ESP_OTA_IMG_ABORTED;
        printf("bootloader: slot %d was not confirmed, rolling back\n", boot);
        boot = !boot;
    } else if (state[boot] == ESP_OTA_IMG_NEW) {
        state[boot] = ESP_OTA_IMG_PENDING_VERIFY;
    }
    running = boot;
    save_otadata();
    uint8_t head[208];
    assert(slurp(slot_name(running), head, sizeof(head)) == sizeof(head));
    memcpy(app.app_elf_sha256, head + 176, 32);
    printf("bootloader: slot %d, app %02x%02x%02x%02x, %s\n", running, app.app_elf_sha256[0], app.app_elf_sha256[1], app.app_elf_sha256[2],
           app.app_elf_sha256[3], state_names[state[running] + 1]);
}

const esp_app_desc_t *esp_app_get_description(void) { return &app; }
const esp_partition_t *esp_ota_get_running_partition(void) { return &slots[running]; }
const esp_partition_t *esp_ota_get_next_update_partition(const esp_partition_t *p) { return &slots[!running]; }

esp_err_t esp_ota_get_state_partition(const esp_partition_t *p, esp_ota_img_states_t *out) {
    if (state[p->slot] == UNDEF) return ESP_ERR_NOT_FOUND;
    *out = (esp_ota_img_states_t)state[p->slot];
    return ESP_OK;
}

static FILE *writing;
static int writes;

esp_err_t esp_ota_begin(const esp_partition_t *p, size_t size, esp_ota_handle_t *out) {
    if (state[running] == ESP_OTA_IMG_PENDING_VERIFY || p->slot == running) return ESP_FAIL;
    writing = fopen(path(slot_name(p->slot)), "wb");
    state[p->slot] = UNDEF;
    save_otadata();
    writes = 0;
    printf("%6lld flash: begin slot %d\n", sim_ms(), p->slot);
    *out = 1;
    return writing ? ESP_OK : ESP_FAIL;
}

esp_err_t esp_ota_write(esp_ota_handle_t h, const void *data, size_t len) {
    char at[16] = { 0 };
    const char *ms = getenv("SIM_FLASH_MS");
    assert(writing && len <= 4096);
    usleep((ms ? atoi(ms) : 45) * 1000);
    fwrite(data, 1, len, writing);
    if (slurp("arm_at_write", at, sizeof(at) - 1) && ++writes == atoi(at)) {
        spit("armed", "", 0);
        unlink(path("arm_at_write"));
    }
    return ESP_OK;
}

esp_err_t esp_ota_end(esp_ota_handle_t h) {
    static uint8_t image[3 << 20];
    assert(writing);
    fclose(writing);
    writing = NULL;
    const size_t n = slurp(slot_name(!running), image, sizeof(image));
    uint8_t sha[32];
    if (n < 208 || image[0] != 0xE9 || image[23] != 1) return ESP_FAIL;
    mbedtls_sha256(image, n - 32, sha, 0);
    usleep(150000);
    const bool good = !memcmp(sha, image + n - 32, 32);
    printf("%6lld flash: image of %zu bytes %s\n", sim_ms(), n, good ? "verified" : "is corrupt");
    return good ? ESP_OK : ESP_FAIL;
}

esp_err_t esp_ota_abort(esp_ota_handle_t h) {
    if (writing) fclose(writing);
    writing = NULL;
    printf("%6lld flash: update abandoned\n", sim_ms());
    return ESP_OK;
}

esp_err_t esp_ota_set_boot_partition(const esp_partition_t *p) {
    usleep(200000);
    boot = p->slot;
    state[boot] = ESP_OTA_IMG_NEW;
    save_otadata();
    printf("%6lld flash: slot %d boots next\n", sim_ms(), boot);
    return ESP_OK;
}

esp_err_t esp_ota_mark_app_valid_cancel_rollback(void) {
    state[running] = ESP_OTA_IMG_VALID;
    save_otadata();
    printf("%6lld flash: slot %d confirmed\n", sim_ms(), running);
    return ESP_OK;
}

_Noreturn void esp_restart(void) {
    rtc_keep();
    printf("%6lld restart\n", sim_ms());
    fflush(stdout);
    _exit(42);
}

/* a broken new image: $SIM_DIR/broken holds "<app id, 8 hex> nowifi|nostate" */
static bool broken(const char *how) {
    char text[64] = { 0 }, id[16], mode[16], mine[16];
    if (!slurp("broken", text, sizeof(text) - 1) || sscanf(text, "%8s %15s", id, mode) != 2) return false;
    snprintf(mine, sizeof(mine), "%02x%02x%02x%02x", app.app_elf_sha256[0], app.app_elf_sha256[1], app.app_elf_sha256[2],
             app.app_elf_sha256[3]);
    return !strcmp(id, mine) && !strcmp(mode, how);
}

struct sim_timer {
    void (*callback)(void *);
    long long due;
};
static struct sim_timer timer;
esp_err_t esp_timer_create(const esp_timer_create_args_t *a, esp_timer_handle_t *out) {
    timer.callback = a->callback;
    *out = &timer;
    return 0;
}
esp_err_t esp_timer_start_once(esp_timer_handle_t t, uint64_t us) {
    t->due = sim_ms() + (long long)(us / 1000);
    return 0;
}
esp_err_t esp_timer_stop(esp_timer_handle_t t) {
    t->due = 0;
    return 0;
}

void esp_fill_random(void *out, size_t n) { assert(getrandom(out, n, 0) == (ssize_t)n); }

/* ---- sleep and the D+ pad. $SIM_DIR/unplugged: no radio; $SIM_DIR/mute: D+ pulled up but
 * nothing enumerates. Selecting the RTC function clears the USB pad enable, as IDF's
 * rtc_io_ll.h does, and only writing the register back restores it. ---- */
#define PAD_ENABLE (1u << 14)
sim_usj_t USB_SERIAL_JTAG = { { PAD_ENABLE | 0x200 } };
static int pad_is_rtc;
uint32_t sleep_timer_low_count;
void sleep_wake_stub(void) {}
void esp_rom_delay_us(uint32_t us) { usleep(us); }
void vTaskDelay(int ms) { usleep(ms * 1000); }
int rtc_gpio_init(int g) {
    USB_SERIAL_JTAG.conf0.val &= ~PAD_ENABLE;
    pad_is_rtc = 1;
    return 0;
}
int rtc_gpio_deinit(int g) {
    pad_is_rtc = 0;
    return 0;
}
int rtc_gpio_set_direction(int g, int m) { return 0; }
int rtc_gpio_pullup_dis(int g) {
    USB_SERIAL_JTAG.conf0.val &= ~0x200u;
    return 0;
}
int rtc_gpio_pulldown_en(int g) { return 0; }
int rtc_gpio_pulldown_dis(int g) { return 0; }
int rtc_gpio_get_level(int g) {
    static int told;
    if (!told++) printf("%6lld sleep: probing D+\n", sim_ms());
    if (getenv("SIM_USB")) return !usb_started || usb_live;
    return !exists("unplugged");
}
uint32_t esp_sleep_get_wakeup_causes(void) {
    return 1u << (!getenv("SIM_WAKE")                    ? ESP_SLEEP_WAKEUP_UNDEFINED
                  : !strcmp(getenv("SIM_WAKE"), "timer") ? ESP_SLEEP_WAKEUP_TIMER
                                                         : ESP_SLEEP_WAKEUP_EXT0);
}
static int wake_level = -1;
int esp_sleep_enable_ext0_wakeup(int g, int level) {
    wake_level = level;
    return 0;
}
int esp_sleep_enable_timer_wakeup(uint64_t us) { return 0; }
int esp_sleep_disable_wakeup_source(int source) {
    wake_level = -1;
    return 0;
}
uint32_t battery_sleep_flag; /* RTC memory: kept in a file across a deep sleep */
void esp_set_deep_sleep_wake_stub(void (*stub)(void)) {}
_Noreturn void esp_deep_sleep_start(void) {
    printf("%6lld deep sleep (pad %s%s)\n", sim_ms(), pad_is_rtc ? "rtc" : "usb", battery_sleep_flag ? ", battery" : "");
    printf("%6lld wakes on D+ %s\n", sim_ms(), wake_level < 0 ? "never" : wake_level ? "high" : "low");
    spit("rtc", &battery_sleep_flag, sizeof(battery_sleep_flag));
    spit("wake_level", wake_level < 0 ? "-" : wake_level ? "1" : "0", 1);
    rtc_keep();
    fflush(stdout);
    _exit(43);
}

/* ---- NVS: one file per key ---- */
esp_err_t nvs_flash_init(void) {
    mkdir(path("nvs"), 0700);
    return 0;
}
esp_err_t nvs_flash_erase(void) { return 0; }
esp_err_t nvs_open(const char *ns, int mode, nvs_handle_t *h) {
    *h = 1;
    return 0;
}
esp_err_t nvs_commit(nvs_handle_t h) { return 0; }
static const char *entry(const char *key) {
    static char name[64];
    snprintf(name, sizeof(name), "nvs/%s", key);
    return name;
}
esp_err_t nvs_get_blob(nvs_handle_t h, const char *key, void *out, size_t *size) {
    uint8_t buf[1024];
    if (!exists(entry(key))) return ESP_ERR_NOT_FOUND;
    size_t n = slurp(entry(key), buf, sizeof(buf));
    if (n > *size) return ESP_FAIL;
    memcpy(out, buf, n);
    *size = n;
    return 0;
}
esp_err_t nvs_get_str(nvs_handle_t h, const char *key, char *out, size_t *size) {
    size_t n = *size - 1;
    if (nvs_get_blob(h, key, out, &n)) return ESP_ERR_NOT_FOUND;
    out[n] = 0;
    return 0;
}
esp_err_t nvs_set_blob(nvs_handle_t h, const char *key, const void *data, size_t size) {
    spit(entry(key), data, size);
    return 0;
}
esp_err_t nvs_get_u8(nvs_handle_t h, const char *key, uint8_t *out) {
    size_t n = 1;
    return nvs_get_blob(h, key, out, &n);
}
esp_err_t nvs_set_u8(nvs_handle_t h, const char *key, uint8_t v) { return nvs_set_blob(h, key, &v, 1); }

/* ---- Wi-Fi: $SIM_DIR/ap lists "name password" lines; no gateway, as the goggles ---- */
const char *const IP_EVENT = "IP", *const WIFI_EVENT = "WIFI";
static sim_handler_t handler;
static int wifi_running, event_id, scanned, associated_now;
static long long event_due;
static wifi_config_t station;

static int aps(char names[8][33], char passwords[8][65]) {
    char text[1024] = { 0 };
    slurp("ap", text, sizeof(text) - 1);
    int n = 0, used;
    for (const char *p = text; n < 8 && sscanf(p, "%32s %64s%n", names[n], passwords[n], &used) == 2; p += used) n++;
    return n;
}

/* ESP-IDF 5.5.4: active scan 120 ms/channel over the 11 channels of country "01"; auth, assoc
 * and the 4-way handshake fit the 119 ms static-IP log of arduino-esp32#11139; lwIP checks the
 * offered address with two ARP probes 500 ms apart (acd_dhcp_check.c:16). */
#define AUTH_MS         20
#define ASSOC_MS        20
#define HANDSHAKE_MS    80
#define DHCP_MS         60
#define ARP_CHECK_MS    1000
#define JOIN_OK_MS      (AUTH_MS + ASSOC_MS + HANDSHAKE_MS + DHCP_MS + ARP_CHECK_MS)
#define SCAN_CHANNELS   11
#define SCAN_CHANNEL_MS 120
#define JOIN_FAIL_MS    (SCAN_CHANNELS * SCAN_CHANNEL_MS)
#define LOOK_FOUND_MS   60
#define LOOK_ABSENT_MS  30
#define LOOK_HOME_MS    120
#define ALL_LOOK_MS     (SCAN_CHANNELS * LOOK_ABSENT_MS + (SCAN_CHANNELS - 1) * LOOK_HOME_MS)
#define BEACON_LOST_MS  6000 /* esp_wifi.h:1358-1359, station inactive time default 6 s */

static void post(int id, int after) {
    event_id = id;
    event_due = sim_ms() + after;
}

int esp_netif_init(void) { return 0; }
void *esp_netif_create_default_wifi_sta(void) { return NULL; }
esp_err_t esp_event_loop_create_default(void) { return 0; }
esp_err_t esp_event_handler_register(esp_event_base_t b, int32_t i, sim_handler_t h, void *a) {
    handler = h;
    return 0;
}
int esp_wifi_init(const wifi_init_config_t *c) { return 0; }
int esp_wifi_set_storage(int x) { return 0; }
int esp_wifi_set_mode(int x) { return 0; }
int esp_wifi_set_config(int x, wifi_config_t *c) {
    station = *c;
    return 0;
}
#include "esp_pm.h"
int esp_pm_configure(const void *c) {
    const esp_pm_config_t *p = c;
    assert(!p->light_sleep_enable && p->max_freq_mhz == 80);
    printf("%6lld chip: %d MHz at least\n", sim_ms(), p->min_freq_mhz);
    return 0;
}
int esp_pm_dump_locks(FILE *f) {
    return fprintf(f, "Mode stats:\nMode      CPU_freq    Time(us)    Time(%%)   \nAPB_MIN   40 M        %-10lld  90%%\n", sim_ms() * 900);
}
int esp_wifi_set_ps(wifi_ps_type_t x) {
    printf("%6lld wifi: ps %d\n", sim_ms(), x);
    return 0;
}
esp_err_t mdns_init(void) { return 0; }
esp_err_t mdns_hostname_set(const char *n) { return 0; }
int esp_wifi_start(void) {
    wifi_running = 1;
    post(WIFI_EVENT_STA_START, 10);
    return 0;
}
int esp_wifi_stop(void) {
    wifi_running = 0;
    event_id = 0;
    associated_now = 0;
    return 0;
}
static char only[33];
static int only_channel;
static int channel_of(const char *ssid) { return !strcmp(ssid, "goggles") ? 6 : !strcmp(ssid, "home") ? 11 : 1; }
int esp_reset_reason(void) { return getenv("SIM_REASON") ? atoi(getenv("SIM_REASON")) : 1; }
int esp_wifi_scan_start(const wifi_scan_config_t *c, bool block) {
    scanned = 0;
    only[0] = 0;
    only_channel = 0;
    int after = SCAN_CHANNELS * SCAN_CHANNEL_MS;
    if (c) {
        snprintf(only, sizeof(only), "%s", (char *)c->ssid);
        only_channel = c->channel;
        printf("%6lld wifi: looking for %s on channel %d\n", sim_ms(), only, only_channel);
        if (only[0]) {
            char names[8][33], passwords[8][65];
            const int n = aps(names, passwords);
            bool there = false;
            for (int i = 0; i < n; i++) there |= !strcmp(names[i], only) && (!only_channel || only_channel == channel_of(names[i]));
            after = only_channel ? (there ? LOOK_FOUND_MS : LOOK_ABSENT_MS) : (there ? LOOK_FOUND_MS : ALL_LOOK_MS);
        }
    }
    post(WIFI_EVENT_SCAN_DONE, after);
    return 0;
}
int esp_wifi_scan_stop(void) { return 0; }
int esp_wifi_disconnect(void) {
    post(WIFI_EVENT_STA_DISCONNECTED, 50);
    return 0;
}
int esp_wifi_set_max_tx_power(int8_t power) {
    printf("%6lld wifi: tx %d\n", sim_ms(), power);
    return 0;
}
int esp_wifi_sta_get_ap_info(wifi_ap_record_t *r) {
    char text[8] = { 0 };
    r->rssi = slurp("rssi", text, sizeof(text) - 1) ? atoi(text) : -50;
    r->primary = channel_of((char *)station.sta.ssid);
    return 0;
}
int esp_wifi_clear_ap_list(void) { return 0; }
int esp_wifi_scan_get_ap_record(wifi_ap_record_t *r) {
    char names[8][33], passwords[8][65];
    const int n = aps(names, passwords);
    while (scanned < n && ((only[0] && strcmp(only, names[scanned])) || (only_channel && only_channel != channel_of(names[scanned]))))
        scanned++;
    if (scanned >= n) return ESP_FAIL;
    memset(r, 0, sizeof(*r));
    r->primary = channel_of(names[scanned]);
    snprintf((char *)r->ssid, sizeof(r->ssid), "%s", names[scanned++]);
    return 0;
}
int esp_wifi_connect(void) {
    char names[8][33], passwords[8][65];
    const int n = aps(names, passwords);
    bool found = false;
    for (int i = 0; i < n; i++) found |= !strcmp(names[i], (char *)station.sta.ssid) && !strcmp(passwords[i], (char *)station.sta.password);
    if (found && !broken("nowifi")) post(IP_EVENT_STA_GOT_IP, JOIN_OK_MS);
    else post(WIFI_EVENT_STA_DISCONNECTED, JOIN_FAIL_MS);
    return 0;
}

static void events(void) {
    if (timer.due && sim_ms() >= timer.due) {
        timer.due = 0;
        printf("%6lld timer\n", sim_ms());
        timer.callback(NULL);
    }
    if (associated_now && !event_id) {
        char names[8][33], passwords[8][65];
        const int n = aps(names, passwords);
        bool there = false;
        for (int i = 0; i < n; i++) there |= !strcmp(names[i], (char *)station.sta.ssid);
        if (!there) post(WIFI_EVENT_STA_DISCONNECTED, BEACON_LOST_MS);
    }
    if (!event_id || sim_ms() < event_due) return;
    const int id = event_id;
    event_id = 0;
    ip_event_got_ip_t e = { 0 };
    wifi_event_sta_disconnected_t gone = { 201 };
    associated_now = id == IP_EVENT_STA_GOT_IP ? 1 : id == WIFI_EVENT_STA_DISCONNECTED ? 0 : associated_now;
    handler(NULL, id == IP_EVENT_STA_GOT_IP ? IP_EVENT : WIFI_EVENT, id, id == WIFI_EVENT_STA_DISCONNECTED ? (void *)&gone : (void *)&e);
}

/* lwIP's send buffer is small: make Linux's small too, to exercise partial sends */
int sim_socket(int d, int t, int p) {
    int fd = socket(d, t, p), size = 32768; // CONFIG_LWIP_TCP_SND_BUF_DEFAULT
    setsockopt(fd, SOL_SOCKET, SO_SNDBUF, &size, sizeof(size));
    setsockopt(fd, SOL_SOCKET, SO_RCVBUF, &size, sizeof(size));
    return fd;
}

/* ---- LEDC (the LED), the temperature sensor ($SIM_DIR/temp), idle counters ---- */
static int duty_set;
esp_err_t ledc_timer_config(const ledc_timer_config_t *c) { return 0; }
esp_err_t ledc_channel_config(const ledc_channel_config_t *c) {
    assert(c->gpio_num == 21 && c->flags.output_invert);
    return 0;
}
esp_err_t ledc_set_duty(int mode, int channel, int duty) {
    duty_set = duty;
    return 0;
}
int gpio_set_level(int pin, unsigned level);
esp_err_t ledc_update_duty(int mode, int channel) {
    static int dim, full;
    if (duty_set > 0 && duty_set < 200 && !dim) printf("%6lld led: dim (%d)\n", sim_ms(), duty_set), dim = 1;
    gpio_set_level(21, !duty_set);
    return 0;
}
esp_err_t temperature_sensor_install(const temperature_sensor_config_t *c, temperature_sensor_handle_t *h) {
    *h = &duty_set;
    return 0;
}
esp_err_t temperature_sensor_enable(temperature_sensor_handle_t h) { return 0; }
esp_err_t temperature_sensor_get_celsius(temperature_sensor_handle_t h, float *out) {
    char text[16] = { 0 };
    *out = slurp("temp", text, sizeof(text) - 1) ? atof(text) : 45;
    return 0;
}
uint32_t ulTaskGetIdleRunTimeCounterForCore(int core) { return (uint32_t)(sim_ms() * (core ? 990 : 900)); }

/* the LED: tell when it shows the updating pattern (on 900 ms, off 100 ms) */
int gpio_set_direction(int pin, int mode) { return 0; }
int gpio_set_level(int pin, unsigned level) {
    static unsigned last = 1;
    static long long since, lit;
    static bool told;
    if (level == last) return 0;
    const long long now = sim_ms();
    if (level) lit = now - since;
    else if (lit > 700 && lit < 1100 && now - since > 60 && now - since < 180 && !told)
        told = true, printf("%6lld led: updating pattern (on %lld ms, off %lld ms)\n", now, lit, now - since);
    last = level;
    since = now;
    return 0;
}

/* ---- the ADC on D0: "divider" holds the battery's mV, without it the pin floats ---- */
struct sim_sens SENS;
int gpio_pulldown_en(int pin) { return 0; }
int gpio_pulldown_dis(int pin) { return 0; }
int gpio_pullup_en(int pin) { return 0; }
int gpio_pullup_dis(int pin) { return 0; }
esp_err_t adc_oneshot_new_unit(const adc_oneshot_unit_init_cfg_t *c, adc_oneshot_unit_handle_t *h) {
    *h = &SENS;
    return 0;
}
esp_err_t adc_oneshot_config_channel(adc_oneshot_unit_handle_t h, int ch, const adc_oneshot_chan_cfg_t *c) { return 0; }
esp_err_t adc_oneshot_read(adc_oneshot_unit_handle_t h, int ch, int *raw) {
    if (ch == 1) {
        char rail[16] = { 0 };
        static unsigned k;
        if (k++ % 32 == 0) printf("%6lld adc: read (rail)\n", sim_ms());
        *raw = slurp("rail", rail, sizeof(rail) - 1) ? atoi(rail) : 1650;
        return 0;
    }
    char text[16] = { 0 };
    static unsigned n;
    if (n++ % 32 == 0) printf("%6lld adc: read\n", sim_ms());
    /* "divider_pad": 0 for D0; else it is on D10, channel 8 */
    char pad[4] = { 0 };
    if (ch != (slurp("divider_pad", pad, sizeof(pad) - 1) ? atoi(pad) : 8)) {
        *raw = 3;
        return 0;
    }
    *raw = slurp("divider", text, sizeof(text) - 1) ? atoi(text) / 2 : 3; /* floating: about 0 */
    return 0;
}
esp_err_t adc_cali_raw_to_voltage(adc_cali_handle_t h, int raw, int *mv) {
    *mv = raw;
    return 0;
}
esp_err_t adc_cali_create_scheme_curve_fitting(const adc_cali_curve_fitting_config_t *c, adc_cali_handle_t *h) {
    *h = &SENS;
    return 0;
}

/* ---- the radio on USB over TCP ---- */
void usb_link_start(void) {
    printf("%6lld usb: started\n", sim_ms());
    usb_started = 1;
    usb_stopped = 0;
    usb_dial_at = sim_ms();
    usb_service();
}

unsigned usb_link_device(void) {
    usb_service();
    return usb_live ? usb_opened : 0;
}

bool usb_link_attached(void) {
    usb_service();
    return usb_live;
}

void usb_link_stop(void) {
    printf("%6lld usb: stopped\n", sim_ms());
    usb_stopped = 1;
    if (usb_fd >= 0) close(usb_fd);
    usb_fd = -1;
    usb_live = 0;
}

void usb_link_write(const uint8_t *data, size_t len) {
    usb_service();
    if (!usb_live) return;
    while (len) {
        const ssize_t n = send(usb_fd, data, len, MSG_NOSIGNAL);
        if (n > 0) {
            data += n;
            len -= (size_t)n;
            continue;
        }
        if (n < 0 && errno == EINTR) continue;
        usb_close();
        return;
    }
}

void usb_link_send(const char *cmd) { usb_link_write((const uint8_t *)cmd, strlen(cmd)); }

size_t usb_link_read(uint8_t *buf, size_t size, uint32_t wait_ms) {
    events();
    usb_service();
    if (!usb_live) {
        if (wait_ms) usleep(wait_ms * 1000);
        events();
        usb_service();
        return 0;
    }
    struct pollfd p = { .fd = usb_fd, .events = POLLIN };
    if (poll(&p, 1, wait_ms ? (int)wait_ms : 0) > 0) {
        const ssize_t n = recv(usb_fd, buf, size, MSG_DONTWAIT);
        if (n > 0) return (size_t)n;
        if (n == 0 || (n < 0 && errno != EAGAIN && errno != EWOULDBLOCK && errno != EINTR)) usb_close();
    }
    events();
    usb_service();
    return 0;
}

void app_main(void);
int main(void) {
    setvbuf(stdout, NULL, _IOLBF, 0);
    signal(SIGPIPE, SIG_IGN); // lwIP has none
    esp_timer_get_time();
    rtc_load();
    bootloader();
    slurp("rtc", &battery_sleep_flag, sizeof(battery_sleep_flag));
    unlink(path("rtc"));
    app_main();
    return 0;
}
