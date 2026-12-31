/* SPDX-License-Identifier: AGPL-3.0-or-later */
/* What the stand-ins, init (goggles/init.py) and the page (goggles/page.py) agree on. Those two read the numbers from here: keep one #define a line. */
#ifndef TGEMU_RIG_H
#define TGEMU_RIG_H

#define RIG_INPUT_SOCKET "/dev/input/.socket"
#define RIG_INPUT_STATE  "/dev/input/.state"
#define RIG_CLOCK        "/dev/clock_shift"
#define RIG_NAME         64
#define RIG_STATE        192
#define RIG_DEVICES      16
#define RIG_HELLO        0xfff0
#define RIG_GRAB         0xfff1

#define RIG_DISPLAY "/dev/display" /* or what TGEMU_DISPLAY names, outside of the rig */
#define RIG_PLANES  8
#define RIG_EYES    2 /* VOP 0, the left eye and all of the picture in 2D, and VOP 1 */
#define RIG_VIDEO   4
#define RIG_TURNS   4096
#define RIG_LEVELS  32
#define RIG_HEAD    "/dev/head"
#define RIG_POSES   65536

#include <stdint.h>

/* How the head turns (head.h, goggles/head.py): the poses of a track, in seconds from its start and degrees. Even seq: whole. */
typedef struct {
    float s, angle[3]; /* yaw, pitch, roll */
} rig_pose;
typedef struct {
    uint32_t seq, n;
    int64_t clock_us, from_us; /* CLOCK_MONOTONIC when the MCU's clock was 0, and when the track began */
    uint32_t repeats, unused;
    rig_pose pose[RIG_POSES];
} rig_head;
_Static_assert(sizeof(rig_head) == 32 + 16 * RIG_POSES, "goggles/head.py writes it");

/* One plane of the display controller, as its owner last had it latched. Even seq: whole. */
typedef struct {
    uint32_t seq, on, nv12, w, h, stride, chroma, order, global, alpha;
    int32_t x, y;            /* where the plane's top left corner is on the panel */
    uint32_t cx, cy, cw, ch; /* the part of the picture that is shown; cw 0: all of it */
    uint64_t shown;          /* pictures */
    char buffer[72];         /* the file with its pixels */
} rig_plane;

typedef struct {
    uint32_t count, drop, repeat, total_repeat; /* as /proc/display/plane has them */
    int32_t pid;
    uint32_t rest[3];
} rig_count;

/* What the video plane showed in one refresh. A test finds the number of its picture in `level` (apps/clips.py), whatever a program reports. */
typedef struct {
    uint64_t sync_us, pts; /* CLOCK_MONOTONIC; the picture's own time */
    uint32_t count, fresh; /* pictures so far; 1: this one is new, 0: shown again */
    uint32_t cx, cy;
    uint8_t level[RIG_LEVELS]; /* brightness at (16 + 32 n, 16) of the picture */
} rig_turn;

typedef struct {
    rig_plane plane[RIG_EYES][RIG_PLANES];
    rig_count count[RIG_EYES][RIG_PLANES];
    uint32_t timing; /* 0 or 2011: 1920x1080 at 100 Hz, 1901: 1280x720 an eye at 60 Hz */
    uint32_t turns;  /* refreshes of the video plane since it has an owner that showed something, all owners */
    rig_turn turn[RIG_TURNS];
} rig_panel;
#define RIG_3D 1901

/* The newest whole picture of the goggles, whichever UI made it: this, then h lines of `stride` bytes at 64. */
#define RIG_FRAME_MAGIC 0x52464754
typedef struct {
    uint32_t magic, seq;           /* "TGFR"; odd while it is written, 2 more with each picture */
    uint32_t w, h, stride, format; /* 0: BGRA, 8 bits each, alpha not used */
    uint32_t rest[10];
} rig_frame;
_Static_assert(sizeof(rig_frame) == 64, "the pixels start there");

_Static_assert(sizeof(rig_plane) == 144 && sizeof(rig_count) == 32 && sizeof(rig_turn) == 64, "apps/display.py reads them");
#endif
