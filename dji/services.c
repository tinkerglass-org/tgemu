/* SPDX-License-Identifier: AGPL-3.0-or-later */
/* Starts DJI's own background services beside TinkerGlass's tgd in one sandbox, so that the ones that run without
 * hardware (the system, config store, ar_home and charger services) are alive as on the goggles. Static: the platform's
 * loader must not see it, and it is started in the place of tgd. A service that ends is started again, as init does. */
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#define NSERVICES 4
static const char *const SERVICES[NSERVICES] = { "dji_config_store", "dji_sys", "dji_arhome", "dji_charger" };
static pid_t children[NSERVICES];
static volatile sig_atomic_t stopping;

static void stop(int sig) {
    (void)sig;
    stopping = 1;
}

/* argv: argv[0] is what to run; log: file to send stdout and stderr to, or NULL to inherit. */
static pid_t spawn(char *const argv[], const char *log) {
    pid_t pid = fork();
    if (pid != 0) return pid;
    signal(SIGPIPE, SIG_DFL); /* ignored is inherited through exec */
    int devnull = open("/dev/null", O_RDONLY);
    if (devnull >= 0) dup2(devnull, 0);
    if (log) {
        int fd = open(log, O_WRONLY | O_CREAT | O_APPEND, 0644);
        if (fd >= 0) {
            dup2(fd, 1);
            dup2(fd, 2);
        }
    }
    execv(argv[0], argv);
    dprintf(2, "services: %s: %s\n", argv[0], strerror(errno));
    _exit(127);
}

static pid_t start_service(int i) {
    char path[96], log[128], *line[] = { path, NULL };
    snprintf(path, sizeof path, "/system/bin/%s", SERVICES[i]);
    snprintf(log, sizeof log, "/tmp/service-logs/%s.log", SERVICES[i]);
    return spawn(line, log);
}

int main(int argc, char **argv) {
    if (argc < 2) {
        dprintf(2, "usage: services PROGRAM [ARG...]\n");
        return 2;
    }
    signal(SIGTERM, stop);
    signal(SIGINT, stop);
    signal(SIGPIPE, SIG_IGN);
    mkdir("/tmp/service-logs", 0755);
    for (int i = 0; i < NSERVICES; i++) children[i] = start_service(i);
    pid_t main_process = spawn(argv + 1, NULL);
    if (main_process < 0) return 1;
    int status = 0, main_done = 0;
    while (!stopping && !main_done) {
        pid_t done;
        while ((done = waitpid(-1, &status, WNOHANG)) > 0) {
            if (done == main_process) {
                main_done = 1;
                break;
            }
            for (int i = 0; i < NSERVICES; i++)
                if (children[i] == done) {
                    dprintf(2, "services: %s ended, starting it again\n", SERVICES[i]);
                    children[i] = start_service(i);
                }
        }
        if (done < 0 && errno == ECHILD) break;
        struct timespec ts = { 0, 200000000 };
        nanosleep(&ts, NULL);
    }
    for (int i = 0; i < NSERVICES; i++)
        if (children[i] > 0) kill(children[i], SIGTERM);
    for (int i = 0; i < NSERVICES; i++)
        if (children[i] > 0)
            while (waitpid(children[i], NULL, 0) > 0) {}
    if (!main_done) kill(main_process, SIGTERM);
    return main_done && WIFEXITED(status) ? WEXITSTATUS(status) : 1;
}
