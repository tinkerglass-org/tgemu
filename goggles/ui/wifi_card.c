/* SPDX-License-Identifier: AGPL-3.0-or-later */
/* Stand-ins for the goggles' Wi-Fi daemons on this PC (the radio cannot run in a network namespace):
 * hostapd (stays alive; the veth pair is already associated), hostapd_cli (answers ENABLED and the
 * channel from hostapd.conf), wpa_supplicant (answers STATUS/SIGNAL_POLL/SCAN on the control socket
 * the network program polls directly), wpa_cli, getprop, iw. One binary copied under each name;
 * the role is its argv[0] basename. Everything is a stand-in for the sprdwl driver, not the mod. */
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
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

static int run_hostapd(int argc, char **argv) {
    const char *conf = NULL;
    for (int i = 1; i < argc; i++)
        if (!strcmp(argv[i], "-B") && i + 1 < argc) conf = argv[++i];
    if (!conf) return 2;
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
    signal(SIGTERM, SIG_DFL);
    for (;;) pause();
}

static int run_hostapd_cli(int argc, char **argv) {
    const char *sock = NULL;
    for (int i = 1; i + 1 < argc; i++)
        if (!strcmp(argv[i], "-p")) sock = argv[++i];
    char conf[512], text[1024], *ch = NULL;
    snprintf(conf, sizeof conf, "%s/../hostapd.conf", sock ? sock : ".");
    if (read_text(conf, text, sizeof text) > 0) ch = conf_value(text, "channel");
    int channel = ch ? atoi(ch) : 1;
    int freq = 2407 + 5 * channel;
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
    if (!strcmp(role, "iw")) return 0;
    return 2;
}
