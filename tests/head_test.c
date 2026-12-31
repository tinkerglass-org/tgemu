/* SPDX-License-Identifier: AGPL-3.0-or-later */
/* What the stand-ins of the MCU send (goggles/ui/head.h), printed: head_test FILE PACKETS [the packet before which it stands still 0.5 s] */
#include <stdio.h>
#include <stdlib.h>

#include "../goggles/ui/head.h"

int main(int argc, char **argv) {
    const rig_head *head = argc > 2 ? head_open(argv[1]) : NULL;
    if (!head) return 1;
    const int stall = argc > 3 ? atoi(argv[3]) : -1;
    int64_t at = 0;
    for (int i = 0; i < atoi(argv[2]); i++) {
        if (i == stall) usleep(500000);
        if (i % 7 == 3) usleep(8000); /* the hub at work: it must not shift the ones after it */
        head_packet p;
        head_next(head, &at, &p);
        printf("%lld %lld %u %u %.7f %.7f %.7f %.7f\n", (long long)head_now(), (long long)(at - head->from_us), p.us, p.hz, p.q[0], p.q[1],
               p.q[2], p.q[3]);
    }
    return 0;
}
