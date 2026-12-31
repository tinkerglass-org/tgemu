# SPDX-License-Identifier: AGPL-3.0-or-later
"""The stand-ins for DJI's display and decoder libraries (goggles/ui/hal.c, vcodec.c), called from here as a mod calls the real ones. One
program per process: `TGEMU_DISPLAY` has to name its folder (apps/display.py) before it loads them.
"""

import ctypes
import os
import queue
import struct
import time

from chain.paths import BUILD

LIBRARIES = BUILD / "native/system/lib64"
CYCLE = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_int8, ctypes.c_void_p, ctypes.c_void_p)
DONE = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)
ERROR = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32)
TIMING_2D, TIMING_3D = 0, 1901
NV12, BGRA = 2, 1


def now_us():
    return time.clock_gettime_ns(time.CLOCK_MONOTONIC) / 1e3


def load():
    hal = ctypes.CDLL(str(LIBRARIES / "libduml_hal.so"), mode=os.RTLD_NOW | os.RTLD_GLOBAL)
    hal.duss_hal_initialize(None)
    return hal


class Buffer:
    """A picture's descriptor with memory of the display's own."""

    def __init__(self, hal, w, h, stride, pts=0, form=NV12):
        self.w, self.h, self.stride, self.form = w, h, stride, form
        self.raw = ctypes.create_string_buffer(0x330)
        mem, va = ctypes.c_void_p(), ctypes.c_void_p()
        size = stride * h * 3 // 2 if form == NV12 else stride * h
        assert hal.duss_hal_mem_alloc(None, ctypes.byref(mem), size, 128, 0, 0) == 0
        assert hal.duss_hal_mem_map(mem, ctypes.byref(va)) == 0
        self.pixels = (ctypes.c_uint8 * size).from_address(va.value or 0)
        struct.pack_into("<Q", self.raw, 0x20, mem.value)
        struct.pack_into("<IIQIII", self.raw, 0x28, form, 0, pts, w, h, stride)
        struct.pack_into("<I", self.raw, 0x60, stride * h)
        self.at = ctypes.addressof(self.raw)

    def field(self, at):
        return struct.unpack_from("<I", self.raw, at)[0]

    @property
    def pts(self):
        return struct.unpack_from("<Q", self.raw, 0x30)[0]


class Plane:
    """One plane of one eye. `back` gets the time and address of each frame that comes back."""

    def __init__(self, hal, number=4, eye=0, order=0, alpha=255, x=0, y=0):
        self.hal, self.number = hal, number
        self.display = ctypes.c_void_p()
        self.back = queue.Queue()
        self._cycle = CYCLE(lambda _, __, frame, ___: self.back.put((now_us(), frame)) or 0)
        assert hal.duss_hal_display_open(None, ctypes.byref(self.display), eye) == 0
        which = ctypes.c_int8(number)
        assert hal.duss_hal_display_aquire_plane(self.display, 6, ctypes.byref(which)) == 0, f"plane {number} is taken"
        hal.duss_hal_display_register_frame_cycle_callback(self.display, number, self._cycle, None)
        blending = struct.pack("<BBBBIBBHIii", 1, alpha is not None, 0, 0, alpha or 0, 0, order, 0, 0, x, y)
        assert hal.duss_hal_display_plane_blending_set(self.display, number, blending) == 0

    def push(self, buffer):
        return self.hal.duss_hal_display_push_frame(self.display, self.number, ctypes.c_void_p(buffer.at))

    def crop(self, x, y, w, h):
        return self.hal.duss_hal_display_plane_crop_set(self.display, self.number, struct.pack("<Iiiii", 1, x, y, w, h))

    def timing(self, code):
        return self.hal.duss_hal_display_timing_set(self.display, struct.pack("<III", code, 0, 0))

    def wait_sync(self):
        return self.hal.duss_hal_display_wait_sync_signal(self.display)

    def release(self):
        return self.hal.duss_hal_display_release_plane(self.display, self.number)


class Decoder:
    """Streams in with `give`, pictures out of `got`: (us it took, its buffer). A buffer is the decoder's again after `take_back`."""

    def __init__(self, hal, codec=0, w=1920, h=1080, buffers=12, streams=8):
        self.hal = hal
        self.library = ctypes.CDLL(str(LIBRARIES / "libduml_vcodec.so"), mode=os.RTLD_NOW | os.RTLD_GLOBAL)
        self.got, self.free, self.errors = queue.Queue(), queue.Queue(), []
        self.given = {}
        self.pictures = {one.at: one for one in (Buffer(hal, w, (h + 15) // 16 * 16, 2048) for _ in range(buffers))}
        for one in self.pictures.values():
            struct.pack_into("<I", one.raw, 0x3C, h)
        self.streams = []
        for _ in range(streams):
            stream = ctypes.create_string_buffer(0x1C8)
            mem, va = ctypes.c_void_p(), ctypes.c_void_p()
            assert hal.duss_hal_mem_alloc(None, ctypes.byref(mem), 1 << 20, 128, 0, 0) == 0
            hal.duss_hal_mem_map(mem, ctypes.byref(va))
            struct.pack_into("<Q", stream, 0x20, mem.value)
            self.streams.append((stream, va.value))
            self.free.put(len(self.streams) - 1)
        number = {ctypes.addressof(stream): n for n, (stream, _) in enumerate(self.streams)}
        self._empty = DONE(lambda _, stream: self.free.put(number[stream]) or 0)
        self._begins = DONE(lambda *_: 0)
        self._full = DONE(self._came)
        self._error = ERROR(lambda _, __, event: self.errors.append(event) or 0)
        calls = [ctypes.cast(one, ctypes.c_void_p).value for one in (self._empty, self._begins, self._full, self._error)]
        opening = struct.pack("<II4Q4Q8x", codec, 1, *calls, 0, 0, 0, 0)
        self.handle = ctypes.c_void_p()
        assert hal.duss_hal_device_open(b"/dev/vdec0", opening, ctypes.byref(self.handle)) == 0
        assert hal.duss_hal_device_start(self.handle, struct.pack("<32xI16x", 256)) == 0
        for one in self.pictures.values():
            self.take_back(one)

    def _came(self, _, picture):
        one = self.pictures[picture]
        self.got.put((now_us() - self.given[one.pts], one))
        return 0

    def give(self, data, pts):
        number = self.free.get(timeout=5)
        stream, va = self.streams[number]
        ctypes.memmove(va, data, len(data))
        struct.pack_into("<I", stream, 0x40, len(data))
        struct.pack_into("<Q", stream, 0x1C0, pts)
        self.given[pts] = now_us()
        request = struct.pack("<QQ", 0, ctypes.addressof(stream))
        assert self.library.duss_hal_vdec_decstrm(self.handle, request) == 0

    def take_back(self, picture):
        assert self.library.duss_hal_vdec_decstrm(self.handle, struct.pack("<QQ", picture.at, 0)) == 0

    def stop(self):
        self.hal.duss_hal_device_stop(self.handle, None)
