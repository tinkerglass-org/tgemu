/* SPDX-License-Identifier: AGPL-3.0-or-later */
/* /system/bin/dji_glasses of the rig: a stand-in for DJI's UI program, ours from end to end (goggles/ui/standin.h). */
#include <signal.h>
#include <stdio.h>
#include <string.h>

#include "standin.h"

int main(int argc, char **argv) {
    if (argc > 1 && !strcmp(argv[1], "--what")) {
        puts("stand-in");
        return 0;
    }
    signal(SIGPIPE, SIG_IGN);
    fonts_load();
    screens_make();
    EwGuiRun(screens_turn);
}
