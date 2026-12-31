/* SPDX-License-Identifier: AGPL-3.0-or-later */
/* What the stand-in UI shows: a home screen, a menu with More in it, an aircraft list, a sample of the flight controller's overlay and notices.
 *
 * Classes and functions have the names that the platform and the mods look for. Their looks and words are ours, and no reading is made up: where
 * DJI's OSD has a value there is only the word for it.
 */
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <linux/input.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

#define STB_IMAGE_IMPLEMENTATION
#define STBI_ONLY_JPEG
#define STBI_NO_STDIO
#pragma GCC diagnostic push
#pragma GCC diagnostic ignored "-Wunused-function"
#include <stb_image.h>
#pragma GCC diagnostic pop

#include "standin.h"

/* the colours of DJI's menus that Themes looks for (its contract.json) */
enum { ACCENT = 0xffcc00, GROUND = 0x171717, SURFACE = 0x323232, MUTED = 0x737373, WHITE = 0xffffff };
#define BACKGROUND "/system/etc/extern_bitmap/background_disconnect.jpg"

#define GROUP(name) CLASS(name, &__vmt_CoreGroup, CoreGroup_Draw, view)
void CoreGroup_Draw(void *, void *, XRect, XPoint, int, int);
GROUP(CoreRoot);
GROUP(DuBackgroundBackgroundLayer);
GROUP(DuOSDView);
GROUP(DuOSDOALayer);
GROUP(DuDrawerContainer);
GROUP(DuThemedControlsDrawerGripper);
GROUP(DuGlobalDialogsGlobalDialogLayer);
GROUP(DuNotificationViewView);
GROUP(DuNotificationViewCapsule);
GROUP(DuNotificationViewToast);
GROUP(DuOSDRecordAndCapture);
GROUP(DuOSDRecordIndicators);
GROUP(DuOSDGlassBatteryIndicator);
GROUP(DuOSDSDStateGroup);
GROUP(DuOSDRecStateGroupWithTime);
GROUP(DuOSDUavBatteryIndicator);
GROUP(DuOSDAuxiliaryLineView);
GROUP(DuQuickBar);
GROUP(DuStatusMenu);
GROUP(DuThemedControlsMoreMenu);
GROUP(DuThemedControlsMainMenu);
GROUP(DuBitmapExternBitmap);
CLASS(DuPowerManagementIdleManager, NULL, NULL, view);
CLASS(DuOSDCommonStatus, NULL, NULL, view);
CLASS(MxBindableMenuItemIndexedImageValue, NULL, NULL, view);

static view *home, *aids, *drawer, *notes, *capsule, *toast, *dialogs, *menu, *canvas_view, *mode;
static int64_t now;

static int64_t clock_ms(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (int64_t)t.tv_sec * 1000 + t.tv_nsec / 1000000;
}

/* ---- the picture behind the home screen, loaded by a thread as DJI's image loader does ---- */
static view *layer, *extern_bitmap;
static raw_bitmap *loaded;
static int wanted_loads;

static void *loader(void *none) {
    (void)none;
    for (int done = 0;; usleep(10000)) {
        const int want = __atomic_load_n(&wanted_loads, __ATOMIC_ACQUIRE);
        if (want == done || __atomic_load_n(&loaded, __ATOMIC_ACQUIRE)) continue;
        done = want;
        struct stat st;
        const int fd = openat(AT_FDCWD, BACKGROUND, O_RDONLY | O_CLOEXEC);
        if (fd < 0 || fstat(fd, &st)) continue;
        stbi_uc *file = malloc((size_t)st.st_size), *px = NULL;
        int w, h, n;
        if (file && read(fd, file, (size_t)st.st_size) == st.st_size) px = stbi_load_from_memory(file, (int)st.st_size, &w, &h, &n, 4);
        close(fd);
        free(file);
        if (!px) continue;
        raw_bitmap *b = EwCreateBitmap(0, (XPoint){ w, h }, (XPoint){ 0, 0 }, 1);
        for (int i = 0; b && i < w * h; i++)
            b->px[i] = 0xff000000u | (uint32_t)px[i * 4] << 16 | (uint32_t)px[i * 4 + 1] << 8 | px[i * 4 + 2];
        stbi_image_free(px);
        __atomic_store_n(&loaded, b, __ATOMIC_RELEASE);
    }
    return NULL;
}
EXPORT void *ZV902Resources_GetBackgroundExternalBitmap(void *self) {
    (void)self;
    return extern_bitmap;
}
EXPORT void DuBitmapExternBitmap_Reload(void *b) {
    (void)b;
    __atomic_fetch_add(&wanted_loads, 1, __ATOMIC_ACQ_REL);
}
static void background_turn(void) {
    raw_bitmap *raw = __atomic_exchange_n(&loaded, NULL, __ATOMIC_ACQ_REL);
    if (!raw) return;
    bitmap *b = EwNewObjectIndirect(&__vmt_ResourcesBitmap, 0);
    b->raw = raw, b->frames = 1, b->w = raw->w, b->h = raw->h, b->whole = 1;
    if (!layer->kids) image_in(layer, (XRect){ 0, 0, W, H }, b);
    else ViewsImage_OnSetBitmap(layer->kid[0], b);
}

/* ---- the flight controller's overlay: four sheets of characters, one of them drawn cell by cell ---- */
enum { SHEETS = 4 };
static picture_resource sheet[SHEETS];
static frame_resource sheet_frame;
static resource_entry sheet_entry[SHEETS];
#define SHEET(i, name) EXPORT resource name = { &sheet_entry[i], 1, 0 }
SHEET(0, MxDisplayPortBFHDFont);
SHEET(1, MxDisplayPortBFAutoFont);
SHEET(2, MxDisplayPortINAVHDFont);
SHEET(3, MxDisplayPortINAVAutoFont);
static const resource *const SHEET_OF[SHEETS] = { &MxDisplayPortBFHDFont, &MxDisplayPortBFAutoFont, &MxDisplayPortINAVHDFont,
                                                  &MxDisplayPortINAVAutoFont };
static int sheet_now;

int EwFntGetGlyphMetrics(void *, unsigned short, int *, int *, int *, int *, int *);
int EwFntLoadGlyph(void *, unsigned short, void *);
static void sheets_make(void) {
    static const struct {
        int w, h, rows;
    } CELL[SHEETS] = { { 24, 36, 10 }, { 36, 54, 10 }, { 24, 36, 32 }, { 36, 54, 32 } };
    for (int i = 0; i < SHEETS; i++) {
        const int cw = CELL[i].w, ch = CELL[i].h, w = cw * 16, h = ch * CELL[i].rows;
        unsigned char *px = calloc((size_t)w * (size_t)h, 4), cover[64 * 64];
        for (int c = 33; c < 127; c++) {
            int x, y, gw, gh, advance;
            if (!EwFntGetGlyphMetrics((void *)font_small, (unsigned short)c, &x, &y, &gw, &gh, &advance) || gw > cw) continue;
            surface s = { .px = cover, .pitch_x = 1, .pitch_y = gw };
            EwFntLoadGlyph((void *)font_small, (unsigned short)c, &s);
            for (int gy = 0; gy < gh; gy++)
                for (int gx = 0; gx < gw; gx++) {
                    const int at = ((c / 16 * ch + ch * 3 / 4 + y + gy) * w + c % 16 * cw + (cw - gw) / 2 + gx) * 4;
                    px[at] = px[at + 1] = px[at + 2] = 255, px[at + 3] = cover[gy * gw + gx];
                }
        }
        size_t n;
        sheet[i] = (picture_resource){ .magic = 0x626d7064,
                                       .format = 1,
                                       .w = w,
                                       .h = h,
                                       .frames = 1,
                                       .frame = &sheet_frame,
                                       .pixel1 = ew_pack(px, (size_t)w * (size_t)h * 4, &n),
                                       .compressed = 1 };
        sheet_entry[i].block = &sheet[i];
        free(px);
    }
}
static void canvas_draw(void *self, void *to, XRect clip, XPoint at, int opacity, int blend) {
    static const char *const LINE[] = { "FLIGHT CONTROLLER'S CANVAS", "ABCDEFGHIJKLMNOPQRSTUVWXYZ", "0123456789 .:-/%", "" };
    const view *v = self;
    const raw_bitmap *b = v->image ? v->image->raw : NULL;
    if (!b) return;
    const int cw = b->w / 16, rows = sheet_now < 2 ? 10 : 32, ch = b->h / rows;
    view cell = { .is = &__vmt_ViewsImage, .image_opacity = 255, .image = v->image };
    void ViewsImage_Draw(void *, void *, XRect, XPoint, int, int);
    for (int y = 0; y < 6; y++)
        for (int x = 0; x < 32; x++) {
            const int code = y < 3 ? (x < (int)strlen(LINE[y]) ? LINE[y][x] : 0) : x < 16 ? 0x60 + (y - 3) * 16 + x : 0; /* then symbols */
            if (code <= 32) continue;
            const int px = v->at.x1 + at.x + x * cw, py = v->at.y1 + at.y + y * ch;
            const XRect one = { px > clip.x1 ? px : clip.x1, py > clip.y1 ? py : clip.y1, px + cw < clip.x2 ? px + cw : clip.x2,
                                py + ch < clip.y2 ? py + ch : clip.y2 };
            if (one.x1 < one.x2 && one.y1 < one.y2)
                ViewsImage_Draw(&cell, to, one, (XPoint){ px - code % 16 * cw, py - code / 16 * ch }, opacity, blend);
        }
}
CLASS(DuDisplayPortView, &__vmt_CoreGroup, canvas_draw, view);
EXPORT void DuDisplayPortView_onConfigChanged(void *self) {
    ViewsImage_OnSetBitmap(self, EwLoadResource(SHEET_OF[sheet_now], &__vmt_ResourcesBitmap));
}
EXPORT void DuDisplayPortView__Done(void *self) { (void)self; }
static void canvas_next(void *none) { /* off, then each of the four */
    (void)none;
    if (canvas_view && ++sheet_now == SHEETS) {
        DuDisplayPortView__Done(canvas_view);
        CoreGroup__Remove(root, canvas_view);
        canvas_view = NULL, sheet_now = 0;
        return;
    }
    if (!canvas_view) {
        canvas_view = group_of(&__vmt_DuDisplayPortView, NULL, (XRect){ 380, 130, 1540, 460 });
        canvas_view->enabled = 0;
        CoreGroup__Add(root, canvas_view, 0);
        CoreGroup__RestackTop(root, menu);
    }
    DuDisplayPortView_onConfigChanged(canvas_view);
}

/* ---- notices (Quality of Life) ---- */
typedef struct {
    char pad[0x48];
    const void *line;
    char pad2[8];
    const void *caption;
    char pad3[0x18];
    int level, source, kind, code;
    char pad4[64];
} note;
_Static_assert(offsetof(note, line) == 0x48 && offsetof(note, caption) == 0x58 && offsetof(note, level) == 0x78 &&
                   offsetof(note, code) == 0x84,
               "rules.h");
static note *shown_note;
static int64_t note_until;
EXPORT void DuNotificationViewCapsule_UpdateCaption(void *self, void *what) {
    ((view *)((view *)self)->kid[1])->text = ((note *)what)->line;
    CoreGroup_OnSetVisible(self, 1);
    CoreGroup__InvalidateArea(self, (XRect){ 0, 0, W, H });
}
EXPORT void DuNotificationViewToast_PopUpWithNotification(void *self, void *what) {
    if (what) ((view *)((view *)self)->kid[1])->text = ((note *)what)->caption;
    CoreGroup_OnSetVisible(self, what != NULL);
    CoreGroup__InvalidateArea(self, (XRect){ 0, 0, W, H });
}
EXPORT void DuNotificationViewCapsule_onEvent(void *self, void *from) {
    (void)from;
    if (shown_note) DuNotificationViewCapsule_UpdateCaption(self, shown_note);
}
EXPORT void DuNotificationViewToast_onEvent(void *self, void *from) {
    (void)from;
    if (shown_note) DuNotificationViewToast_PopUpWithNotification(self, shown_note);
}
static void note_next(void *none) {
    (void)none;
    static const struct {
        const char *text;
        int level;
    } SAY[] = {
        { "SD card not inserted", 1 }, { "Camera calibration error", 1 }, { "Entering a warning zone", 2 }, { "Goggles battery low", 3 }
    };
    static note n[4];
    static int next;
    const int i = next++ % 4;
    n[i].line = n[i].caption = EwNewStringAnsi(SAY[i].text), n[i].level = SAY[i].level;
    shown_note = &n[i];
    note_until = now + 6000;
    DuNotificationViewCapsule_onEvent(capsule, capsule);
    DuNotificationViewToast_onEvent(toast, toast);
}

/* ---- menus: rows of a source, each with a name, a line under it, a picture and what it does ---- */
typedef struct {
    unsigned long slot[8];
} action; /* 4: object, 5: function, 6: the line under it */
typedef struct {
    unsigned long slot[32];
} item; /* 0: action, 5: picture, 16: name, 17: the line under it, 18: type (0x17 aircraft), 20: selected */
typedef struct {
    void **is;
    const item *items;
    int n;
} source;
enum { ROWS = 40, ROW_H = 116, SHOWN = 7 };

/* The Analog mod's stock menu hook (aircraft_switch.c) expects the class vtable and its GOT slots at fixed offsets from the
 * vtable: set_got 179072, commit_got 179112, box_got 108008 (contract.json "stock_menu"). A page-aligned object holds them so
 * that the mprotect it does on the slots does not touch anything else. */
#define STOCK_SET_GOT    179072u
#define STOCK_COMMIT_GOT 179112u
#define STOCK_BOX_GOT    108008u
typedef struct {
    vmt v;
    unsigned char rest[0x2C000 - sizeof(vmt)];
} aircraft_source_vmt;
EXPORT aircraft_source_vmt __vmt_DuStatusMenuUavSwitchItemMenuDataSource __attribute__((aligned(4096)));
typedef struct {
    void *obj, *fn;
} ew_slot;
EXPORT void EwPostSignal(ew_slot slot, void *sender) {
    if (slot.fn) ((void (*)(void *, void *))slot.fn)(slot.obj, sender);
}
EXPORT void *MxBindableMenuItemData_CreateCopy(const void *tile) {
    item *copy = calloc(1, sizeof *copy);
    if (copy) memcpy(copy, tile, sizeof *copy);
    return copy;
}
EXPORT void MxBindableMenuItemIndexedImageValue_OnSetValueRef(void *value, void *ref) {
    (void)value;
    (void)ref;
}
EXPORT void DuStatusMenuUavSwitchDataSource_DismissCurrentMenu(void *self, void *sender);
EXPORT int DuStatusMenuUavSwitchItemMenuDataSource_Size(void *self);
EXPORT void *DuStatusMenuUavSwitchItemMenuDataSource_At(void *self, int i);
EXPORT void DuStatusMenuUavSwitchDataSource_OnSetToSetUavType(void *self, int i);
static source craft_source;
static void menu_back(void);
static void craft_list(void);
static void craft_pick(void *which);
static struct {
    const void *name, *sub;
    bitmap *icon;
    const action *does;
    int marked;
} row[ROWS];
static item craft_item[13];
static action craft_does[13];
static action craft_extra;
static int loading_index;
static const void *loading_source;
static void aircraft_source_setup(void) {
    vmt *v = &__vmt_DuStatusMenuUavSwitchItemMenuDataSource.v;
    v->name = "DuStatusMenuUavSwitchItemMenuDataSource";
    void *size_fn = dlsym(RTLD_DEFAULT, "DuStatusMenuUavSwitchItemMenuDataSource_Size");
    void *at_fn = dlsym(RTLD_DEFAULT, "DuStatusMenuUavSwitchItemMenuDataSource_At");
    void *set_fn = dlsym(RTLD_DEFAULT, "DuStatusMenuUavSwitchDataSource_OnSetToSetUavType");
    v->more[7] = size_fn ? size_fn : (void *)DuStatusMenuUavSwitchItemMenuDataSource_Size;
    v->more[8] = at_fn ? at_fn : (void *)DuStatusMenuUavSwitchItemMenuDataSource_At;
    *(void **)((char *)v + STOCK_SET_GOT) = set_fn ? set_fn : (void *)DuStatusMenuUavSwitchDataSource_OnSetToSetUavType;
    craft_source.is = (void **)v;
    craft_source.items = NULL;
    craft_source.n = 0;
}
__attribute__((constructor)) static void aircraft_source_ctor(void) { aircraft_source_setup(); }
static int rows, chosen, first;
static const char *title;
static bitmap *plain_icon;
static struct {
    source *from;
    const vmt *is;
    const char *title;
    int chosen;
} below[8]; /* the menus opened before this one */
static int depth;

static int source_count(void *s) { return ((source *)s)->n; }
static void *source_item(void *s, int i) { return (void *)&((source *)s)->items[i]; }
static void *source_class[64] = { [11] = (void *)source_count, [12] = (void *)source_item };

static void menu_draw(void) {
    clear(menu);
    box_in(menu, (XRect){ 0, 0, 900, 960 }, GROUND, 242);
    text_in(menu, (XRect){ 40, 24, 860, 96 }, font_title, WHITE, -1, title);
    for (int i = first; i < rows && i < first + SHOWN; i++) {
        const int y = 120 + (i - first) * ROW_H, on = i == chosen;
        box_in(menu, (XRect){ 24, y, 876, y + ROW_H - 8 }, on ? ACCENT : SURFACE, 255);
        if (row[i].icon)
            image_in(menu, (XRect){ 40, y + (ROW_H - 8 - row[i].icon->h) / 2, 40 + row[i].icon->w, y + (ROW_H - 8 + row[i].icon->h) / 2 },
                     row[i].icon);
        const int x = row[i].icon ? 170 : 48;
        view *t = text_in(menu, (XRect){ x, y + (row[i].sub ? 14 : 0), 860, y + (row[i].sub ? 58 : ROW_H - 8) }, font_body, on ? 0 : WHITE,
                          -1, "");
        t->text = row[i].name;
        if (row[i].sub) text_in(menu, (XRect){ x, y + 58, 860, y + 94 }, font_small, on ? 0x202020 : MUTED, -1, "")->text = row[i].sub;
        if (row[i].marked) text_in(menu, (XRect){ x, y, 856, y + ROW_H - 8 }, font_body, on ? 0 : ACCENT, 1, "on");
    }
}
EXPORT void MxBindableAbstractMenu_AddItemFromData(void *self, void *data) {
    (void)self;
    if (rows == ROWS) return;
    const item *d = data;
    const action *does = (const action *)d->slot[0];
    if (loading_source == &craft_source && !(d >= craft_item && d < craft_item + 13)) {
        /* A row another mod added from a copy of a stock tile (Analog's ANALOG): the row's index is its own. */
        craft_extra.slot[4] = (unsigned long)loading_index;
        craft_extra.slot[5] = (unsigned long)craft_pick;
        does = &craft_extra;
    }
    row[rows].name = (void *)d->slot[16], row[rows].sub = (void *)d->slot[17], row[rows].icon = (void *)d->slot[5];
    row[rows].does = does, row[rows++].marked = d->slot[20] == 1;
}
EXPORT void CoreVerticalList_OnSetNoOfItems(void *self, int n) {
    (void)self;
    (void)n;
}
EXPORT void MxBindableAbstractMenu_Postreload(void *self) {
    (void)self;
    if (chosen >= rows) chosen = rows ? rows - 1 : 0;
    menu_draw();
}
EXPORT void MxBindableAbstractMenu_Reload(void *self) {
    void *data = ((view *)self)->data;
    void **is = *(void ***)data;
    int (*count)(void *) = (int (*)(void *))is[11];
    void *(*get)(void *, int) = (void *(*)(void *, int))is[12];
    rows = 0;
    loading_source = data;
    for (int i = 0, n = count(data); i < n; i++) {
        void *item = get(data, i);
        if (!item) continue;
        loading_index = i;
        MxBindableAbstractMenu_AddItemFromData(self, item);
    }
    loading_source = NULL;
    CoreVerticalList_OnSetNoOfItems(self, 0);
    MxBindableAbstractMenu_Postreload(self);
}

static void menu_show(source *s, const vmt *is, const char *name, int at) {
    menu->is = is; /* core.menu knows More by its class */
    menu->data = s;
    title = name, chosen = at, first = 0;
    for (; chosen - first >= SHOWN; first++) {}
    CoreGroup_OnSetVisible(menu, 1);
    CoreGroup_OnSetVisible(aids, 0); /* DJI's is hidden while its menu shows: core.display's "busy" */
    root->focus = menu;
    MxBindableAbstractMenu_Reload(menu);
}
static void menu_open(source *s, const vmt *is, const char *name) {
    if (depth && depth < 8) below[depth - 1].chosen = chosen;
    if (depth == 8) return;
    below[depth].from = s, below[depth].is = is, below[depth++].title = name;
    menu_show(s, is, name, 0);
}
static void menu_close_all(void) {
    if (!depth) return;
    depth = 0;
    CoreGroup_OnSetVisible(menu, 0);
    CoreGroup_OnSetVisible(aids, 1);
    root->focus = home;
}
static void menu_back(void) {
    if (--depth > 0) {
        menu_show(below[depth - 1].from, below[depth - 1].is, below[depth - 1].title, below[depth - 1].chosen);
        return;
    }
    depth = 0;
    CoreGroup_OnSetVisible(menu, 0);
    CoreGroup_OnSetVisible(aids, 1);
    root->focus = home;
}

/* ---- the aircraft list: a table of types behind two data sources (Aircraft List, Analog) ---- */
typedef struct {
    const vmt *is;
    char pad[0x228];
    int chosen, none, table[13], length;
} aircraft;
_Static_assert(offsetof(aircraft, chosen) == 0x230 && offsetof(aircraft, table) == 0x238 && offsetof(aircraft, length) == 0x26c,
               "aircraft_list.c");
CLASS(DuStatusMenuUavSwitchDataSource, NULL, NULL, aircraft);
EXPORT void *DuStatusMenugUavSwitchDataSource;
static aircraft *fleet(void) { return EwGetAutoObject(&DuStatusMenugUavSwitchDataSource, &__vmt_DuStatusMenuUavSwitchDataSource); }
EXPORT int DuStatusMenuUavSwitchDataSource_OnGetToSetUavType(void *self) { return ((aircraft *)self)->chosen; }
EXPORT void DuStatusMenuUavSwitchDataSource_OnSetToSetUavType(void *self, int i) { ((aircraft *)self)->chosen = i; }
EXPORT int DuStatusMenuUavSwitchItemMenuDataSource_Size(void *self) {
    (void)self;
    return fleet()->length;
}
EXPORT void *DuStatusMenuUavSwitchItemMenuDataSource_At(void *self, int i) {
    (void)self;
    return i >= 0 && i < fleet()->length ? &craft_item[i] : NULL;
}
EXPORT void DuStatusMenuUavSwitchDataSource_DismissCurrentMenu(void *self, void *sender) {
    (void)self;
    (void)sender;
    menu_close_all();
}
static void craft_set(int i) {
    void (*set)(void *, int) = *(void (**)(void *, int))((char *)&__vmt_DuStatusMenuUavSwitchItemMenuDataSource + STOCK_SET_GOT);
    if (set) set(fleet(), i);
}
static void craft_pick(void *which) {
    const int i = (int)(long)which;
    craft_set(i);
    if (DuStatusMenuUavSwitchDataSource_OnGetToSetUavType(fleet()) == i) {
        menu_back();
        craft_list();
    }
}
static void craft_list(void) { menu_open(&craft_source, &__vmt_DuStatusMenu, "Aircraft"); }
static void fleet_make(void) {
    static const int TYPE[] = { 152, 159, 182, 158, 289, 124, 140, 141, 120, 126 };
    aircraft *a = fleet();
    a->length = sizeof TYPE / sizeof *TYPE;
    for (int i = 0; i < a->length; i++) {
        char name[32];
        snprintf(name, sizeof name, "Aircraft type %d", TYPE[i]);
        a->table[i] = TYPE[i];
        craft_does[i].slot[4] = (unsigned long)i, craft_does[i].slot[5] = (unsigned long)craft_pick;
        craft_item[i].slot[0] = (unsigned long)&craft_does[i];
        craft_item[i].slot[16] = (unsigned long)EwNewStringAnsi(name);
        craft_item[i].slot[18] = 0x17; /* TILE_TYPE_UAV_SWITCH */
    }
}

/* ---- what the menus hold ---- */
static item main_item[6], more_item[2];
static action main_does[6], more_does[2];
static source main_source = { source_class, main_item, 0 }, more_source = { source_class, more_item, 0 };
static void open_craft(void *none) {
    (void)none;
    craft_list();
}
static void open_more(void *none) {
    (void)none;
    menu_open(&more_source, &__vmt_DuThemedControlsMoreMenu, "More");
}
static void nothing(void *none) { (void)none; }
static void add(source *s, item *items, action *acts, const char *name, const char *sub, void (*does)(void *), bitmap *icon) {
    const int i = s->n++;
    acts[i].slot[4] = (unsigned long)i, acts[i].slot[5] = (unsigned long)does;
    items[i].slot[0] = (unsigned long)&acts[i], items[i].slot[5] = (unsigned long)icon;
    items[i].slot[16] = (unsigned long)EwNewStringAnsi(name), items[i].slot[17] = sub ? (unsigned long)EwNewStringAnsi(sub) : 0;
}

/* ---- idle, armed ---- */
EXPORT void *DuPowerManagementgIdleManager, *DuOSDgCommonStatus;
enum { ACTIVE = 0, SCREENSAVER = 1, BUSY = 3 };
static int idle_state;
static int64_t used_at;
EXPORT int MxPowerManagementIdleManager_OnGetState(void *m) {
    (void)m;
    return idle_state;
}
EXPORT int MxPowerManagementIdleManager_Busy(void *m) {
    (void)m;
    return 0;
}
EXPORT void MxPowerManagementIdleManager_onBecomeBusy(void *m) {
    (void)m;
    idle_state = BUSY;
}
EXPORT void MxPowerManagementIdleManager_onLeaveBusy(void *m) {
    (void)m;
    idle_state = ACTIVE;
    used_at = now;
}
static int connected, motors; /* /dev/flight, from the page or a flight */
EXPORT int DuOSDCommonStatus_OnGetIsUavConnectedProp(void *s) {
    (void)s;
    return connected;
}
EXPORT int DuOSDCommonStatus_OnGetIsMotorUpProp(void *s) {
    (void)s;
    return motors;
}
EXPORT unsigned DuThemeTheme_GetColor(void) { return EwPackColor(255, 204, 0, 255); }

/* ---- buttons. The joystick's come from the MCU, and the UI itself passes them on as keys, through uinput: Quality of Life turns them there ---- */
static int keys[2], stick, uinput;
static unsigned char held[KEY_CNT / 8];
void _ZN16UserInputManager15handleUserInputEi(int);
void *_ZN10VstManager11getInstanceEv(void);
int _ZNK10VstManager11getVstStateEv(void *);
int buzzer_play(unsigned, const char *, _Bool, unsigned);
static void input_open(void) {
    keys[0] = open("/dev/input/event0", O_RDONLY | O_NONBLOCK | O_CLOEXEC);
    keys[1] = open("/dev/input/event3", O_RDONLY | O_NONBLOCK | O_CLOEXEC);
    stick = open("/dev/stick", O_RDONLY | O_NONBLOCK | O_CLOEXEC);
    uinput = open("/dev/uinput", O_WRONLY | O_CLOEXEC);
}
static void quick_bar(void) {
    if (drawer->kids > 1) {
        CoreGroup__Remove(drawer, drawer->kid[1]);
        root->focus = home;
        return;
    }
    view *q = group_of(&__vmt_DuQuickBar, drawer, (XRect){ 460, 900, 1460, 1040 });
    box_in(q, (XRect){ 0, 0, 1000, 140 }, GROUND, 242);
    text_in(q, (XRect){ 0, 0, 1000, 140 }, font_body, WHITE, 0, "Quick bar");
    root->focus = q;
}
static void pressed(int code) {
    enum { UP = 108, DOWN = 103, LEFT = 106, RIGHT = 105, OK = 28, BACK = 158 };
    used_at = now;
    if (idle_state == SCREENSAVER) idle_state = ACTIVE;
    if (depth) {
        if (code == UP && chosen > 0) chosen--;
        else if (code == DOWN && chosen < rows - 1) chosen++;
        else if (code == BACK || code == LEFT) {
            buzzer_play(0, "4-Back.wav", 0, 0);
            menu_back();
            return;
        } else if ((code == OK || code == RIGHT) && row[chosen].does) {
            buzzer_play(0, "2-ButtonAndSelectBox.wav", 0, 0);
            void (*does)(void *) = (void (*)(void *))row[chosen].does->slot[5];
            does((void *)row[chosen].does->slot[4]);
            return;
        } else return;
        buzzer_play(0, "15-MoveFocus.wav", 0, 0);
        if (chosen < first) first = chosen;
        if (chosen >= first + SHOWN) first = chosen - SHOWN + 1;
        menu_draw();
    } else if (drawer->kids > 1) {
        if (code == BACK || code == DOWN || code == UP) quick_bar();
    } else if (code == OK || code == RIGHT) menu_open(&main_source, &__vmt_DuThemedControlsMainMenu, "Menu");
    else if (code == DOWN) quick_bar();
}
/* As DJI's UI does: a key is down until its release is seen, and a second press of it is none. */
static int changes(int code, int value) {
    const unsigned char bit = (unsigned char)(1u << code % 8);
    const int was = (held[code / 8] & bit) != 0;
    held[code / 8] = (unsigned char)(value ? held[code / 8] | bit : held[code / 8] & ~bit);
    return was != (value != 0);
}
static void input_turn(void) {
    struct input_event e[16];
    ssize_t n;
    while ((n = read(stick, e, sizeof e)) > 0)
        for (size_t i = 0; i < (size_t)n / sizeof *e; i++) {
            if (e[i].type == EV_MSC) {
                _ZN16UserInputManager15handleUserInputEi(0);
                continue;
            }
            struct input_event out[2] = { e[i], { .type = EV_SYN } };
            if (write(uinput, out, sizeof out) < 0) perror("uinput");
        }
    for (int k = 0; k < 2; k++)
        while ((n = read(keys[k], e, sizeof e)) > 0)
            for (size_t i = 0; i < (size_t)n / sizeof *e; i++)
                if (e[i].type == EV_KEY && changes(e[i].code, e[i].value) && e[i].value == 1) pressed(e[i].code);
}

/* ---- all of it ---- */
static view *osd_word(view *in, const vmt *is, int x, int w, int face, const char *word) {
    view *g = group_of(is, in, (XRect){ x, 974, x + w, 1014 });
    text_in(g, (XRect){ 0, 0, w, 40 }, font_osd[face], WHITE, 0, word);
    return g;
}
void screens_make(void) {
    pthread_t t;
    const XRect screen = { 0, 0, W, H };
    root = EwNewObjectIndirect(&__vmt_CoreRoot, 0);
    root->at = screen;
    layer = group_of(&__vmt_DuBackgroundBackgroundLayer, root, screen);
    extern_bitmap = EwNewObjectIndirect(&__vmt_DuBitmapExternBitmap, 0);
    ew_keep(extern_bitmap);
    aids = group_of(&__vmt_DuOSDOALayer, root, screen);
    group_of(&__vmt_DuOSDAuxiliaryLineView, aids, (XRect){ 760, 740, 1160, 780 });
    text_in(aids->kid[0], (XRect){ 0, 0, 400, 40 }, font_small, MUTED, 0, "guide lines");
    home = group_of(&__vmt_DuOSDView, root, screen);
    text_in(home, (XRect){ 60, 40, 1000, 90 }, font_body, WHITE, -1, "Stand-in for DJI's screen");
    mode = text_in(home, (XRect){ 60, 92, 1000, 130 }, font_small, MUTED, -1, "");
    osd_word(home, &__vmt_DuOSDUavBatteryIndicator, 60, 260, 0, "drone 0123456789");
    osd_word(home, &__vmt_DuOSDGlassBatteryIndicator, 1290, 200, 1, "goggles 0123");
    view *rec = group_of(&__vmt_DuOSDRecordAndCapture, home, screen);
    osd_word(rec, &__vmt_DuOSDSDStateGroup, 1500, 150, 2, "SD card");
    view *more = group_of(&__vmt_DuOSDRecordIndicators, rec, screen);
    osd_word(more, &__vmt_DuOSDRecStateGroupWithTime, 1660, 160, 3, "REC 456");
    drawer = group_of(&__vmt_DuDrawerContainer, root, screen);
    group_of(&__vmt_DuThemedControlsDrawerGripper, drawer, (XRect){ 900, 1070, 1020, 1080 });
    notes = group_of(&__vmt_DuNotificationViewView, root, screen);
    capsule = group_of(&__vmt_DuNotificationViewCapsule, notes, (XRect){ 660, 20, 1260, 80 });
    toast = group_of(&__vmt_DuNotificationViewToast, notes, (XRect){ 560, 640, 1360, 760 });
    for (int i = 0; i < 2; i++) {
        view *v = i ? toast : capsule;
        const XRect all = { 0, 0, v->at.x2 - v->at.x1, v->at.y2 - v->at.y1 };
        box_in(v, all, GROUND, 230);
        text_in(v, all, i ? font_body : font_small, WHITE, 0, "");
        v->visible = 0;
    }
    dialogs = group_of(&__vmt_DuGlobalDialogsGlobalDialogLayer, root, screen);
    dialogs->visible = 0;
    menu = group_of(&__vmt_DuStatusMenu, root, (XRect){ 60, 60, 960, 1020 });
    menu->visible = 0;
    root->focus = home;

    sheets_make();
    fleet_make();
    static unsigned char px[96 * 72 * 4];
    for (int y = 0; y < 72; y++)
        for (int x = 0; x < 96; x++) {
            const int edge = x < 5 || y < 5 || x > 90 || y > 66;
            unsigned char *c = px + (y * 96 + x) * 4;
            c[0] = edge ? 0xff : 0x32, c[1] = edge ? 0xcc : 0x32, c[2] = edge ? 0 : 0x32, c[3] = 255;
        }
    static picture_resource icon = { .magic = 0x626d7064, .format = 1, .w = 96, .h = 72, .frames = 1, .frame = &sheet_frame, .pixel1 = px };
    static const resource_entry icon_entry = { .block = &icon };
    static const resource icon_resource = { &icon_entry, 1, 0 };
    plain_icon = EwLoadResource(&icon_resource, &__vmt_ResourcesBitmap);
    view *holder = image_in(root, (XRect){ 0, 0, 0, 0 }, plain_icon); /* keeps the picture */
    holder->visible = 0;
    add(&main_source, main_item, main_does, "Aircraft", "Aircraft List and Analog change this list", open_craft, NULL);
    add(&main_source, main_item, main_does, "Flight controller's canvas", "off, then each of its four sheets: OSD Fonts", canvas_next,
        NULL);
    add(&main_source, main_item, main_does, "Send a notice", "four, one after the other: Quality of Life", note_next, NULL);
    add(&main_source, main_item, main_does, "More", "tinkerglass is in here", open_more, NULL);
    add(&more_source, more_item, more_does, "Wireless streaming", "a stand-in, does nothing", nothing, plain_icon);

    if (pthread_create(&t, NULL, loader, NULL)) exit(1);
    DuBitmapExternBitmap_Reload(extern_bitmap);
    input_open();
    used_at = clock_ms();
}

static void look_around(void) {
    char b[16] = "";
    const int fd = open("/dev/flight", O_RDONLY | O_CLOEXEC);
    if (fd >= 0) {
        if (read(fd, b, sizeof b - 1) < 0) b[0] = 0;
        close(fd);
    }
    connected = b[0] == '1', motors = b[1] == '1';
    CoreGroup_OnSetVisible(layer, !connected); /* DJI's too: its home picture is for no drone */
    if (idle_state == ACTIVE && now - used_at > 180000) idle_state = SCREENSAVER;
    void *vst = _ZN10VstManager11getInstanceEv();
    char say[160];
    snprintf(say, sizeof say, "%s%s%s",
             idle_state == SCREENSAVER ? "screensaver  "
             : idle_state == BUSY      ? "kept awake  "
                                       : "",
             _ZNK10VstManager11getVstStateEv(vst) ? "Real View is on  " : "",
             motors      ? "armed"
             : connected ? "drone connected"
                         : "no drone");
    text_set(mode, say);
}
void screens_turn(void) {
    static int64_t looked;
    now = clock_ms();
    input_turn();
    background_turn();
    if (note_until && now > note_until) {
        note_until = 0, shown_note = NULL;
        CoreGroup_OnSetVisible(capsule, 0);
        CoreGroup_OnSetVisible(toast, 0);
    }
    if (now - looked < 200) return;
    looked = now;
    look_around();
}
