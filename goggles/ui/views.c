/* SPDX-License-Identifier: AGPL-3.0-or-later */
/* Boxes and words for the screens. */
#include <stdlib.h>
#include <string.h>

#include "standin.h"

const void *font_small, *font_body, *font_title, *font_osd[4];
void *font_file(const char *path, const char *name);

#define FONT(file, name) font_file("/system/fonts/standin/" file ".tgf", name)
void fonts_load(void) {
    font_small = FONT("small", "small");
    font_body = FONT("body", "body");
    font_title = FONT("title", "title");
    font_osd[0] = FONT("humanist-small", "DuFontOSDFontSize22");
    font_osd[1] = FONT("small", "DuFontOSDFontSize26");
    font_osd[2] = FONT("humanist-body", "DuFontOSDFontSize32");
    font_osd[3] = FONT("body", "DuFontOSDFontSize38");
}

view *group_of(const vmt *is, view *in, XRect at) {
    view *v = EwNewObjectIndirect(is, 0);
    v->at = at;
    if (in) CoreGroup__Add(in, v, 0);
    return v;
}
static void colour(view *v, uint32_t rgb, int alpha) {
    v->rgba[0] = (uint8_t)(rgb >> 16), v->rgba[1] = (uint8_t)(rgb >> 8), v->rgba[2] = (uint8_t)rgb, v->rgba[3] = (uint8_t)alpha;
}
view *text_in(view *in, XRect at, const void *font, uint32_t rgb, int align, const char *s) {
    view *v = EwNewObjectIndirect(&__vmt_ViewsText, 0);
    v->at = at, v->font = font, v->align = align, v->text = EwNewStringAnsi(s);
    colour(v, rgb, 255);
    CoreGroup__Add(in, v, 0);
    return v;
}
view *box_in(view *in, XRect at, uint32_t rgb, int alpha) {
    view *v = EwNewObjectIndirect(&__vmt_ViewsFrame, 0);
    v->at = at;
    colour(v, rgb, alpha);
    CoreGroup__Add(in, v, 0);
    return v;
}
view *image_in(view *in, XRect at, bitmap *b) {
    view *v = EwNewObjectIndirect(&__vmt_ViewsImage, 0);
    v->at = at, v->image = b;
    CoreGroup__Add(in, v, 0);
    return v;
}
void text_set(view *t, const char *s) {
    const void *w = EwNewStringAnsi(s);
    if (t->text == w) return;
    t->text = w;
    if (t->owner) CoreGroup__InvalidateArea(t->owner, t->at);
}
void clear(view *group) {
    while (group->kids) CoreGroup__Remove(group, group->kid[group->kids - 1]);
}
