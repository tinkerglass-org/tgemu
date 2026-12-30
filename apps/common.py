# SPDX-License-Identifier: AGPL-3.0-or-later
"""Shared pieces for the apps tests on a PC: the real Screen Cast bridge over our clip driver, a wire
client, and a small clip to send."""

import contextlib
import json
import os
import pathlib
import shutil
import socket
import struct
import subprocess
import threading
import time
from typing import Any

from chain.paths import BIN, PLATFORM

PROGRAMS = BIN / "apps"
ASSET = PLATFORM / "mods/screencast/assets/viewer.html"

VERSION = 5
PIXFMT_H264 = 1


def wait_for(pred, timeout, interval=0.05):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(interval)
    return False


def free_port(host="127.0.0.1"):
    with socket.socket() as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind((host, 0))
        return s.getsockname()[1]


def small_clip(path, width=640, height=360, seconds=1, fps=30):
    """A tiny valid Annex-B H.264 clip."""
    path = pathlib.Path(path)
    if path.exists():
        return path
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError(f"no clip {path} and no ffmpeg to make one")
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"testsrc2=size={width}x{height}:rate={fps}",
            "-frames:v",
            str(seconds * fps),
            "-pix_fmt",
            "yuv420p",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-profile:v",
            "baseline",
            "-g",
            str(max(1, fps // 3)),
            "-bf",
            "0",
            "-x264-params",
            "repeat-headers=1",
            "-f",
            "h264",
            str(path),
        ],
        check=True,
    )
    return path


class Bridge:
    """The real screencast_bridge --serve on loopback (or another address in this namespace)."""

    def __init__(
        self,
        root,
        clip1,
        clip2,
        addr="127.0.0.1",
        iface="lo",
        period_us=22000,
        extra_env=None,
        stall_file=True,
        log_file=None,
    ):
        self.root = pathlib.Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.addr, self.iface = addr, iface
        self.port = free_port(addr)
        self.http = free_port(addr)
        self.clip1 = str(clip1)
        self.clip2 = str(clip2)
        self.pub_log = self.root / "pub.log"
        self.swap_file = self.root / "swap"
        self.stall_file = self.root / "stall"
        self.conf = self.root / "screencast.conf"
        self.ready = self.root / "ready"
        self.log = self.root / "bridge.log"
        self.network = self.root / "network.sh"
        self.proc = None
        self.conf.write_text(f"port={self.port}\ndiscovery=0\nhttp_port={self.http}\n")
        self.network.write_text(
            '#!/bin/sh\ncase "$1" in\n'
            " status) printf 'state=up\\ninterface=%s\\naddress=%s\\nlink=wifi\\nmode=hotspot\\npid=22\\nstart=33\\nportal=80\\n' "
            f"'{iface}' '{addr}'; echo configured=hotspot;;\n"
            " *) exit 1;;\nesac\n"
        )
        self.network.chmod(0o700)
        env = {
            **os.environ,
            "TG_CONFIG_FILE": str(self.conf),
            "TG_NETWORK_BIN": str(self.network),
            "TG_RUN_ROOT": str(self.root),
            "TG_RUN_DIR": str(self.root),
            "TG_LAUNCHED_BY": "menu",
            "TG_TEST_HTTP": "1",
            "TG_TEST_CLIP": self.clip1,
            "TG_TEST_CLIP2": self.clip2,
            "TG_TEST_CLIP2_FILE": str(self.swap_file),
            "TG_TEST_STALL_FILE": str(self.stall_file),
            "TG_TEST_CONTROL": "1",
            "TG_TEST_PERIOD_US": str(period_us),
            "TG_TEST_PUBLISH_LOG": str(self.pub_log),
            "TG_VIEWER_FILE": str(ASSET),
            "TG_TEST_MEMINFO": "/proc/meminfo",
        }
        if extra_env:
            env.update(extra_env)
        self.env = env

    def start(self, wait_timeout=8.0):
        for path in (self.ready, self.log, self.pub_log, self.swap_file, self.stall_file):
            path.unlink(missing_ok=True)
        self.stderr = open(self.root / "stderr.log", "wb")
        self.proc = subprocess.Popen(
            [str(PROGRAMS / "screencast_bridge"), "--serve"], env=self.env, stdout=self.stderr, stderr=self.stderr, cwd=str(self.root)
        )
        deadline = time.monotonic() + wait_timeout
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError(f"bridge exited {self.proc.returncode}: {self.log_text()}")
            if self.ready.exists():
                return self
            time.sleep(0.02)
        raise RuntimeError(f"bridge not ready: {self.log_text()}")

    def log_text(self):
        return self.log.read_text(errors="replace") if self.log.exists() else ""

    def status(self):
        p = self.root / "status"
        return p.read_text() if p.exists() else ""

    def stop(self, timeout=6.0):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        if getattr(self, "stderr", None):
            self.stderr.close()
        return self.proc.returncode if self.proc else None


def _is_key(data):
    """Annex-B access unit with an IDR slice (type 5)."""
    i = 0
    while i + 3 < len(data):
        if data[i : i + 3] == b"\x00\x00\x01":
            t = data[i + 3] & 31
            if t == 5:
                return True
            i += 3
        elif data[i : i + 4] == b"\x00\x00\x00\x01":
            t = data[i + 4] & 31
            if t == 5:
                return True
            i += 4
        else:
            i += 1
    return False


class WireViewer:
    """A TCP viewer speaking the Screen Cast wire protocol (bridge.h)."""

    def __init__(self, bridge, host=None, rcvbuf=None, slow=None, on_frame=None, nonce=7):
        self.bridge = bridge
        self.host = host or bridge.addr
        self.rcvbuf = rcvbuf
        self.slow = slow  # (bytes_per_read, seconds_between_reads)
        self.on_frame = on_frame
        self.nonce = nonce
        self.sock: Any = None
        self.thread = None
        self.stop_ev = threading.Event()
        self.lock = threading.Lock()
        self.state: Any = {
            "connected": False,
            "connect_t": None,
            "info": None,
            "info_ms": None,
            "first_frame_ms": None,
            "frames": 0,
            "bytes": 0,
            "keys": 0,
            "lost": 0,
            "max_seq": None,
            "last_seq": None,
            "stat": None,
            "stats": [],
            "dones": [],
            "closed_ms": None,
            "error": None,
        }
        self.buf = b""

    def start(self):
        self.sock = socket.socket()
        self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        if self.rcvbuf:
            self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, self.rcvbuf)
        self.sock.settimeout(5)
        self.sock.connect((self.host, self.bridge.port))
        self.t0 = time.monotonic()
        self.state["connect_t"] = self.t0
        self.state["connected"] = True
        self.send_helo()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()
        return self

    def send_helo(self):
        self.sock.sendall(struct.pack(">I", 24) + b"HELO" + struct.pack(">IIIII", VERSION, self.nonce, PIXFMT_H264, 0, 0))

    def send_quit(self):
        with contextlib.suppress(OSError):
            self.sock.sendall(struct.pack(">I", 4) + b"QUIT")

    def _run(self):
        try:
            while not self.stop_ev.is_set():
                if self.slow:
                    chunk = self.sock.recv(self.slow[0])
                    if not chunk:
                        break
                    time.sleep(self.slow[1])
                else:
                    chunk = self.sock.recv(65536)
                    if not chunk:
                        break
                self.buf += chunk
                self._parse()
        except (TimeoutError, OSError) as error:
            if not self.stop_ev.is_set():
                with self.lock:
                    self.state["error"] = str(error)
        finally:
            with self.lock:
                self.state["closed_ms"] = (time.monotonic() - self.t0) * 1000

    def _parse(self):
        while len(self.buf) >= 8:
            n = struct.unpack(">I", self.buf[:4])[0]
            if n < 4 or n > 16 * 1024 * 1024:
                raise OSError(f"bad record length {n}")
            if len(self.buf) < 4 + n:
                return
            tag = self.buf[4:8]
            body = self.buf[8 : 4 + n]
            self.buf = self.buf[4 + n :]
            now = time.monotonic()
            if tag == b"INFO":
                ver, _nonce, w, h, fps, pixfmt = struct.unpack(">IIIIII", body[:24])
                with self.lock:
                    self.state["info"] = {"version": ver, "w": w, "h": h, "fps": fps, "pixfmt": pixfmt}
                    self.state["info_ms"] = (now - self.t0) * 1000
            elif tag == b"FRAM":
                pts, seq = struct.unpack(">QI", body[:12])
                data = body[12:]
                with self.lock:
                    if self.state["first_frame_ms"] is None:
                        self.state["first_frame_ms"] = (now - self.t0) * 1000
                    if self.state["last_seq"] is not None:
                        gap = seq - self.state["last_seq"] - 1
                        if gap > 0:
                            self.state["lost"] += gap
                    self.state["last_seq"] = seq
                    self.state["max_seq"] = seq
                    self.state["frames"] += 1
                    self.state["bytes"] += len(data)
                    if _is_key(data):
                        self.state["keys"] += 1
                if self.on_frame:
                    self.on_frame(data, pts, seq)
            elif tag == b"STAT":
                vals = struct.unpack(">QIIIIIIIIIII", body[:52])
                with self.lock:
                    self.state["stat"] = vals
                    self.state["stats"].append(vals)
            elif tag == b"PONG":
                pass
            elif tag == b"DONE":
                with self.lock:
                    self.state["dones"].append(body.decode(errors="replace"))

    def wait_first(self, timeout=5.0):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            with self.lock:
                if self.state["first_frame_ms"] is not None or self.state["dones"]:
                    return True
            time.sleep(0.01)
        return False

    def snapshot(self):
        with self.lock:
            return json.loads(json.dumps(self.state))

    def stop(self, quit_first=False):
        self.stop_ev.set()
        if quit_first and self.sock:
            self.send_quit()
            time.sleep(0.05)
        if self.sock:
            with contextlib.suppress(OSError):
                self.sock.shutdown(socket.SHUT_RDWR)
            self.sock.close()
        if self.thread:
            self.thread.join(timeout=2)
        return self.snapshot()
