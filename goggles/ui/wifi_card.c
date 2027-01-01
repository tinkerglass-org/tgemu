/* SPDX-License-Identifier: AGPL-3.0-or-later */
/* Stand-ins for the goggles' Wi-Fi daemons on this PC (the radio cannot run in a network namespace):
 * hostapd (refuses a few settings that hostapd is known to refuse, then stays alive; the veth pair is already
 * associated), hostapd_cli (answers ENABLED and the channel from hostapd.conf), wpa_supplicant (answers
 * STATUS/SIGNAL_POLL/SCAN on the control socket the network program polls directly), wpa_cli, getprop,
 * iw (finds the networks of /dev/networks, goggles/air.py). One binary copied under each name;
 * the role is its argv[0] basename. Everything is a stand-in for the sprdwl driver, not the mod. */
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <linux/sockios.h>
#include <net/if.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <unistd.h>

static const char *base(const char *p) {
    const char *s = strrchr(p, '/');
    return s ? s + 1 : p;
}

static int read_text(const char *path, char *buf, size_t n) {
    int fd = open(path, O_RDONLY);
    if (fd < 0) return -1;
    ssize_t r = read(fd, buf, n - 1);
    close(fd);
    if (r < 0) return -1;
    buf[r] = 0;
    return (int)r;
}

static char *conf_value(char *text, const char *key) {
    size_t k = strlen(key);
    for (char *l = text; l && *l;) {
        if (!strncmp(l, key, k) && l[k] == '=') {
            char *v = l + k + 1;
            char *nl = strchr(v, '\n');
            if (nl) *nl = 0;
            return v;
        }
        l = strchr(l, '\n');
        if (l) l++;
    }
    return NULL;
}

/* 2.4 GHz channel 14 is not among the goggles' */
static int freq_of(int channel) { return channel > 14 ? 5000 + 5 * channel : 2407 + 5 * channel; }

static const char *conf_get(const char *conf, const char *key, char *out, size_t n) {
    char text[1024], *v = read_text(conf, text, sizeof text) > 0 ? conf_value(text, key) : NULL;
    snprintf(out, n, "%s", v ? v : "");
    return out;
}

/* A few settings that hostapd is known to refuse: the length of the name and of the password. That it takes 2.4 GHz
 * channels 1 to 13 in any country, and none at 5 GHz without one, is assumed for the goggles' card. NULL: it starts. */
static const char *refused(const char *conf) {
    char v[256];
    const size_t ssid = strlen(conf_get(conf, "ssid", v, sizeof v));
    if (ssid < 1 || ssid > 32) return "invalid SSID";
    const int channel = atoi(conf_get(conf, "channel", v, sizeof v));
    const int five = !strcmp(conf_get(conf, "hw_mode", v, sizeof v), "a");
    if (five ? channel < 36 || channel > 165 : channel < 1 || channel > 13)
        return "Configured channel not found from the channel list of the current mode";
    if (five && strlen(conf_get(conf, "country_code", v, sizeof v)) != 2) return "Configured channel is not allowed in the world's domain";
    const size_t pass = strlen(conf_get(conf, "wpa_passphrase", v, sizeof v));
    if (strcmp(conf_get(conf, "wpa", v, sizeof v), "") && (pass < 8 || pass > 63)) return "invalid WPA passphrase length (expected 8..63)";
    return NULL;
}

/* ms from its start until the card is ready, and from SIGTERM to its end: `network up` takes 1.0 to 1.2 s on the goggles and
 * `down` 0.4 s. That this is hostapd's share is assumed. */
#define READY_MS 950
#define END_MS   330
static void hostapd_ends(int s) {
    (void)s;
    usleep(END_MS * 1000);
    _exit(0);
}

static int run_hostapd(int argc, char **argv) {
    const char *conf = NULL;
    for (int i = 1; i < argc; i++)
        if (!strcmp(argv[i], "-B") && i + 1 < argc) conf = argv[++i];
    if (!conf) return 2;
    const char *why = refused(conf);
    if (why) return fprintf(stderr, "%s: %s\n", conf, why), 1;
    usleep(READY_MS * 1000);
    pid_t p = fork();
    if (p < 0) return 1;
    if (p > 0) return 0; /* the parent returns to the mod; the child is the daemon */
    setsid();
    int nul = open("/dev/null", O_RDWR);
    if (nul >= 0) {
        dup2(nul, 0);
        dup2(nul, 1);
        dup2(nul, 2);
        close(nul);
    }
    signal(SIGTERM, hostapd_ends);
    for (;;) pause();
}

static int run_hostapd_cli(int argc, char **argv) {
    const char *sock = NULL;
    for (int i = 1; i + 1 < argc; i++)
        if (!strcmp(argv[i], "-p")) sock = argv[++i];
    char conf[512], ch[16];
    snprintf(conf, sizeof conf, "%s/../hostapd.conf", sock ? sock : ".");
    conf_get(conf, "channel", ch, sizeof ch);
    int channel = *ch ? atoi(ch) : 1;
    int freq = freq_of(channel);
    for (int i = 1; i < argc; i++) {
        if (!strcmp(argv[i], "status")) printf("state=ENABLED\nfreq=%d\nchannel=%d\n", freq, channel);
        else if (!strcmp(argv[i], "all_sta")) continue;
        else if (!strcmp(argv[i], "get_config")) printf("interface=%s\nssid=x\nchannel=%d\n", argc > 2 ? argv[2] : "wlan0", channel);
    }
    return 0;
}

static volatile sig_atomic_t g_stop;
static void on_term(int s) {
    (void)s;
    g_stop = 1;
}

static int serve_wpa_supplicant(int argc, char **argv) {
    /* The same as run_wpa_supplicant, with the peer address kept from recvfrom. */
    const char *ifname = NULL, *conf = NULL;
    for (int i = 1; i < argc; i++) {
        if (!strcmp(argv[i], "-i") && i + 1 < argc) ifname = argv[++i];
        else if (!strcmp(argv[i], "-c") && i + 1 < argc) conf = argv[++i];
    }
    if (!ifname || !conf) return 2;
    char text[1024];
    if (read_text(conf, text, sizeof text) <= 0) return 1;
    char *sockdir = conf_value(text, "ctrl_interface");
    if (!sockdir) return 1;
    char run[512];
    snprintf(run, sizeof run, "%s", conf);
    char *slash = strrchr(run, '/');
    if (slash) *slash = 0;
    int fd = socket(AF_UNIX, SOCK_DGRAM, 0);
    if (fd < 0) return 1;
    struct sockaddr_un to = { .sun_family = AF_UNIX };
    snprintf(to.sun_path, sizeof to.sun_path, "%s/%s", sockdir, ifname);
    unlink(to.sun_path);
    if (bind(fd, (struct sockaddr *)&to, sizeof to) < 0) return 1;
    pid_t p = fork();
    if (p < 0) return 1;
    if (p > 0) {
        close(fd);
        return 0;
    }
    setsid();
    int nul = open("/dev/null", O_RDWR);
    if (nul >= 0) {
        dup2(nul, 0);
        dup2(nul, 1);
        dup2(nul, 2);
        close(nul);
    }
    struct sigaction sa = { .sa_handler = on_term };
    sigaction(SIGTERM, &sa, NULL);
    sigaction(SIGINT, &sa, NULL);
    char badfile[600];
    snprintf(badfile, sizeof badfile, "%s/join_bad", run);
    while (!g_stop) {
        char buf[256] = "", out[512] = "";
        struct sockaddr_un from;
        socklen_t fl = sizeof from;
        memset(&from, 0, sizeof from);
        ssize_t n = recvfrom(fd, buf, sizeof buf - 1, 0, (struct sockaddr *)&from, &fl);
        if (n < 0) {
            if (errno == EINTR) continue;
            break;
        }
        buf[n] = 0;
        int bad = access(badfile, F_OK) == 0;
        if (!strncmp(buf, "STATUS", 6))
            snprintf(out, sizeof out, "%s",
                     bad ? "wpa_state=DISCONNECTED\n" : "wpa_state=COMPLETED\nfreq=2437\nssid=home\nip_address=192.168.77.50\n");
        else if (!strncmp(buf, "SIGNAL_POLL", 11))
            snprintf(out, sizeof out, "FREQUENCY=2437\nWIDTH=20 MHz\nCENTER_FRQ1=2437\nRSSI=-52\nAVG_RSSI=-50\nLINKSPEED=65\n");
        else if (!strncmp(buf, "SCAN_RESULTS", 12)) snprintf(out, sizeof out, "bssid / frequency / signal level / flags / ssid\n");
        else snprintf(out, sizeof out, "OK\n");
        sendto(fd, out, strlen(out), 0, (struct sockaddr *)&from, fl);
    }
    close(fd);
    unlink(to.sun_path);
    return 0;
}

static int is_up(const char *ifname) {
    struct ifreq r = { 0 };
    snprintf(r.ifr_name, sizeof r.ifr_name, "%s", ifname);
    const int fd = socket(AF_INET, SOCK_DGRAM | SOCK_CLOEXEC, 0), ok = fd >= 0 && ioctl(fd, SIOCGIFFLAGS, &r) == 0;
    if (fd >= 0) close(fd);
    return ok && (r.ifr_flags & IFF_UP);
}

static int runs(const char *comm) {
    DIR *d = opendir("/proc");
    int found = 0;
    for (struct dirent *e; d && !found && (e = readdir(d));) {
        char path[300], stat[512], name[32], state;
        snprintf(path, sizeof path, "/proc/%s/stat", e->d_name);
        if (atoi(e->d_name) < 1 || read_text(path, stat, sizeof stat) <= 0) continue;
        found = sscanf(stat, "%*d (%31[^)]) %c", name, &state) == 2 && state != 'Z' && !strcmp(name, comm);
    }
    if (d) closedir(d);
    return found;
}

/* One network as iw prints it: 2.4 KB. On the goggles a scan that found 5 to 7 had 2.2 to 2.4 KB for each. */
static void bss(int n, const char *ifname, int freq, int dbm, const char *second, const char *ssid) {
    printf("BSS 02:00:00:00:%02x:%02x(on %s)\n\tTSF: %d usec (0d, 00:00:00)\n\tfreq: %d\n\tbeacon interval: 100 TUs\n"
           "\tcapability: ESS Privacy ShortPreamble ShortSlotTime RadioMeasure (0x1431)\n\tsignal: %d.00 dBm\n\tlast seen: 20 ms ago\n"
           "\tInformation elements from Probe Response frame:\n\tSSID: %s\n\tSupported rates: 1.0* 2.0* 5.5* 11.0* 18.0 24.0 36.0 54.0 \n",
           n >> 8 & 255, n & 255, ifname, n, freq, dbm, ssid);
    printf("\tDS Parameter set: channel %d\n\tERP: Barker_Preamble_Mode\n\tExtended supported rates: 6.0 9.0 12.0 48.0 \n",
           (freq - 2407) / 5);
    printf("\tRSN:\t * Version: 1\n\t\t * Group cipher: CCMP\n\t\t * Pairwise ciphers: CCMP\n\t\t * Authentication suites: PSK\n"
           "\t\t * Capabilities: 16-PTKSA-RC 1-GTKSA-RC (0x000c)\n\tHT capabilities:\n\t\tCapabilities: 0x%s\n",
           *second == 'n' ? "1ad" : "1ef");
    printf("\t\t\tRX LDPC\n\t\t\t%s\n\t\t\tSM Power Save disabled\n\t\t\tRX HT20 SGI\n\t\t\tTX STBC\n\t\t\tRX STBC 1-stream\n"
           "\t\t\tMax AMSDU length: 3839 bytes\n\t\t\tDSSS/CCK HT40\n\t\tMaximum RX AMPDU length 65535 bytes (exponent: 0x003)\n"
           "\t\tMinimum RX AMPDU time spacing: 4 usec (0x05)\n\t\tHT TX/RX MCS rate indexes supported: 0-15\n",
           *second == 'n' ? "HT20" : "HT20/HT40");
    printf(
        "\tHT operation:\n\t\t * primary channel: %d\n\t\t * secondary channel offset: %s\n\t\t * STA channel width: %s\n\t\t * RIFS: 0\n"
        "\t\t * HT protection: no\n\t\t * non-GF present: 1\n\t\t * OBSS non-GF present: 0\n\t\t * dual beacon: 0\n\t\t * dual CTS "
        "protection: 0\n"
        "\t\t * STBC beacon: 0\n\t\t * L-SIG TXOP Prot: 0\n\t\t * PCO active: 0\n\t\t * PCO phase: 0\n",
        (freq - 2407) / 5, *second == 'n' ? "no secondary" : second, *second == 'n' ? "20 MHz" : "any");
    printf("\tWMM:\t * Parameter version 1\n\t\t * u-APSD\n\t\t * BE: CW 15-1023, AIFSN 3\n\t\t * BK: CW 15-1023, AIFSN 7\n"
           "\t\t * VI: CW 7-15, AIFSN 2, TXOP 3008 usec\n\t\t * VO: CW 3-7, AIFSN 2, TXOP 1504 usec\n");
    printf("\tCountry: US\tEnvironment: Indoor/Outdoor\n\t\tChannels [1 - 11] @ 30 dBm\n\tBSS Load:\n\t\t * station count: 2\n"
           "\t\t * channel utilisation: 60/255\n\t\t * available admission capacity: 0 [*32us]\n\tRM enabled capabilities:\n"
           "\t\tCapabilities: 0x72 0x00 0x00 0x00 0x00\n\t\t\tNeighbor Report\n\t\t\tBeacon Passive Measurement\n\t\t\tBeacon Active "
           "Measurement\n"
           "\t\t\tBeacon Table Measurement\n\t\tNonoperating Channel Max Measurement Duration: 0\n\t\tMeasurement Pilot Capability: 0\n");
    printf(
        "\tExtended capabilities:\n\t\t * Extended Channel Switching\n\t\t * BSS Transition\n\t\t * Operating Mode Notification\n"
        "\tHE capabilities:\n\t\tHE MAC Capabilities (0x000801185018):\n\t\t\t+HTC HE Supported\n\t\t\tBSR\n\t\t\tOM Control\n\t\t\tBQR\n"
        "\t\tHE PHY Capabilities: (0x02200e0900af0800000c00):\n\t\t\tHE40/2.4GHz\n\t\t\tLDPC Coding in Payload\n\t\t\tNDP with 4x HE-LTF "
        "and 3.2us GI\n"
        "\t\t\tSU Beamformer\n\t\t\tSU Beamformee\n\t\t\tPPE Threshold Present\n\t\tHE RX MCS and NSS set <= 80 MHz\n"
        "\t\t\t1 streams: MCS 0-11\n\t\t\t2 streams: MCS 0-11\n\t\tHE TX MCS and NSS set <= 80 MHz\n\t\t\t1 streams: MCS 0-11\n"
        "\t\t\t2 streams: MCS 0-11\n");
}

/* Who is on the hotspot is a port of the bridge that the card is here, and off it until Client.plug (goggles/air.py). */
static void cut_off(const char *ifname) {
    const int fd = socket(AF_INET, SOCK_DGRAM | SOCK_CLOEXEC, 0);
    struct if_nameindex *all = if_nameindex();
    for (struct if_nameindex *i = all; fd >= 0 && i && i->if_index; i++) {
        struct ifreq r = { .ifr_ifindex = (int)i->if_index };
        snprintf(r.ifr_name, sizeof r.ifr_name, "%s", ifname);
        ioctl(fd, SIOCBRDELIF, &r); /* refused for one that is no port of it */
    }
    if (all) if_freenameindex(all);
    if (fd >= 0) close(fd);
}

/* iw dev IF scan [freq N...]. Times and what it finds are the goggles', see docs/wifi.md. With the hotspot on, one of 2.4 GHz finds
 * nothing, and a device on it was gone from the first scan on. That one of all channels does that too is assumed. */
static int run_iw(int argc, char **argv) {
    if (argc < 4 || strcmp(argv[1], "dev") || strcmp(argv[3], "scan")) return 0;
    if (!is_up(argv[2])) return fprintf(stderr, "command failed: Network is down (-100)\n"), 156;
    FILE *f = fopen("/dev/networks", "r");
    const int hotspot = runs("hostapd");
    int only_24 = argc > 5;
    for (int i = 5; i < argc; i++) only_24 &= atoi(argv[i]) < 3000;
    int freq, dbm, takes_ms = only_24 ? (hotspot ? 700 : 620) : hotspot ? 2100 : 1700, n = 0;
    char line[128], second[8], ssid[33];
    if (f && fgets(line, sizeof line, f) && sscanf(line, "takes %d ms", &takes_ms) != 1) rewind(f);
    if (hotspot) cut_off(argv[2]);
    usleep((useconds_t)takes_ms * 1000);
    while (!(hotspot && only_24) && f && fgets(line, sizeof line, f)) {
        if (sscanf(line, "%d %d %7s %32[^\n]", &freq, &dbm, second, ssid) != 4) continue;
        int asked = argc < 6;
        for (int i = 5; i < argc; i++) asked |= atoi(argv[i]) == freq;
        if (asked) bss(++n, argv[2], freq, dbm, second, ssid);
    }
    if (f) fclose(f);
    return 0;
}

int main(int argc, char **argv) {
    const char *role = base(argv[0]);
    if (!strcmp(role, "hostapd")) return run_hostapd(argc, argv);
    if (!strcmp(role, "hostapd_cli")) return run_hostapd_cli(argc, argv);
    if (!strcmp(role, "wpa_supplicant")) return serve_wpa_supplicant(argc, argv);
    if (!strcmp(role, "wpa_cli")) {
        for (int i = 1; i < argc; i++) {
            if (!strcmp(argv[i], "status")) printf("wpa_state=COMPLETED\nfreq=2437\nssid=home\n");
            else if (!strcmp(argv[i], "signal_poll")) printf("FREQUENCY=2437\nWIDTH=20 MHz\nCENTER_FRQ1=2437\nAVG_RSSI=-50\n");
            else printf("OK\n");
        }
        return 0;
    }
    if (!strcmp(role, "getprop")) {
        printf("stopped\n");
        return 0;
    }
    if (!strcmp(role, "iw")) return run_iw(argc, argv);
    return 2;
}
