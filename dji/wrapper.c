/* SPDX-License-Identifier: AGPL-3.0-or-later */
/* Bound over /system/bin/dji_glasses in the sandbox and in the VM: tgd sets LD_PRELOAD
 * to the installed TinkerGlass modules; append the emulator's hardware shims
 * and exec the real UI binary. */
#include <stdlib.h>
#include <stdio.h>
#include <unistd.h>

int main(int argc, char **argv) {
    (void)argc;
    const char *tg = getenv("LD_PRELOAD");
    const char *emu = getenv("TGEMU_APP_PRELOAD");
    char buf[8192];
    if (emu && *emu) {
        if (tg && *tg) snprintf(buf, sizeof buf, "%s:%s", tg, emu);
        else snprintf(buf, sizeof buf, "%s", emu);
        setenv("LD_PRELOAD", buf, 1);
    }
    const char *ui = getenv("TGEMU_UI"); /* where the VM has it */
    execv(ui ? ui : "/shims/dji_glasses.real", argv);
    perror("execv dji_glasses");
    return 127;
}
