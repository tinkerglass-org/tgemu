/* SPDX-License-Identifier: AGPL-3.0-or-later */
/* The stand-in for DJI's UI. It is ours: it draws plain boxes and words that nobody takes for DJI's.
 *
 * What it keeps of the real one is what the platform and the mods hold on to: the names of functions and classes that they look up or hook, how
 * those are called (each through the PLT, so that a preload gets it), and the few offsets in objects that they read. Sources of these: the
 * comments and code of core.display, core.menu and the mods, not DJI's files.
 */
#ifndef TGEMU_STANDIN_H
#define TGEMU_STANDIN_H

#include <stddef.h>
#include <stdint.h>

#define EXPORT __attribute__((visibility("default")))
#define W      1920
#define H      1080

typedef struct {
    int x, y;
} XPoint;
typedef struct {
    int x1, y1, x2, y2;
} XRect;
typedef struct view view;
typedef struct {
    uint32_t *px;
    int stride;
} canvas;

/* A class: its name, its ancestor at 0x10 (Quality of Life walks up there), how it draws. */
typedef struct vmt {
    const char *name;
    size_t size;
    const struct vmt *ancestor;
    void (*draw)(void *self, void *to, XRect clip, XPoint at, int opacity, int blend);
    void *more[60];
} vmt;

/* A bitmap's memory. */
typedef struct {
    int format, w, h, delay, reserved, frames;
    uint32_t *px;
} raw_bitmap;

/* The object around it: core.display and core.menu fill 40 to 65 by hand. */
typedef struct {
    const vmt *is;
    char pad[32];
    raw_bitmap *raw;
    int delay, frames, w, h;
    char lazy, whole, pad2[6];
} bitmap;

struct view {
    const vmt *is;
    view *owner;
    int visible, enabled;
    XRect at; /* in the coordinates of the group it is in */
    int opacity;
    char pad[0x8c - 0x2c];
    int image_opacity; /* 0x8c: Quality of Life */
    char pad2[8];
    view *focus; /* 0x98: core.display */
    view **kid;
    int kids, room;
    bitmap *image;
    int frame;
    const uint16_t *text;
    const void *font;
    int align; /* -1 left, 0 middle, 1 right */
    uint8_t rgba[4];
    char pad3[584 - 0xd8];
    void *data; /* slot 73, a menu's data source: core.menu */
    void *extra[8];
};

/* compiled-in pictures and sheets (OSD Fonts, Themes) */
typedef struct {
    int opaque[4];
    unsigned pixel1, pixel2;
} frame_resource;
typedef struct {
    unsigned magic;
    int format, w, h, delay, frames;
    const unsigned short *mapping;
    const frame_resource *frame;
    const void *pixel1, *pixel2;
    const unsigned *clut;
    int compressed;
    const char *name;
} picture_resource;
typedef struct {
    int language, style;
    const void *block;
    int reserved;
} resource_entry;
typedef struct {
    const resource_entry *entry;
    long count, reserved;
} resource;
typedef struct {
    void *px;
    int pitch_x, pitch_y;
    void *px2;
    int pitch2_x, pitch2_y;
    unsigned *clut;
} surface;

/* ew.c */
extern EXPORT const vmt __vmt_CoreGroup, __vmt_ViewsImage, __vmt_ViewsText, __vmt_ViewsFrame, __vmt_ResourcesBitmap;
void *EwNewObjectIndirect(const void *is, int unused);
void *EwCreateBitmap(int format, XPoint size, XPoint delay, int frames);
void *EwLoadResource(const void *what, const void *is);
void *EwGetAutoObject(void *reference, const void *is);
const void *EwNewStringAnsi(const char *text);
const void *EwShareString(const void *text);
void ew_keep(view *v); /* one that is in no group and stays */
void *ew_pack(const void *data, size_t n, size_t *packed);
void EwGuiRun(void (*turn)(void));
void CoreGroup__Add(void *group, void *v, int order);
void CoreGroup__Remove(void *group, void *v);
void CoreGroup__InvalidateArea(void *group, XRect r);
void CoreGroup__RestackTop(void *group, void *v);
void CoreRectView__OnSetBounds(void *v, XRect r);
void CoreGroup_OnSetVisible(void *v, int on);
void ViewsImage_OnSetBitmap(void *v, void *b);
uint32_t EwPackColor(int r, int g, int b, int a);

/* views.c: small helpers for the screens */
extern const void *font_small, *font_body, *font_title, *font_osd[4];
void fonts_load(void);
view *group_of(const vmt *is, view *in, XRect at);
view *text_in(view *in, XRect at, const void *font, uint32_t rgb, int align, const char *s);
view *box_in(view *in, XRect at, uint32_t rgb, int alpha);
view *image_in(view *in, XRect at, bitmap *b);
void text_set(view *t, const char *s);
void clear(view *group);
extern view *root;

/* screens.c */
void screens_make(void);
void screens_turn(void);

#define CLASS(name, parent, drawing, type) EXPORT const vmt __vmt_##name = { #name, sizeof(type), parent, drawing, { 0 } }
#endif
