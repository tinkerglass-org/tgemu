/* SPDX-License-Identifier: AGPL-3.0-or-later */
/* Between the stand-ins for the display library (hal.c), which opens every device, and for the decoder's (vcodec.c). */
#ifndef TGEMU_VDEC_H
#define TGEMU_VDEC_H
typedef struct {
    int (*open)(const void *cfg);
    int (*start)(const void *cfg);
    int (*stop)(void);
} vdec_calls;
#endif
