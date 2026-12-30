/* SPDX-License-Identifier: AGPL-3.0-or-later */
/* An unprivileged PC cannot give threads SCHED_FIFO/SCHED_RR; DJI's task
 * helpers treat the refusal as a failed thread. Priorities do not change what
 * the UI draws here, so accept them and leave the policy alone. */
#include "shim.h"
#include <pthread.h>
#include <sched.h>

EXPORT int pthread_attr_setschedpolicy(pthread_attr_t *a, int policy) {
    (void)a;
    (void)policy;
    return 0;
}
EXPORT int pthread_attr_setschedparam(pthread_attr_t *a, const struct sched_param *p) {
    (void)a;
    (void)p;
    return 0;
}
EXPORT int pthread_attr_getinheritsched(const pthread_attr_t *a, int *s) {
    (void)a;
    if (s) *s = PTHREAD_INHERIT_SCHED;
    return 0;
}
EXPORT int pthread_attr_setinheritsched(pthread_attr_t *a, int s) {
    (void)a;
    (void)s;
    return 0;
}
EXPORT int sched_setscheduler(pid_t pid, int policy, const struct sched_param *p) {
    (void)pid;
    (void)policy;
    (void)p;
    return 0;
}
EXPORT int pthread_setschedparam(pthread_t t, int policy, const struct sched_param *p) {
    (void)t;
    (void)policy;
    (void)p;
    return 0;
}
