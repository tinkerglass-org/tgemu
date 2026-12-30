/* SPDX-License-Identifier: AGPL-3.0-or-later */
/* The buttons: takes what vm/machine.py writes into the shared memory and gives it to the input device that has it on the goggles.
 * Their kernel makes gpio_keys, so this program does it here; DJI's UI makes the others itself. */
#include <fcntl.h>
#include <linux/input.h>
#include <linux/uinput.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <unistd.h>

#define AT   (8 << 20) /* in the shared memory, behind the picture */
#define ROWS 256

struct row {
    uint32_t type, code;
    int32_t value;
    uint32_t unused;
};
struct keys {
    uint32_t written, unused[3];
    struct row rows[ROWS];
};

static int own(void) {
    struct uinput_setup about = { .id = { .bustype = BUS_HOST }, .name = "gpio_keys" };
    const int fd = open("/dev/uinput", O_WRONLY | O_CLOEXEC);
    if (fd < 0) return -1;
    ioctl(fd, UI_SET_EVBIT, EV_KEY);
    ioctl(fd, UI_SET_KEYBIT, KEY_BACK);
    ioctl(fd, UI_SET_KEYBIT, KEY_ENTER);
    if (ioctl(fd, UI_DEV_SETUP, &about) || ioctl(fd, UI_DEV_CREATE)) {
        close(fd);
        return -1;
    }
    return fd;
}

static int named(const char *want) {
    for (int i = 0; i < 16; i++) {
        char path[32], name[80] = "";
        snprintf(path, sizeof path, "/dev/input/event%d", i);
        const int fd = open(path, O_WRONLY | O_CLOEXEC);
        if (fd < 0) continue;
        if (ioctl(fd, EVIOCGNAME(sizeof name - 1), name) > 0 && !strcmp(name, want)) return fd;
        close(fd);
    }
    return -1;
}

/* To the device with this name: it goes with a UI that ends, and the next UI makes a new one. */
static ssize_t give(int *to, const char *name, const struct input_event *out, size_t size) {
    for (int again = 0; again < 2; again++) {
        if (*to < 0) *to = named(name);
        if (*to < 0) break;
        const ssize_t done = write(*to, out, size);
        if (done >= 0) return done;
        close(*to);
        *to = -1;
    }
    return -1;
}

int main(void) {
    const int gpio = own();
    int stick = -1, touch = -1;
    if (gpio < 0) perror("gpio_keys");
    const int fd = open("/tmp/frame", O_RDWR | O_CLOEXEC);
    volatile struct keys *keys = mmap(NULL, sizeof *keys, PROT_READ, MAP_SHARED, fd, AT);
    if (fd < 0 || keys == MAP_FAILED) {
        perror("/tmp/frame");
        return 1;
    }
    for (uint32_t seen = keys->written;; usleep(10000)) {
        for (const uint32_t end = keys->written; seen != end; seen++) {
            __sync_synchronize();
            const volatile struct row *from = &keys->rows[seen % ROWS];
            const struct row row = { .type = from->type, .code = from->code, .value = from->value };
            struct input_event out[2] = { { .type = (uint16_t)row.type, .code = (uint16_t)row.code, .value = row.value } };
            ssize_t done;
            if (row.type != EV_KEY) done = give(&touch, "ext_touch", out, sizeof *out);
            else if (row.code != KEY_BACK && row.code != KEY_ENTER) done = give(&stick, "omc_keys", out, sizeof out);
            else done = write(gpio, out, sizeof out);
            if (done < 0) perror("a key");
        }
    }
}
