/* SPDX-License-Identifier: AGPL-3.0-or-later */
/* The goggles' flash: /vendor, /data and /cache as FUSE file systems that forget at a power cut what ext4 with its defaults would forget
 * (data=ordered, delayed allocation, auto_da_alloc, a journal commit every 5 s).
 *
 *   flash SEED SEEN KEPT MB [SEEN KEPT MB ...]     serves what lies in the folder KEPT at SEEN. Lines on standard input:
 *       count            how many operations changed something so far
 *       arm N            cut at the Nth such operation from now on, and say so
 *       cut | off        the power goes | everything is written first. Either way KEPT then has what the flash has, and the program ends
 *
 * Three states of a file: what programs see (`now`), what is in allocated blocks (`flash`, `size` long), and what the last commit of the
 * journal made of it (`kept`, `kept_size`). A folder and the modes have two. A cut leaves the kept ones of all.
 */
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <linux/fuse.h>
#include <poll.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/mount.h>
#include <sys/prctl.h>
#include <sys/stat.h>
#include <sys/uio.h>
#include <sys/xattr.h>
#include <time.h>
#include <unistd.h>
#include <signal.h>

#define LABEL "security.selinux"
enum { PAGE = 4096, NAME = 256, REQUEST = 1 << 20, PARTS = 3, LAST = 60, COMMIT_MS = 5000 };

typedef struct {
    int uses;
    size_t len, room;
    uint8_t *at;
} blocks; /* what is past len reads as zeros */
typedef struct node node;
typedef struct {
    char name[NAME];
    node *to;
} entry;
typedef struct {
    entry *at;
    int n, room;
} entries;
struct node {
    uint64_t id;
    mode_t mode, kept_mode;
    int links, opens, kept_links, changed, close_flushes;
    struct timespec time;
    char *target;
    char label[80], kept_label[80]; /* security.selinux, the only attribute here */
    entries in, kept_in;
    blocks *now, *flash, *kept;
    size_t size, kept_size; /* len of flash and of kept that the inode knows */
    uint8_t *dirty;         /* a byte for each page of now that flash does not have */
    size_t dirty_room;
    int64_t dirty_since; /* ms, 0: clean */
    node *up;            /* for the list of last operations only */
    char name[64];
};
typedef struct {
    int fd;
    const char *seen, *kept;
    int64_t limit, used, commit_at, expire;
    node **node;
    uint64_t n, room;
} part;

static part parts[PARTS];
static int nparts;
static long operations, cut_at;
static char last[LAST][400];
static uint64_t dice;

static const int64_t *shift; /* ns that the goggles' clock is off: files get its time */
static struct timespec goggles_time(void) {
    struct timespec t;
    clock_gettime(CLOCK_REALTIME, &t);
    const int64_t ns = t.tv_sec * 1000000000LL + t.tv_nsec + (shift ? *shift : 0);
    return (struct timespec){ ns / 1000000000, ns % 1000000000 };
}
static int64_t now_ms(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC_RAW, &t);
    return t.tv_sec * 1000LL + t.tv_nsec / 1000000;
}
static uint32_t roll(uint32_t below) {
    dice ^= dice << 13, dice ^= dice >> 7, dice ^= dice << 17;
    return (uint32_t)(dice >> 20) % below;
}
static void fail(const char *what) {
    fprintf(stderr, "flash: %s: %s\n", what, strerror(errno));
    exit(1);
}
static void *more(void *at, size_t n) {
    void *p = realloc(at, n);
    if (!p) fail("memory");
    return p;
}

/* ---- blocks ---- */

static blocks *fresh(void) {
    blocks *b = calloc(1, sizeof *b);
    if (!b) fail("memory");
    b->uses = 1;
    return b;
}
static void drop(blocks *b) {
    if (b && !--b->uses) {
        free(b->at);
        free(b);
    }
}
static blocks *share(blocks *b) {
    b->uses++;
    return b;
}
static void grow(blocks *b, size_t len) {
    if (len > b->room) {
        const size_t room = len > 65536 ? len * 3 / 2 : (len + 4095) / 4096 * 4096 * 2;
        b->at = more(b->at, room);
        memset(b->at + b->room, 0, room - b->room);
        b->room = room;
    }
    if (len > b->len) b->len = len;
}
static void put(blocks *b, size_t at, const void *from, size_t n) {
    if (n) {
        grow(b, at + n);
        memcpy(b->at + at, from, n);
    }
}
static int64_t blocks_of(size_t len) { return (int64_t)((len + PAGE - 1) / PAGE * PAGE); }

/* ---- the journal ---- */

static node *new_node(part *p, mode_t mode) {
    if (p->n == p->room) p->node = more(p->node, sizeof(node *) * (p->room = p->room ? p->room * 2 : 256));
    node *f = calloc(1, sizeof *f);
    if (!f) fail("memory");
    f->id = p->n + 1;
    f->mode = mode;
    f->changed = 1;
    f->time = goggles_time();
    if (S_ISREG(mode)) f->now = fresh(), f->flash = fresh(), f->kept = share(f->flash);
    p->used += PAGE / 8;
    return p->node[p->n++] = f;
}

/* The pages that flash does not have, all or only the first `most`, go into allocated blocks. The inode knows its new length at once,
 * the journal at its next commit. */
static void flush(node *f, long most) {
    if (!f->now || !f->dirty_since) return;
    const size_t len = f->now->len;
    for (size_t i = 0; i * PAGE < len; i++) {
        if (i >= f->dirty_room || !f->dirty[i]) continue;
        if (most-- <= 0) return;
        const size_t at = i * PAGE, n = len - at < PAGE ? len - at : PAGE;
        put(f->flash, at, f->now->at + at, n);
        f->dirty[i] = 0;
    }
    f->size = len;
    f->dirty_since = 0;
    f->changed = 1;
}

static void forget_unused(part *p, node *f) {
    if (f->links || f->opens || f->kept_links || !f->now) return;
    p->used -= blocks_of(f->now->len) + PAGE / 8;
    drop(f->now), drop(f->flash), drop(f->kept);
    f->now = f->flash = f->kept = NULL;
    free(f->dirty);
    f->dirty = NULL, f->dirty_room = 0, f->dirty_since = 0;
}

static void commit(part *p) {
    for (uint64_t i = 0; i < p->n; i++) {
        node *f = p->node[i];
        if (!f->changed) continue;
        f->changed = 0;
        f->kept_mode = f->mode;
        memcpy(f->kept_label, f->label, sizeof f->label);
        if (f->now) {
            if (f->kept != f->flash) drop(f->kept), f->kept = share(f->flash);
            f->kept_size = f->size;
        }
        if (!S_ISDIR(f->mode)) continue;
        for (int k = 0; k < f->in.n; k++) f->in.at[k].to->kept_links++;
        for (int k = 0; k < f->kept_in.n; k++) {
            node *g = f->kept_in.at[k].to;
            g->kept_links--;
            forget_unused(p, g);
        }
        f->kept_in.at = more(f->kept_in.at, sizeof(entry) * (size_t)(f->in.n + 1));
        memcpy(f->kept_in.at, f->in.at, sizeof(entry) * (size_t)f->in.n);
        f->kept_in.n = f->in.n;
    }
    p->commit_at = now_ms() + COMMIT_MS;
}

static void sync_all(part *p) {
    for (uint64_t i = 0; i < p->n; i++) flush(p->node[i], INT32_MAX);
    commit(p);
}

/* What the kernel does by itself: dirty pages go out after a while, the journal every 5 s. */
static void by_itself(part *p) {
    const int64_t t = now_ms();
    if (t < p->commit_at) return;
    for (uint64_t i = 0; i < p->n; i++)
        if (p->node[i]->dirty_since && t - p->node[i]->dirty_since > p->expire) flush(p->node[i], INT32_MAX);
    commit(p);
}

/* ---- in and out of the folder that keeps it ---- */

static void enter(node *d, const char *name, node *f) {
    if (d->in.n == d->in.room) d->in.at = more(d->in.at, sizeof(entry) * (size_t)(d->in.room = d->in.room * 2 + 8));
    snprintf(d->in.at[d->in.n].name, NAME, "%s", name);
    d->in.at[d->in.n++].to = f;
    d->changed = 1;
    d->time = goggles_time();
    f->links++;
    f->up = d;
    snprintf(f->name, sizeof f->name, "%.63s", name);
}

static void load(part *p, node *d, const char *path) {
    DIR *dir = opendir(path);
    if (!dir) fail(path);
    for (struct dirent *e; (e = readdir(dir));) {
        if (!strcmp(e->d_name, ".") || !strcmp(e->d_name, "..")) continue;
        char one[4096];
        struct stat st;
        snprintf(one, sizeof one, "%s/%s", path, e->d_name);
        if (lstat(one, &st)) fail(one);
        node *f = new_node(p, st.st_mode);
        f->time = st.st_mtim;
        if (lgetxattr(one, LABEL, f->label, sizeof f->label - 1) < 0) f->label[0] = 0;
        enter(d, e->d_name, f);
        if (S_ISDIR(st.st_mode)) load(p, f, one);
        else if (S_ISLNK(st.st_mode)) {
            f->target = calloc(1, (size_t)st.st_size + 1);
            if (!f->target || readlink(one, f->target, (size_t)st.st_size) < 0) fail(one);
        } else if (S_ISREG(st.st_mode) && st.st_size) {
            const int fd = open(one, O_RDONLY | O_CLOEXEC);
            grow(f->now, (size_t)st.st_size);
            if (fd < 0 || pread(fd, f->now->at, (size_t)st.st_size, 0) != st.st_size) fail(one);
            close(fd);
            put(f->flash, 0, f->now->at, f->now->len);
            f->size = f->now->len;
            p->used += blocks_of(f->size);
        }
    }
    closedir(dir);
}

static void clear(const char *path) {
    DIR *dir = opendir(path);
    if (!dir) return;
    for (struct dirent *e; (e = readdir(dir));) {
        if (!strcmp(e->d_name, ".") || !strcmp(e->d_name, "..")) continue;
        char one[4096];
        snprintf(one, sizeof one, "%s/%s", path, e->d_name);
        if (e->d_type == DT_DIR) clear(one), rmdir(one);
        else unlink(one);
    }
    closedir(dir);
}

static void save(const node *d, const char *path) {
    for (int i = 0; i < d->kept_in.n; i++) {
        const node *f = d->kept_in.at[i].to;
        char one[4096];
        snprintf(one, sizeof one, "%s/%s", path, d->kept_in.at[i].name);
        if (S_ISDIR(f->mode)) {
            if (mkdir(one, 0700)) fail(one);
            save(f, one);
        } else if (S_ISLNK(f->mode)) {
            if (symlink(f->target, one)) fail(one);
            continue;
        } else if (S_ISREG(f->mode)) {
            const int fd = open(one, O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC, 0600);
            const size_t have = f->kept->len < f->kept_size ? f->kept->len : f->kept_size;
            if (fd < 0 || (have && pwrite(fd, f->kept->at, have, 0) != (ssize_t)have) || ftruncate(fd, (off_t)f->kept_size)) fail(one);
            close(fd);
        } else if (mknod(one, f->mode, 0)) continue;
        if (chmod(one, f->kept_mode & 07777)) fail(one);
        if (f->kept_label[0] && lsetxattr(one, LABEL, f->kept_label, strlen(f->kept_label) + 1, 0)) fail(one);
        const struct timespec t[2] = { f->time, f->time };
        utimensat(AT_FDCWD, one, t, 0);
    }
}

static _Noreturn void end(int whole) {
    for (int i = 0; i < nparts; i++) {
        if (whole) sync_all(&parts[i]);
        close(parts[i].fd); /* all of them, before anything is written: from here on nobody gets an answer */
    }
    for (int i = 0; i < nparts; i++) umount2(parts[i].seen, MNT_DETACH);
    for (int i = 0; i < nparts; i++) {
        clear(parts[i].kept);
        save(parts[i].node[0], parts[i].kept);
    }
    for (int i = 0; i < LAST; i++) {
        const char *line = last[(operations + i) % LAST];
        if (*line) fprintf(stderr, "%s\n", line);
    }
    fprintf(stderr, "flash: %s after %ld operations\n", whole ? "off" : "cut", operations);
    printf("gone %ld\n", operations);
    fflush(stdout);
    exit(0);
}

/* ---- the answers ---- */

static void path_of(const part *p, const node *f, char *out, size_t n) {
    char tail[300] = "", now[300];
    for (int deep = 0; f && f->up && deep < 12; f = f->up, deep++) {
        snprintf(now, sizeof now, "/%s%.230s", f->name, tail);
        strcpy(tail, now);
    }
    snprintf(out, n, "%s%s", strrchr(p->seen, '/'), tail);
}

/* Counts an operation that changes something. The power can go in the middle of it: then it has not happened, or half of it. */
static void changes(part *p, node *f, const char *what, const char *name, node *flushed) {
    char path[340];
    path_of(p, f, path, sizeof path);
    snprintf(last[operations % LAST], sizeof last[0], "%s %s%s%.40s", what, path, name ? "/" : "", name ? name : "");
    operations++;
    if (!cut_at || operations < cut_at) return;
    if (flushed && flushed->now) flush(flushed, (long)roll((uint32_t)(flushed->now->len / PAGE + 2)));
    end(0);
}

static void answer(const part *p, uint64_t unique, int error, const void *data, size_t n) {
    struct fuse_out_header h = { .len = (uint32_t)(sizeof h + n), .error = -error, .unique = unique };
    struct iovec v[2] = { { &h, sizeof h }, { (void *)data, n } };
    if (writev(p->fd, v, n ? 2 : 1) < 0 && errno != ENOENT) fprintf(stderr, "flash: an answer was refused: %s\n", strerror(errno));
}

static struct fuse_attr attr(const node *f) {
    const uint64_t size = f->now ? f->now->len : f->target ? strlen(f->target) : S_ISDIR(f->mode) ? PAGE : 0;
    const uint64_t t = (uint64_t)f->time.tv_sec;
    const uint32_t ns = (uint32_t)f->time.tv_nsec;
    return (struct fuse_attr){ .ino = f->id,
                               .size = size,
                               .blocks = (size + 511) / 512,
                               .atime = t,
                               .mtime = t,
                               .ctime = t,
                               .atimensec = ns,
                               .mtimensec = ns,
                               .ctimensec = ns,
                               .mode = f->mode,
                               .nlink = (uint32_t)(S_ISDIR(f->mode) ? 2 : f->links),
                               .blksize = PAGE };
}

static struct fuse_entry_out found(const node *f) { /* nobody else changes it: the kernel may remember it */
    return (struct fuse_entry_out){ .nodeid = f->id, .generation = 1, .entry_valid = 3600, .attr_valid = 3600, .attr = attr(f) };
}

static int find(const node *d, const char *name) {
    for (int i = 0; i < d->in.n; i++)
        if (!strcmp(d->in.at[i].name, name)) return i;
    return -1;
}

static void leave(part *p, node *d, int i) {
    node *f = d->in.at[i].to;
    d->in.at[i] = d->in.at[--d->in.n];
    d->changed = 1;
    d->time = goggles_time();
    f->links--;
    f->changed = 1;
    forget_unused(p, f);
}

static int set_length(part *p, node *f, size_t len) {
    blocks *b = f->now;
    if (len > b->len) {
        if (p->used + blocks_of(len) - blocks_of(b->len) > p->limit) return ENOSPC;
        p->used += blocks_of(len) - blocks_of(b->len);
        grow(b, len);
        f->size = len;
    } else if (len < b->len) {
        if (!len) f->close_flushes = 1;
        p->used -= blocks_of(b->len) - blocks_of(len);
        memset(b->at + len, 0, b->len - len);
        b->len = len;
        for (size_t i = (len + PAGE - 1) / PAGE; i < f->dirty_room; i++) f->dirty[i] = 0;
        /* the blocks are only given back once the journal knows, so the kept file keeps its own */
        blocks *cut = fresh();
        put(cut, 0, f->flash->at, f->flash->len < len ? f->flash->len : len);
        drop(f->flash);
        f->flash = cut;
        if (f->size > len) f->size = len;
    }
    f->changed = 1;
    f->time = goggles_time();
    return 0;
}

static int write_at(part *p, node *f, size_t at, const uint8_t *from, size_t n) {
    const size_t len = at + n > f->now->len ? at + n : f->now->len;
    if (p->used + blocks_of(len) - blocks_of(f->now->len) > p->limit) return ENOSPC;
    p->used += blocks_of(len) - blocks_of(f->now->len);
    /* An append into a block that is there already: the inode is longer at once, its data goes out later. Zeros, if the power goes between. */
    const size_t there = (size_t)blocks_of(f->size);
    if (n && at < there) {
        const size_t to = at + n < there ? at + n : there;
        if (to > f->size) f->size = to;
    }
    put(f->now, at, from, n);
    const size_t pages = (len + PAGE - 1) / PAGE;
    if (pages > f->dirty_room) {
        f->dirty = more(f->dirty, pages * 2);
        memset(f->dirty + f->dirty_room, 0, pages * 2 - f->dirty_room);
        f->dirty_room = pages * 2;
    }
    for (size_t i = at / PAGE; n && i <= (at + n - 1) / PAGE; i++) f->dirty[i] = 1;
    if (!f->dirty_since) f->dirty_since = now_ms();
    f->changed = 1;
    f->time = goggles_time();
    return 0;
}

static int rename_to(part *p, node *a, node *b, const char *from, const char *to, unsigned flags) {
    const int i = find(a, from), k = find(b, to);
    if (i < 0) return ENOENT;
    node *f = a->in.at[i].to;
    if (flags & ~1u) return EINVAL;
    if (k >= 0) {
        node *old = b->in.at[k].to;
        if (flags & 1) return EEXIST;
        if (old == f) return 0;
        if (S_ISDIR(old->mode) && old->in.n) return ENOTEMPTY;
        flush(f, INT32_MAX); /* auto_da_alloc: what replaces a file has its data out before the journal knows of it */
        leave(p, b, k);
    }
    f->links++; /* not gone in between */
    leave(p, a, find(a, from));
    enter(b, to, f);
    f->links--;
    f->changed = 1;
    return 0;
}

static size_t list(const node *d, uint64_t from, char *out, size_t room) {
    size_t n = 0;
    for (uint64_t i = from; i < (uint64_t)d->in.n + 2; i++) {
        const char *name = i == 0 ? "." : i == 1 ? ".." : d->in.at[i - 2].name;
        const node *f = i < 2 ? d : d->in.at[i - 2].to;
        const size_t len = strlen(name), one = FUSE_DIRENT_ALIGN(FUSE_NAME_OFFSET + len);
        if (n + one > room) break;
        struct fuse_dirent *e = (struct fuse_dirent *)(out + n);
        memset(e, 0, one);
        e->ino = f->id, e->off = i + 1, e->namelen = (uint32_t)len, e->type = f->mode >> 12;
        memcpy(e->name, name, len);
        n += one;
    }
    return n;
}

/* A folder that is read while files go from it: what readdir gives must not skip any. So an open one is a copy. */
typedef struct {
    char *at;
    size_t len;
} listing;

static void serve(part *p) {
    static char in[REQUEST + 65536], out[REQUEST + 65536];
    const ssize_t got = read(p->fd, in, sizeof in);
    if (got < (ssize_t)sizeof(struct fuse_in_header)) {
        if (errno == ENODEV) end(0);
        return;
    }
    const struct fuse_in_header *h = (void *)in;
    char *arg = in + sizeof *h;
    node *f = h->nodeid && h->nodeid <= p->n ? p->node[h->nodeid - 1] : NULL;
#define SAY(error, data, n) return answer(p, h->unique, error, data, n)
#define TAKE(type, name)                                                                                                                   \
    const struct type *name = (void *)arg;                                                                                                 \
    char *rest = arg + sizeof *name;                                                                                                       \
    (void)rest
    if (h->opcode == FUSE_INIT) {
        TAKE(fuse_init_in, i);
        struct fuse_init_out o = { .major = 7,
                                   .minor = i->minor < 45 ? i->minor : 45,
                                   .max_readahead = i->max_readahead,
                                   .max_write = REQUEST,
                                   .flags = i->flags & (FUSE_BIG_WRITES | FUSE_ATOMIC_O_TRUNC | FUSE_MAX_PAGES | FUSE_ASYNC_READ),
                                   .max_background = 64,
                                   .congestion_threshold = 48,
                                   .time_gran = 1,
                                   .max_pages = REQUEST / PAGE };
        SAY(0, &o, sizeof o);
    }
    if (h->opcode == FUSE_FORGET || h->opcode == FUSE_BATCH_FORGET || h->opcode == FUSE_INTERRUPT) return;
    if (!f) SAY(h->opcode == FUSE_DESTROY ? 0 : ESTALE, NULL, 0);
    switch (h->opcode) {
    case FUSE_LOOKUP: {
        const int i = find(f, arg);
        if (i < 0) {
            struct fuse_entry_out none = { .entry_valid = 3600 };
            SAY(0, &none, sizeof none);
        }
        struct fuse_entry_out o = found(f->in.at[i].to);
        SAY(0, &o, sizeof o);
    }
    case FUSE_GETATTR: {
        struct fuse_attr_out o = { .attr_valid = 3600, .attr = attr(f) };
        SAY(0, &o, sizeof o);
    }
    case FUSE_SETATTR: {
        TAKE(fuse_setattr_in, s);
        changes(p, f, s->valid & FATTR_SIZE ? "truncate" : "setattr", NULL, NULL);
        if (s->valid & FATTR_MODE) f->mode = (f->mode & S_IFMT) | (s->mode & 07777), f->changed = 1;
        if (s->valid & FATTR_SIZE && f->now) {
            const int e = set_length(p, f, s->size);
            if (e) SAY(e, NULL, 0);
        }
        if (s->valid & FATTR_MTIME && !(s->valid & FATTR_MTIME_NOW)) f->time = (struct timespec){ (time_t)s->mtime, s->mtimensec };
        struct fuse_attr_out o = { .attr_valid = 3600, .attr = attr(f) };
        SAY(0, &o, sizeof o);
    }
    case FUSE_READLINK: SAY(f->target ? 0 : EINVAL, f->target, f->target ? strlen(f->target) : 0);
    case FUSE_SYMLINK:
    case FUSE_MKNOD:
    case FUSE_MKDIR:
    case FUSE_CREATE: {
        const char *name = arg, *target = NULL;
        mode_t mode = S_IFLNK | 0777;
        const char *what = "symlink";
        if (h->opcode == FUSE_SYMLINK) target = arg + strlen(arg) + 1;
        else if (h->opcode == FUSE_MKNOD) {
            TAKE(fuse_mknod_in, m);
            name = rest, mode = m->mode & ~m->umask, what = "mknod";
        } else if (h->opcode == FUSE_MKDIR) {
            TAKE(fuse_mkdir_in, m);
            name = rest, mode = S_IFDIR | (m->mode & ~m->umask & 07777), what = "mkdir";
        } else {
            TAKE(fuse_create_in, m);
            name = rest, mode = S_IFREG | (m->mode & ~m->umask & 07777), what = "create";
        }
        changes(p, f, what, name, NULL);
        if (find(f, name) >= 0) SAY(EEXIST, NULL, 0);
        if (p->used + PAGE > p->limit) SAY(ENOSPC, NULL, 0);
        node *g = new_node(p, mode);
        if (target && !(g->target = strdup(target))) fail("memory");
        enter(f, name, g);
        struct {
            struct fuse_entry_out e;
            struct fuse_open_out o;
        } o = { .e = found(g), .o = { .fh = g->id, .open_flags = FOPEN_KEEP_CACHE } };
        if (h->opcode != FUSE_CREATE) SAY(0, &o.e, sizeof o.e);
        g->opens++;
        SAY(0, &o, sizeof o);
    }
    case FUSE_UNLINK:
    case FUSE_RMDIR: {
        changes(p, f, h->opcode == FUSE_UNLINK ? "unlink" : "rmdir", arg, NULL);
        const int i = find(f, arg);
        if (i < 0) SAY(ENOENT, NULL, 0);
        if (S_ISDIR(f->in.at[i].to->mode) && f->in.at[i].to->in.n) SAY(ENOTEMPTY, NULL, 0);
        leave(p, f, i);
        SAY(0, NULL, 0);
    }
    case FUSE_RENAME:
    case FUSE_RENAME2: {
        const struct fuse_rename2_in *r = (void *)arg;
        const char *from = arg + (h->opcode == FUSE_RENAME ? sizeof(struct fuse_rename_in) : sizeof *r), *to = from + strlen(from) + 1;
        changes(p, f, "rename to", to, NULL);
        SAY(rename_to(p, f, p->node[r->newdir - 1], from, to, h->opcode == FUSE_RENAME ? 0 : r->flags), NULL, 0);
    }
    case FUSE_LINK: {
        TAKE(fuse_link_in, l);
        changes(p, f, "link", rest, NULL);
        node *g = p->node[l->oldnodeid - 1];
        enter(f, rest, g);
        g->changed = 1;
        struct fuse_entry_out o = found(g);
        SAY(0, &o, sizeof o);
    }
    case FUSE_OPEN: {
        TAKE(fuse_open_in, i);
        if (i->flags & O_TRUNC && f->now) {
            changes(p, f, "truncate", NULL, NULL);
            set_length(p, f, 0);
        }
        f->opens++;
        struct fuse_open_out o = { .fh = f->id, .open_flags = i->flags & O_TRUNC ? 0 : FOPEN_KEEP_CACHE };
        SAY(0, &o, sizeof o);
    }
    case FUSE_READ: {
        TAKE(fuse_read_in, r);
        if (!f->now || r->offset >= f->now->len) SAY(0, NULL, 0);
        const size_t left = f->now->len - r->offset;
        SAY(0, f->now->at + r->offset, left < r->size ? left : r->size);
    }
    case FUSE_WRITE: {
        TAKE(fuse_write_in, w);
        changes(p, f, "write", NULL, NULL);
        const int e = write_at(p, f, w->offset, (uint8_t *)rest, w->size);
        struct fuse_write_out o = { .size = w->size };
        SAY(e, &o, e ? 0 : sizeof o);
    }
    case FUSE_FLUSH: SAY(0, NULL, 0);
    case FUSE_RELEASE:
        f->opens--;
        if (f->close_flushes && !f->opens) f->close_flushes = 0, flush(f, INT32_MAX);
        forget_unused(p, f);
        SAY(0, NULL, 0);
    case FUSE_FSYNC:
    case FUSE_FSYNCDIR:
        changes(p, f, "fsync", NULL, f);
        flush(f, INT32_MAX);
        commit(p);
        SAY(0, NULL, 0);
    case FUSE_GETXATTR: {
        TAKE(fuse_getxattr_in, x);
        if (!strcmp(rest, LABEL) && f->label[0]) {
            const size_t n = strlen(f->label) + 1;
            struct fuse_getxattr_out o = { .size = (uint32_t)n };
            if (!x->size) SAY(0, &o, sizeof o);
            SAY(x->size < n ? ERANGE : 0, f->label, x->size < n ? 0 : n);
        }
        if (strcmp(rest, "user.sync")) SAY(ENODATA, NULL, 0);
        changes(p, f, "sync", NULL, NULL); /* sync(), syncfs() and a remount to read-only do not come through FUSE: the shim asks so */
        sync_all(p);
        SAY(ENODATA, NULL, 0);
    }
    case FUSE_SETXATTR: {
        const struct fuse_setxattr_in *x = (void *)arg;
        const char *name = arg + FUSE_COMPAT_SETXATTR_IN_SIZE, *value = name + strlen(name) + 1;
        if (strcmp(name, LABEL)) SAY(EOPNOTSUPP, NULL, 0);
        if (x->size >= sizeof f->label) SAY(ERANGE, NULL, 0);
        changes(p, f, "label", NULL, NULL);
        memset(f->label, 0, sizeof f->label);
        memcpy(f->label, value, x->size);
        f->changed = 1;
        SAY(0, NULL, 0);
    }
    case FUSE_LISTXATTR: {
        struct fuse_getxattr_out o = { 0 };
        SAY(0, &o, sizeof o);
    }
    case FUSE_OPENDIR: {
        listing *l = calloc(1, sizeof *l);
        const size_t room = ((size_t)f->in.n + 2) * (NAME + 32);
        if (!l || !(l->at = malloc(room))) fail("memory");
        l->len = list(f, 0, l->at, room);
        struct fuse_open_out o = { .fh = (uint64_t)(uintptr_t)l };
        SAY(0, &o, sizeof o);
    }
    case FUSE_READDIR: {
        TAKE(fuse_read_in, r);
        const listing *l = (listing *)(uintptr_t)r->fh;
        size_t at = 0, n = 0;
        for (uint64_t k = 0; k < r->offset && at < l->len; k++) at += FUSE_DIRENT_SIZE((struct fuse_dirent *)(l->at + at));
        while (at + n < l->len) {
            const size_t one = FUSE_DIRENT_SIZE((struct fuse_dirent *)(l->at + at + n));
            if (n + one > r->size) break;
            n += one;
        }
        SAY(0, l->at + at, n);
    }
    case FUSE_RELEASEDIR: {
        TAKE(fuse_release_in, r);
        listing *l = (listing *)(uintptr_t)r->fh;
        free(l->at), free(l);
        SAY(0, NULL, 0);
    }
    case FUSE_STATFS: {
        const uint64_t left = p->used < p->limit ? (uint64_t)(p->limit - p->used) / PAGE : 0;
        struct fuse_statfs_out o = { .st = { .blocks = (uint64_t)p->limit / PAGE,
                                             .bfree = left,
                                             .bavail = left,
                                             .files = 65536,
                                             .ffree = 60000,
                                             .bsize = PAGE,
                                             .namelen = NAME - 1,
                                             .frsize = PAGE } };
        SAY(0, &o, sizeof o);
    }
    default: SAY(ENOSYS, out, 0);
    }
}

static void start(part *p, const char *seen, const char *kept, long mb) {
    *p = (part){ .seen = seen, .kept = kept, .limit = mb << 20 };
    struct stat st;
    if (stat(kept, &st)) fail(kept);
    load(p, new_node(p, st.st_mode), kept);
    commit(p);
    p->commit_at = now_ms() + roll(COMMIT_MS);
    p->expire = 2000 + roll(28000); /* how long the kernel lets data lie: 30 s, or 2 s where Android's init.rc says so */
    p->fd = open("/dev/fuse", O_RDWR | O_CLOEXEC | O_NONBLOCK);
    if (p->fd < 0) fail("/dev/fuse");
    char how[200];
    snprintf(how, sizeof how, "fd=%d,rootmode=%o,user_id=0,group_id=0,default_permissions,max_read=%d", p->fd, st.st_mode, REQUEST);
    const unsigned long read_only = strcmp(strrchr(seen, '/'), "/vendor") ? 0 : MS_RDONLY; /* as the goggles mount it */
    if (mount("flash", seen, "fuse", MS_NOSUID | MS_NODEV | read_only, how)) fail(seen);
}

int main(int argc, char **argv) {
    if (argc < 5 || (argc - 2) % 3 || (argc - 2) / 3 > PARTS) return 2;
    prctl(PR_SET_PDEATHSIG, SIGKILL);
    umask(0);
    dice = strtoull(argv[1], NULL, 10) * 0x9e3779b97f4a7c15u + 88172645463325252u;
    nparts = (argc - 2) / 3;
    const int clock = open(getenv("FLASH_CLOCK") ? getenv("FLASH_CLOCK") : "", O_RDONLY | O_CLOEXEC);
    void *m = clock < 0 ? MAP_FAILED : mmap(NULL, sizeof *shift, PROT_READ, MAP_SHARED, clock, 0);
    if (m != MAP_FAILED) shift = m;
    for (int i = 0; i < nparts; i++) start(&parts[i], argv[2 + i * 3], argv[3 + i * 3], atol(argv[4 + i * 3]));
    printf("ready 0\n");
    fflush(stdout);
    struct pollfd wait[PARTS + 1] = { { .fd = 0, .events = POLLIN } };
    for (int i = 0; i < nparts; i++) wait[i + 1] = (struct pollfd){ .fd = parts[i].fd, .events = POLLIN };
    for (;;) {
        poll(wait, (nfds_t)nparts + 1, 200);
        for (int i = 0; i < nparts; i++) {
            if (wait[i + 1].revents) serve(&parts[i]);
            by_itself(&parts[i]);
        }
        if (!wait[0].revents) continue;
        char line[100];
        const ssize_t n = read(0, line, sizeof line - 1);
        if (n <= 0) end(1);
        line[n] = 0;
        if (!strncmp(line, "count", 5)) printf("count %ld\n", operations), fflush(stdout);
        else if (!strncmp(line, "arm ", 4)) cut_at = operations + atol(line + 4), printf("armed %ld\n", cut_at), fflush(stdout);
        else if (!strncmp(line, "cut", 3)) end(0);
        else if (!strncmp(line, "off", 3)) end(1);
    }
}
