/* SPDX-License-Identifier: AGPL-3.0-or-later */
/* DMA-buffer allocator for DJI's libion.so: plain memory with an integer
 * handle per buffer, so fb_mem and EW's GUI buffers get real, writable RAM.
 * Addresses are host virtual addresses; nothing here talks to hardware. */
#include "shim.h"
#include <errno.h>
#include <fcntl.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <pthread.h>
#include <sys/mman.h>
#include <unistd.h>

#define MAXBUF 256

struct buf {
    int used;
    int share_fd;
    void *ptr;
    size_t size;
};

static struct buf bufs[MAXBUF];
static int share_buf[4096];
static pthread_mutex_t ion_lock = PTHREAD_MUTEX_INITIALIZER;
static struct buf *lookup(int handle) {
    if (handle <= 0 || handle > MAXBUF) return NULL;
    struct buf *b = &bufs[handle - 1];
    return b->used ? b : NULL;
}

static struct buf *find_share(int fd) {
    if (fd < 0) return NULL;
    if (fd < (int)(sizeof(share_buf) / sizeof(share_buf[0])) && share_buf[fd]) {
        struct buf *b = lookup(share_buf[fd]);
        if (b) return b;
    }
    for (int i = 0; i < MAXBUF; i++)
        if (bufs[i].used && bufs[i].share_fd == fd) return &bufs[i];
    return NULL;
}

EXPORT int ion_open(void) { return open("/dev/zero", O_RDONLY | O_CLOEXEC); }
EXPORT int ion_close(int fd) { return close(fd) < 0 ? -errno : 0; }
EXPORT int ion_is_legacy(int fd) {
    (void)fd;
    return 0;
}

EXPORT int ion_alloc(int fd, size_t len, size_t align, unsigned int heap_mask, unsigned int flags, int *handle) {
    (void)fd;
    (void)heap_mask;
    (void)flags;
    if (!handle) return -EINVAL;
    size_t a = 4096;
    while (a < align) a <<= 1;
    align = a;
    pthread_mutex_lock(&ion_lock);
    int h = -1;
    for (int i = 0; i < MAXBUF; i++)
        if (!bufs[i].used) {
            h = i + 1;
            break;
        }
    if (h < 0) {
        pthread_mutex_unlock(&ion_lock);
        return -ENOMEM;
    }
    size_t rounded = (len + 4095) & ~(size_t)4095;
    if (rounded < 4096) rounded = 4096;
    void *p = mmap(NULL, rounded, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    if (p == MAP_FAILED) {
        pthread_mutex_unlock(&ion_lock);
        return -ENOMEM;
    }
    int sfd = open("/dev/zero", O_RDWR | O_CLOEXEC);
    struct buf *b = &bufs[h - 1];
    b->used = 1;
    b->ptr = p;
    b->size = rounded ? rounded : align;
    b->share_fd = sfd;
    *handle = h;
    pthread_mutex_unlock(&ion_lock);
    return 0;
}

EXPORT int ion_alloc_fd(int fd, size_t len, size_t align, unsigned int heap_mask, unsigned int flags, int *handle_fd) {
    int h = 0;
    int r = ion_alloc(fd, len, align, heap_mask, flags, &h);
    if (r) return r;
    struct buf *b = lookup(h);
    *handle_fd = b ? b->share_fd : -1;
    return 0;
}

EXPORT int ion_free(int fd, int handle) {
    (void)fd;
    pthread_mutex_lock(&ion_lock);
    struct buf *b = lookup(handle);
    if (!b) {
        pthread_mutex_unlock(&ion_lock);
        return -EINVAL;
    }
    /* duss_hal_mem_free unmaps the address ion_map handed out; just retire
     * the slot here so the next allocation gets fresh memory. */
    if (b->share_fd >= 0) close(b->share_fd);
    memset(b, 0, sizeof(*b));
    b->share_fd = -1;
    pthread_mutex_unlock(&ion_lock);
    return 0;
}

EXPORT int ion_share(int fd, int handle, int *share_fd) {
    (void)fd;
    pthread_mutex_lock(&ion_lock);
    struct buf *b = lookup(handle);
    if (!b || !share_fd) {
        pthread_mutex_unlock(&ion_lock);
        return -EINVAL;
    }
    int d = fcntl(b->share_fd, F_DUPFD_CLOEXEC, 0);
    if (d < 0) {
        pthread_mutex_unlock(&ion_lock);
        return -errno;
    }
    if (d < (int)(sizeof(share_buf) / sizeof(share_buf[0]))) share_buf[d] = (int)(b - bufs) + 1;
    *share_fd = d;
    pthread_mutex_unlock(&ion_lock);
    return 0;
}

EXPORT int ion_import(int fd, int share_fd, int *handle) {
    (void)fd;
    pthread_mutex_lock(&ion_lock);
    struct buf *b = find_share(share_fd);
    if (!b) {
        pthread_mutex_unlock(&ion_lock);
        return -EINVAL;
    }
    int i = (int)(b - bufs) + 1;
    if (handle) *handle = i;
    pthread_mutex_unlock(&ion_lock);
    return 0;
}

EXPORT int ion_map(int fd, int handle, size_t length, int prot, int flags, off_t offset, void **ptr, int *map_fd) {
    (void)fd;
    (void)prot;
    (void)flags;
    pthread_mutex_lock(&ion_lock);
    struct buf *b = lookup(handle);
    if (!b || !ptr) {
        pthread_mutex_unlock(&ion_lock);
        return -EINVAL;
    }
    if (offset < 0 || (size_t)offset > b->size) {
        pthread_mutex_unlock(&ion_lock);
        return -EINVAL;
    }
    if (length == 0 || (size_t)offset + length > b->size) length = b->size - (size_t)offset;
    *ptr = (char *)b->ptr + offset;
    if (map_fd) *map_fd = fcntl(b->share_fd, F_DUPFD_CLOEXEC, 0);
    pthread_mutex_unlock(&ion_lock);
    return 0;
}

EXPORT int ion_map_fixed(int fd, int handle, void *addr, size_t length, int prot, int flags, off_t offset, void **ptr, int *map_fd) {
    (void)addr;
    (void)prot;
    (void)flags;
    return ion_map(fd, handle, length, 0, 0, offset, ptr, map_fd);
}

EXPORT int ion_sync_fd(int fd, int handle_fd) {
    (void)fd;
    (void)handle_fd;
    return 0;
}
EXPORT int ion_query_heap_cnt(int fd, int *cnt) {
    (void)fd;
    if (cnt) *cnt = 1;
    return 0;
}
EXPORT int ion_query_get_heaps(int fd, int cnt, void *buf) {
    (void)fd;
    (void)cnt;
    (void)buf;
    return 0;
}

/* DJI's ioctl wrappers in libduml_hal; keyed by the share fd ion_share gave. */
EXPORT int ion_custom_export_share_handle(int fd, int share_fd, uint64_t *out) {
    (void)fd;
    if (out) *out = (uint64_t)(unsigned)share_fd;
    return 0;
}
EXPORT int ion_custom_get_phys_addr(int fd, int share_fd, uint64_t *phys, uint64_t *len) {
    (void)fd;
    pthread_mutex_lock(&ion_lock);
    struct buf *b = find_share(share_fd);
    if (!b) {
        pthread_mutex_unlock(&ion_lock);
        return -ENOENT;
    }
    if (phys) *phys = (uint64_t)b->ptr;
    if (len) *len = b->size;
    pthread_mutex_unlock(&ion_lock);
    return 0;
}
EXPORT int ion_custom_import_share_handle(int fd, uint64_t share, int *handle) {
    (void)fd;
    (void)share;
    if (handle) *handle = 0;
    return 0;
}
EXPORT int ion_custom_sync(int fd, int share_fd) {
    (void)fd;
    (void)share_fd;
    return 0;
}
EXPORT int ion_custom_query_heap_status(int fd, void *a, void *b) {
    (void)fd;
    (void)a;
    (void)b;
    return 0;
}
EXPORT int ion_custom_request_dma_channel(int fd, void *a) {
    (void)fd;
    (void)a;
    return 0;
}
EXPORT int ion_custom_dma_submit(int fd, void *a) {
    (void)fd;
    (void)a;
    return 0;
}
EXPORT int ion_custom_dma_issue(int fd, void *a) {
    (void)fd;
    (void)a;
    return 0;
}
EXPORT int ion_custom_dma_terminate(int fd, void *a) {
    (void)fd;
    (void)a;
    return 0;
}
EXPORT int ion_custom_release_dma_channel(int fd, void *a) {
    (void)fd;
    (void)a;
    return 0;
}
EXPORT int ion_custom_dma_bounce_submit(int fd, void *a) {
    (void)fd;
    (void)a;
    return 0;
}

/* Helpers for the display shim and the emulator's inspection. */
EXPORT int tgemu_ion_find(uint64_t addr, uint64_t *base, uint64_t *size) {
    pthread_mutex_lock(&ion_lock);
    for (int i = 0; i < MAXBUF; i++) {
        if (!bufs[i].used) continue;
        uint64_t p = (uint64_t)bufs[i].ptr;
        if (addr >= p && addr < p + bufs[i].size) {
            if (base) *base = p;
            if (size) *size = bufs[i].size;
            pthread_mutex_unlock(&ion_lock);
            return i + 1;
        }
    }
    pthread_mutex_unlock(&ion_lock);
    return 0;
}
EXPORT int tgemu_ion_get(int idx, uint64_t *base, uint64_t *size) {
    pthread_mutex_lock(&ion_lock);
    int ok = idx >= 0 && idx < MAXBUF && bufs[idx].used;
    if (ok) {
        if (base) *base = (uint64_t)bufs[idx].ptr;
        if (size) *size = bufs[idx].size;
    }
    pthread_mutex_unlock(&ion_lock);
    return ok;
}
