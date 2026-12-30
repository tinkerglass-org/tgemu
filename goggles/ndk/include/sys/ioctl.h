/* SPDX-License-Identifier: AGPL-3.0-or-later */
/* bionic's ioctl takes an int, glibc's an unsigned long: a mod that defines its own has to match the goggles' */
#ifndef TGEMU_SYS_IOCTL_H
#define TGEMU_SYS_IOCTL_H
#define ioctl glibc_ioctl
#include_next <sys/ioctl.h>
#undef ioctl
int ioctl(int fd, int request, ...);
#endif
