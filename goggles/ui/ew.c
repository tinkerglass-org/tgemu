/* SPDX-License-Identifier: AGPL-3.0-or-later */
/* The engine under the stand-in UI: objects, groups, bitmaps, fonts, drawing into the display's buffers, and the loop. */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#include "rig.h"
#include "standin.h"

_Static_assert(offsetof(bitmap, raw) == 40 && offsetof(bitmap, delay) == 48 && offsetof(bitmap, w) == 56 && offsetof(bitmap, whole) == 65 &&
                   offsetof(raw_bitmap, w) == 4 && offsetof(raw_bitmap, delay) == 12 && offsetof(raw_bitmap, frames) == 20 &&
                   offsetof(view, image_opacity) == 0x8c && offsetof(view, focus) == 0x98 && offsetof(view, data) == 584 &&
                   offsetof(vmt, ancestor) == 16,
               "the platform reads these");

/* ---- objects. What is in no group at the end of a round is freed then, as in the real one: a mod that keeps a pointer to it reads poison ---- */
static void **all;
static int nall, room_all, dirty_heap;
static view *kept[64];
static int nkept;
view *root;

EXPORT void *EwNewObjectIndirect(const void *is, int unused) {
    (void)unused;
    const vmt *c = is;
    void *o = calloc(1, c->size);
    if (!o) abort();
    *(const vmt **)o = c;
    if (c != &__vmt_ResourcesBitmap) {
        view *v = o;
        v->visible = v->enabled = 1;
        v->opacity = v->image_opacity = 255;
    }
    if (nall == room_all) all = realloc(all, sizeof *all * (size_t)(room_all = room_all ? room_all * 2 : 256));
    all[nall++] = o;
    dirty_heap = 1;
    return o;
}

void ew_keep(view *v) {
    if (nkept < 64) kept[nkept++] = v;
}

#define MARK 0x4d41524bu
static void mark(view *v) {
    if (!v) return;
    ((uint32_t *)v->pad)[0] = MARK;
    if (v->image) ((uint32_t *)v->image->pad)[0] = MARK;
    for (int i = 0; i < v->kids; i++) mark(v->kid[i]);
}

static void collect(void) {
    if (!dirty_heap) return;
    dirty_heap = 0;
    mark(root);
    for (int i = 0; i < nkept; i++) mark(kept[i]);
    int n = 0;
    for (int i = 0; i < nall; i++) {
        view *v = all[i];
        const int is_bitmap = v->is == &__vmt_ResourcesBitmap;
        uint32_t *m = is_bitmap ? (uint32_t *)((bitmap *)v)->pad : (uint32_t *)v->pad;
        if (*m == MARK) {
            *m = 0;
            all[n++] = v;
            continue;
        }
        if (is_bitmap) {
            raw_bitmap *raw = ((bitmap *)v)->raw;
            if (raw) {
                memset(raw, 0x5a, sizeof *raw);
                free(raw);
            }
        } else free(v->kid);
        const size_t size = v->is->size;
        memset(v, 0x5a, size);
        free(v);
    }
    nall = n;
}

EXPORT void *EwGetAutoObject(void *reference, const void *is) {
    void **slot = reference;
    if (!*slot) ew_keep(*slot = EwNewObjectIndirect(is, 0));
    return *slot;
}

EXPORT const void *EwNewStringAnsi(const char *text) {
    static struct {
        char *text;
        uint16_t *wide;
    } known[512];
    static int n;
    for (int i = 0; i < n; i++)
        if (!strcmp(known[i].text, text)) return known[i].wide;
    if (n == 512) return known[0].wide;
    uint16_t *w = calloc(strlen(text) + 1, sizeof *w);
    for (size_t i = 0; w && text[i]; i++) w[i] = (unsigned char)text[i];
    known[n].text = strdup(text);
    return known[n++].wide = w;
}
EXPORT const void *EwShareString(const void *text) { return text; }

/* ---- groups ---- */
static XRect cut(XRect a, XRect b) {
    if (a.x1 < b.x1) a.x1 = b.x1;
    if (a.y1 < b.y1) a.y1 = b.y1;
    if (a.x2 > b.x2) a.x2 = b.x2;
    if (a.y2 > b.y2) a.y2 = b.y2;
    return a;
}
static int empty(XRect r) { return r.x1 >= r.x2 || r.y1 >= r.y2; }

#define BUFFERS 3
#define AREAS   12
static struct {
    XRect area[AREAS];
    int n;
} stale[BUFFERS]; /* of each buffer, what it does not show yet */
static int changed;

static void invalid(XRect r) {
    r = cut(r, (XRect){ 0, 0, W, H });
    if (empty(r)) return;
    changed = 1;
    for (int b = 0; b < BUFFERS; b++) {
        if (stale[b].n < AREAS) {
            stale[b].area[stale[b].n++] = r;
            continue;
        }
        XRect *all_of = &stale[b].area[0];
        for (int i = 1; i <= AREAS; i++) {
            const XRect a = i < AREAS ? stale[b].area[i] : r;
            *all_of = (XRect){ a.x1 < all_of->x1 ? a.x1 : all_of->x1, a.y1 < all_of->y1 ? a.y1 : all_of->y1,
                               a.x2 > all_of->x2 ? a.x2 : all_of->x2, a.y2 > all_of->y2 ? a.y2 : all_of->y2 };
        }
        stale[b].n = 1;
    }
}

EXPORT void CoreGroup__InvalidateArea(void *group, XRect r) {
    const view *g = group;
    for (; g != root; g = g->owner) {
        if (!g || !g->visible) return;
        r = cut((XRect){ r.x1 + g->at.x1, r.y1 + g->at.y1, r.x2 + g->at.x1, r.y2 + g->at.y1 }, g->at);
    }
    invalid(r);
}
static void redraw(const view *v) {
    if (v->owner) CoreGroup__InvalidateArea(v->owner, v->at);
}

EXPORT void CoreGroup__Add(void *group, void *what, int order) {
    (void)order;
    view *g = group, *v = what;
    if (g->kids == g->room) g->kid = realloc(g->kid, sizeof *g->kid * (size_t)(g->room = g->room ? g->room * 2 : 8));
    g->kid[g->kids++] = v;
    v->owner = g;
    if (!g->focus && v->enabled && v->is != &__vmt_ViewsImage && v->is != &__vmt_ViewsText && v->is != &__vmt_ViewsFrame) g->focus = v;
    redraw(v);
}
EXPORT void CoreGroup__Remove(void *group, void *what) {
    view *g = group, *v = what;
    for (int i = 0; i < g->kids; i++) {
        if (g->kid[i] != v) continue;
        redraw(v);
        memmove(g->kid + i, g->kid + i + 1, sizeof *g->kid * (size_t)(--g->kids - i));
        v->owner = NULL;
        if (g->focus == v) g->focus = NULL;
        dirty_heap = 1;
        return;
    }
}
EXPORT void CoreGroup__RestackTop(void *group, void *what) {
    view *g = group;
    for (int i = 0; i < g->kids - 1; i++) {
        if (g->kid[i] != what) continue;
        memmove(g->kid + i, g->kid + i + 1, sizeof *g->kid * (size_t)(g->kids - 1 - i));
        g->kid[g->kids - 1] = what;
        redraw(what);
    }
}
EXPORT int CoreGroup_CountViews(void *g) { return ((view *)g)->kids; }
EXPORT void *CoreGroup_GetViewAtIndex(void *g, int i) { return i >= 0 && i < ((view *)g)->kids ? ((view *)g)->kid[i] : NULL; }
EXPORT unsigned char CoreGroup_OnGetVisible(void *v) { return (unsigned char)((view *)v)->visible; }
EXPORT int CoreGroup_OnGetOpacity(void *v) { return ((view *)v)->opacity; }

EXPORT void CoreRectView__OnSetBounds(void *what, XRect r) {
    view *v = what;
    if (!memcmp(&v->at, &r, sizeof r)) return;
    redraw(v);
    v->at = r;
    redraw(v);
}
static void set_visible(view *v, int on) {
    on = on != 0;
    if (v->visible == on) return;
    redraw(v);
    v->visible = on;
    redraw(v);
}
EXPORT void CoreGroup_OnSetVisible(void *v, int on) { set_visible(v, on); }
EXPORT void CoreGroup__OnSetVisible(void *v, unsigned char on) { set_visible(v, on); }
static void set_opacity(view *v, int to) {
    if (v->opacity == to) return;
    v->opacity = to;
    redraw(v);
}
EXPORT void CoreGroup_OnSetOpacity(void *v, int to) { set_opacity(v, to); }
EXPORT void CoreGroup__OnSetOpacity(void *v, int to) { set_opacity(v, to); }
EXPORT void CoreGroup_OnSetEnabled(void *what, int on) {
    view *v = what;
    v->enabled = on != 0;
    if (!on && v->owner && v->owner->focus == v) v->owner->focus = NULL;
}
EXPORT void ViewsImage_OnSetBitmap(void *v, void *b) {
    ((view *)v)->image = b;
    dirty_heap = 1;
    redraw(v);
}
EXPORT void ViewsImage_OnSetOpacity(void *what, int to) {
    view *v = what;
    if (v->image_opacity == to) return;
    v->image_opacity = to;
    redraw(v);
}

/* ---- bitmaps ---- */
EXPORT void *EwCreateBitmap(int format, XPoint size, XPoint delay, int frames) {
    (void)delay;
    if (size.x < 1 || size.y < 1 || frames < 1) return NULL;
    const size_t n = (size_t)size.x * (size_t)size.y * (size_t)frames * 4;
    raw_bitmap *b = calloc(1, sizeof *b + n);
    if (!b) return NULL;
    *b = (raw_bitmap){ format, size.x, size.y, 0, 0, frames, (uint32_t *)(b + 1) };
    return b;
}
EXPORT void *EwLockBitmap(void *what, int frame, XRect area, int rd, int wr) {
    (void)rd;
    (void)wr;
    static struct {
        uint32_t *px;
        int pitch_x, pitch_y;
    } lock;
    const raw_bitmap *b = what;
    if (area.x1 < 0 || area.y1 < 0 || area.x2 > b->w || area.y2 > b->h || frame < 0 || frame >= b->frames) return NULL;
    lock.px = b->px + (size_t)frame * (size_t)b->w * (size_t)b->h + (size_t)area.y1 * (size_t)b->w + area.x1;
    lock.pitch_x = 4, lock.pitch_y = b->w * 4;
    return &lock;
}
EXPORT void EwUnlockBitmap(void *lock) { (void)lock; }

/* ---- compiled-in pictures: straight RGBA, packed with a dictionary of up to 12 bits (OSD Fonts reads and makes the same) ---- */
static int unpack(const unsigned char *src, unsigned char *dst, size_t want) {
    static struct {
        short before;
        unsigned short length;
        unsigned char last, first;
    } d[4096];
    for (int i = 0; i < 256; i++) d[i].before = -1, d[i].length = 1, d[i].last = d[i].first = (unsigned char)i;
    size_t bit = 0, out = 0;
    int next = 258, width = 9, had = -1;
    while (out < want) {
        uint32_t v;
        memcpy(&v, src + bit / 8, 4);
        const int c = (int)(v >> (bit & 7)) & ((1 << width) - 1);
        bit += (size_t)width;
        if (c == 257) break;
        if (c == 256) {
            next = 258, width = 9, had = -1;
            continue;
        }
        if (c > next || (c == next && had < 0)) return -1;
        const int from = c == next ? had : c, n = d[from].length + (c == next);
        if (out + (size_t)n > want) return -1;
        for (int k = d[from].length - 1, at = from; k >= 0; at = d[at].before, k--) dst[out + (size_t)k] = d[at].last;
        if (c == next) dst[out + (size_t)n - 1] = d[had].first;
        if (had >= 0 && next < 4096) {
            d[next].before = (short)had, d[next].length = d[had].length + 1, d[next].last = dst[out], d[next].first = d[had].first;
            if (++next == 1 << width && width < 12) width++;
        }
        out += (size_t)n;
        had = c;
    }
    return out == want ? 0 : -1;
}
/* As plain as the format allows: every byte by itself, the dictionary emptied before the codes grow. */
void *ew_pack(const void *data, size_t n, size_t *packed) {
    unsigned char *out = calloc(1, n * 9 / 8 + n / 200 * 2 + 16);
    size_t bit = 0;
    for (size_t i = 0; out && i < n; i++)
        for (int k = i % 250 ? 1 : 0; k < 2; k++, bit += 9) {
            const uint32_t v = (uint32_t)(k ? ((const unsigned char *)data)[i] : 256) << (bit & 7);
            out[bit / 8] |= (unsigned char)v, out[bit / 8 + 1] |= (unsigned char)(v >> 8);
        }
    *packed = (bit / 32 + 1) * 4;
    return out;
}

EXPORT int EwBmpLoadFrame(const void *what, int frame, void *to) {
    const picture_resource *p = what;
    surface *s = to;
    const size_t n = (size_t)p->w * (size_t)p->h * 4;
    unsigned char *rgba = malloc(n);
    const unsigned char *from = (const unsigned char *)p->pixel1 + p->frame[frame].pixel1;
    int ok = rgba != NULL;
    if (ok && p->compressed) ok = unpack(from, rgba, n) == 0;
    else if (ok) memcpy(rgba, from, n);
    for (int y = 0; ok && y < p->h; y++)
        for (int x = 0; x < p->w; x++) {
            const unsigned char *c = rgba + ((size_t)y * (size_t)p->w + (size_t)x) * 4;
            unsigned char *o = (unsigned char *)s->px + (size_t)y * (size_t)s->pitch_y + (size_t)x * 4;
            for (int k = 0; k < 3; k++) o[k] = (unsigned char)(c[2 - k] * c[3] / 255);
            o[3] = c[3];
        }
    free(rgba);
    return ok;
}
EXPORT int EwBmpLoadClut(const void *what, void *to) {
    (void)what;
    (void)to;
    return 1;
}

static struct cached {
    const void *block;
    raw_bitmap *raw;
} cache[64];
static int ncache;
EXPORT void *EwLoadResource(const void *what, const void *is) {
    if (!what || is != &__vmt_ResourcesBitmap) return (void *)what;
    const picture_resource *p = ((const resource *)what)->entry->block;
    bitmap *b = EwNewObjectIndirect(is, 0);
    raw_bitmap *raw = EwCreateBitmap(0, (XPoint){ p->w, p->h }, (XPoint){ 0, 0 }, p->frames);
    surface s = { .px = raw->px, .pitch_x = 4, .pitch_y = p->w * 4 };
    for (int f = 0; f < p->frames; f++, s.px = (char *)s.px + (size_t)p->w * (size_t)p->h * 4)
        if (!EwBmpLoadFrame(p, f, &s)) {
            free(raw);
            return NULL;
        }
    if (ncache < 64) cache[ncache++] = (struct cached){ p, raw };
    b->raw = raw, b->frames = p->frames, b->w = p->w, b->h = p->h, b->whole = 1;
    return b;
}
/* Themes: the pictures of the UI are decoded again. Ours has them in its bitmaps, so it does that here. */
EXPORT int EwCleanSurfaceCache(void) {
    int n = 0;
    for (int i = 0; i < nall; i++) {
        const bitmap *b = all[i];
        if (b->is != &__vmt_ResourcesBitmap) continue;
        for (int k = 0; k < ncache; k++) {
            if (cache[k].raw != b->raw) continue;
            const picture_resource *p = cache[k].block;
            surface s = { .px = b->raw->px, .pitch_x = 4, .pitch_y = p->w * 4 };
            for (int f = 0; f < p->frames; f++, s.px = (char *)s.px + (size_t)p->w * (size_t)p->h * 4) EwBmpLoadFrame(p, f, &s);
            n++;
        }
    }
    return n;
}
EXPORT int EwFlushTasks(void *none) {
    (void)none;
    return 0;
}

/* ---- fonts: a resource with its magic, and its name at 0x40 (OSD Fonts) ---- */
typedef struct {
    uint32_t code;
    uint16_t w, h;
    int16_t x, y;
    uint16_t advance, none;
    uint32_t at;
} glyph;
typedef struct {
    uint32_t magic;
    int ascent, line, count;
    const glyph *g;
    const unsigned char *cover;
    char pad[0x40 - 0x20];
    const char *name;
} font;
_Static_assert(offsetof(font, name) == 0x40, "OSD Fonts reads it");

void *font_file(const char *path, const char *name) {
    FILE *f = fopen(path, "rb");
    unsigned char *b = f ? malloc(1 << 18) : NULL;
    const size_t n = b ? fread(b, 1, 1 << 18, f) : 0;
    if (f) fclose(f);
    if (n < 16 || memcmp(b, "TGF1", 4)) {
        fprintf(stderr, "stand-in: no font %s\n", path);
        exit(1);
    }
    const uint16_t *head = (const uint16_t *)(b + 4);
    font *r = calloc(1, sizeof *r);
    r->magic = 0x666e7464, r->line = head[1], r->ascent = head[2], r->count = head[3], r->g = (const glyph *)(b + 16), r->name = name;
    r->cover = b + 16 + sizeof(glyph) * (size_t)r->count;
    return r;
}
static const glyph *glyph_of(const font *f, int code) {
    for (int i = 0; i < f->count; i++)
        if (f->g[i].code == (uint32_t)code) return &f->g[i];
    return NULL;
}
EXPORT unsigned long EwFntOpen(const void *what) { return ((const font *)what)->magic == 0x666e7464 ? (unsigned long)what : 0; }
EXPORT void EwFntClose(unsigned long f) { (void)f; }
EXPORT int EwFntIsGlyphAvailable(void *f, unsigned short code) { return glyph_of(f, code) != NULL; }
EXPORT int EwFntGetGlyphMetrics(void *f, unsigned short code, int *x, int *y, int *w, int *h, int *advance) {
    const glyph *g = glyph_of(f, code);
    if (!g) return 0;
    *x = g->x, *y = g->y - ((const font *)f)->ascent, *w = g->w, *h = g->h, *advance = g->advance;
    return 1;
}
EXPORT int EwFntLoadGlyph(void *f, unsigned short code, void *to) {
    const glyph *g = glyph_of(f, code);
    surface *s = to;
    if (!g || !s->px) return 0;
    for (int y = 0; y < g->h; y++)
        for (int x = 0; x < g->w; x++)
            ((unsigned char *)s->px)[y * s->pitch_y + x * s->pitch_x] = ((const font *)f)->cover[g->at + (uint32_t)(y * g->w + x)];
    return 1;
}

/* ---- drawing. Colours are packed with red lowest, pixels are premultiplied BGRA ---- */
EXPORT uint32_t EwPackColor(int r, int g, int b, int a) { return (uint32_t)a << 24 | (uint32_t)b << 16 | (uint32_t)g << 8 | (uint32_t)r; }

static uint32_t mul(uint32_t c, uint32_t a) {
    const uint32_t rb = (c & 0xff00ff) * a + 0x800080, ag = (c >> 8 & 0xff00ff) * a + 0x800080;
    return ((rb + (rb >> 8 & 0xff00ff)) >> 8 & 0xff00ff) | ((ag + (ag >> 8 & 0xff00ff)) & 0xff00ff00);
}
static uint32_t pixel(uint32_t packed) {
    const uint32_t a = packed >> 24, bgr = (packed & 0xff) << 16 | (packed & 0xff00) | (packed >> 16 & 0xff);
    return (mul(bgr | 0xff000000, a) & 0xffffff) | a << 24;
}
static inline uint32_t over(uint32_t c, uint32_t under) { return c + mul(under, 255 - (c >> 24)); }

EXPORT void EwFillRectangle(void *to, int frame, XRect clip, XRect area, uint32_t tl, uint32_t tr, uint32_t br, uint32_t bl, int blend) {
    (void)frame;
    (void)tr;
    (void)br;
    (void)bl;
    canvas *c = to;
    const XRect r = cut(cut(area, clip), (XRect){ 0, 0, W, H });
    const uint32_t p = pixel(tl);
    for (int y = r.y1; y < r.y2; y++) {
        uint32_t *line = c->px + (size_t)y * (size_t)c->stride;
        if (!blend || p >> 24 == 255)
            for (int x = r.x1; x < r.x2; x++) line[x] = p;
        else
            for (int x = r.x1; x < r.x2; x++) line[x] = over(p, line[x]);
    }
}

EXPORT void ViewsImage_Draw(void *self, void *to, XRect clip, XPoint at, int opacity, int blend) {
    const view *v = self;
    const raw_bitmap *b = v->image ? v->image->raw : NULL;
    if (!b) return;
    opacity = opacity * v->image_opacity / 255;
    const int x0 = v->at.x1 + at.x, y0 = v->at.y1 + at.y;
    const XRect r = cut(cut((XRect){ x0, y0, x0 + b->w, y0 + b->h }, clip), (XRect){ 0, 0, W, H });
    const size_t many = (size_t)(v->frame < b->frames ? v->frame : 0) * (size_t)b->w * (size_t)b->h;
    if (opacity <= 0 || empty(r)) return;
    for (int y = r.y1; y < r.y2; y++) {
        const uint32_t *from = b->px + many + (size_t)(y - y0) * (size_t)b->w - x0;
        uint32_t *line = ((canvas *)to)->px + (size_t)y * (size_t)((canvas *)to)->stride;
        if (!blend && opacity >= 255) memcpy(line + r.x1, from + r.x1, (size_t)(r.x2 - r.x1) * 4);
        else if (opacity >= 255)
            for (int x = r.x1; x < r.x2; x++) line[x] = over(from[x], line[x]);
        else
            for (int x = r.x1; x < r.x2; x++) line[x] = over(mul(from[x], (uint32_t)opacity), line[x]);
    }
}
EXPORT void ViewsFrame_Draw(void *self, void *to, XRect clip, XPoint at, int opacity, int blend) {
    const view *v = self;
    const uint32_t c = EwPackColor(v->rgba[0], v->rgba[1], v->rgba[2], v->rgba[3] * opacity / 255);
    EwFillRectangle(to, 0, clip, (XRect){ v->at.x1 + at.x, v->at.y1 + at.y, v->at.x2 + at.x, v->at.y2 + at.y }, c, c, c, c, blend);
}
EXPORT void ViewsText_Draw(void *self, void *to, XRect clip, XPoint at, int opacity, int blend) {
    (void)blend;
    const view *v = self;
    void *f = v->font ? (void *)EwFntOpen(v->font) : NULL;
    if (!f || !v->text) return;
    int x, y, w, h, advance, wide = 0;
    for (const uint16_t *s = v->text; *s; s++)
        if (EwFntGetGlyphMetrics(f, *s, &x, &y, &w, &h, &advance)) wide += advance;
    const int free_x = v->at.x2 - v->at.x1 - wide;
    int pen = v->at.x1 + at.x + (v->align < 0 ? 0 : v->align ? free_x : free_x / 2);
    const int base = v->at.y1 + at.y + ((v->at.y2 - v->at.y1) - ((font *)f)->line) / 2 + ((font *)f)->ascent;
    const uint32_t colour = pixel(EwPackColor(v->rgba[0], v->rgba[1], v->rgba[2], v->rgba[3] * opacity / 255));
    static unsigned char cover[256 * 256];
    for (const uint16_t *s = v->text; *s; s++, pen += advance) {
        if (!EwFntGetGlyphMetrics(f, *s, &x, &y, &w, &h, &advance)) {
            advance = 0;
            continue;
        }
        surface g = { .px = cover, .pitch_x = 1, .pitch_y = w };
        if (w > 256 || h > 256 || !w || !h || !EwFntLoadGlyph(f, *s, &g)) continue;
        const XRect r = cut(cut((XRect){ pen + x, base + y, pen + x + w, base + y + h }, clip), (XRect){ 0, 0, W, H });
        for (int py = r.y1; py < r.y2; py++) {
            uint32_t *line = ((canvas *)to)->px + (size_t)py * (size_t)((canvas *)to)->stride;
            for (int px = r.x1; px < r.x2; px++) line[px] = over(mul(colour, cover[(py - base - y) * w + px - pen - x]), line[px]);
        }
    }
}
EXPORT void CoreGroup_Draw(void *self, void *to, XRect clip, XPoint at, int opacity, int blend) {
    const view *g = self;
    const XPoint inside = { at.x + g->at.x1, at.y + g->at.y1 };
    for (int i = 0; i < g->kids; i++) {
        view *v = g->kid[i];
        const XRect r = cut((XRect){ v->at.x1 + inside.x, v->at.y1 + inside.y, v->at.x2 + inside.x, v->at.y2 + inside.y }, clip);
        if (v->visible && v->opacity > 0 && !empty(r)) v->is->draw(v, to, r, inside, opacity * v->opacity / 255, blend);
    }
}

CLASS(CoreGroup, NULL, CoreGroup_Draw, view);
CLASS(ViewsImage, NULL, ViewsImage_Draw, view);
CLASS(ViewsText, NULL, ViewsText_Draw, view);
CLASS(ViewsFrame, NULL, ViewsFrame_Draw, view);
CLASS(ResourcesBitmap, NULL, NULL, bitmap);

/* ---- the loop ---- */
int duss_hal_initialize(void *table);
int duss_hal_device_open(const char *name, void *cfg, void **h);
int duss_hal_mem_alloc(void *ion, void **mem, uint32_t size, uint32_t align, uint32_t a, uint32_t b);
int duss_hal_mem_map(void *mem, void **va);
int duss_hal_display_open(void *dev, void **disp, uint8_t vop);
int duss_hal_display_aquire_plane(void *disp, uint8_t mode, int8_t *plane);
int duss_hal_display_register_frame_cycle_callback(void *disp, int8_t i, int (*cb)(void *, int8_t, void *, void *), void *user);
int duss_hal_display_plane_blending_set(void *disp, int8_t i, void *cfg);
int duss_hal_display_push_frame(void *disp, int plane, void *descriptor);

static struct {
    uint32_t descriptor[0x330 / 4] __attribute__((aligned(8)));
    uint32_t *px;
    int busy;
} buffer[BUFFERS];
static void *display;

static int came_back(void *none, int8_t plane, void *descriptor, void *user) {
    (void)none;
    (void)plane;
    (void)user;
    for (int i = 0; i < BUFFERS; i++)
        if (buffer[i].descriptor == descriptor) __atomic_store_n(&buffer[i].busy, 0, __ATOMIC_RELEASE);
    return 0;
}
static int free_buffer(void) {
    for (int i = 0; i < BUFFERS; i++)
        if (!__atomic_load_n(&buffer[i].busy, __ATOMIC_ACQUIRE)) return i;
    return -1;
}
EXPORT int EwBspHasAvailableBufferForRender(void) { return free_buffer() >= 0; }

static void display_open(void) {
    void *device = NULL;
    int8_t plane = 5;
    if (duss_hal_initialize(NULL) || duss_hal_device_open("/dev/dji_display", NULL, &device) || duss_hal_display_open(device, &display, 0))
        exit(3);
    for (int tries = 0; duss_hal_display_aquire_plane(display, 0, &plane); tries++) { /* the UI before this one still has it */
        if (tries > 50) {
            fprintf(stderr, "stand-in: no plane\n");
            exit(3);
        }
        usleep(100000);
    }
    for (int i = 0; i < BUFFERS; i++) {
        uint32_t *d = buffer[i].descriptor;
        if (duss_hal_mem_alloc(NULL, (void **)((char *)d + 0x20), W * H * 4, 128, 0, 0)) exit(3);
        void *va;
        duss_hal_mem_map(*(void **)((char *)d + 0x20), &va);
        buffer[i].px = va;
        d[0x38 / 4] = W, d[0x3c / 4] = H, d[0x40 / 4] = W * 4;
    }
    duss_hal_display_register_frame_cycle_callback(display, plane, came_back, NULL);
}

static void plane_on(int on) {
    struct __attribute__((packed)) {
        uint8_t enable, global, pre, pad;
        uint32_t alpha;
        uint8_t alg, order, pad1[2];
        uint32_t pos;
        int32_t x, y;
    } b = { .enable = (uint8_t)on, .alpha = 255, .order = 2 };
    duss_hal_display_plane_blending_set(display, 5, &b);
}

EXPORT int EwProcessSignals(void) { return 0; }
EXPORT int CoreRoot__DoesNeedUpdate(void *r) {
    (void)r;
    return changed;
}

static int paint(void) {
    const int i = free_buffer();
    if (i < 0) return 0;
    canvas c = { buffer[i].px, W };
    changed = 0;
    for (int k = 0; k < stale[i].n; k++) {
        const XRect r = stale[i].area[k];
        for (int y = r.y1; y < r.y2; y++) memset(c.px + (size_t)y * W + r.x1, 0, (size_t)(r.x2 - r.x1) * 4);
        root->is->draw(root, &c, r, (XPoint){ 0, 0 }, 255, 1);
    }
    stale[i].n = 0;
    __atomic_store_n(&buffer[i].busy, 1, __ATOMIC_RELEASE);
    duss_hal_display_push_frame(display, 5, buffer[i].descriptor);
    return 1;
}

/* DJI's UI takes its time until there is a picture, measured on the goggles: with the mods 5.1 to 6.8 s. DJI's
 * alone has one after 2.4 s, for a moment, and the one that stays 2.4 s later. The display's file "settings" can have another "start=5700,2400"
 * (ms). TinkerGlass tells its loader in TG_EXPECT how many modules there are. */
#define SPLASH_MS 300
static void starts(void) {
    int ms[2] = { 5700, 2400 };
    char path[200], line[200] = "";
    const char *folder = getenv("TGEMU_DISPLAY"), *at;
    snprintf(path, sizeof path, "%s/settings", folder && *folder ? folder : RIG_DISPLAY);
    FILE *f = fopen(path, "re");
    if (f && fgets(line, sizeof line, f) && (at = strstr(line, "start="))) sscanf(at + 6, "%d,%d", &ms[0], &ms[1]);
    if (f) fclose(f);
    const int mods = getenv("TG_EXPECT") != NULL;
    usleep((useconds_t)ms[!mods] * 1000);
    display_open();
    plane_on(1);
    invalid((XRect){ 0, 0, W, H });
    if (mods || !ms[1]) return;
    paint();
    usleep(SPLASH_MS * 1000);
    plane_on(0);
    usleep((useconds_t)ms[1] * 1000);
    plane_on(1);
    invalid((XRect){ 0, 0, W, H });
}

EXPORT void EwGuiRun(void (*turn)(void)) {
    starts();
    for (;;) {
        turn();
        EwProcessSignals();
        if (!CoreRoot__DoesNeedUpdate(root) || !paint()) usleep(2000);
        collect();
    }
}
