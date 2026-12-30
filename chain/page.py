# SPDX-License-Identifier: AGPL-3.0-or-later
"""The page: what a live run's log says ten times a second, stored runs as a whole, and the switches passed on."""

import collections
import contextlib
import gzip
import http.server
import io
import json
import os
import pathlib
import queue
import socket
import sys
import threading
import time
import urllib.parse
from typing import Any

import numpy as np

from chain import analog_view as analog
from chain import panel, stored, trace
from chain.story import Story

WEB = pathlib.Path(__file__).parent.parent / "web"
TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript", ".css": "text/css", ".svg": "image/svg+xml", ".woff2": "font/woff2"}
STEP = 0.1
KEEP = 25.0  # seconds of frames and of path that a new page gets at once
PATH = 90.0
RADIO_W, RADIO_H = 480, 320


def radio_png(folder, had):
    """(counter, PNG) of the radio's screen (parts/edgetx/tgemu_radio.cpp), or None if it is still `had`."""
    try:
        data = (folder / "radio/screen").read_bytes()
    except OSError:
        return None
    counter = int.from_bytes(data[:4], "little")
    if counter in (0, had) or counter % 2 or len(data) != 4 + RADIO_W * RADIO_H * 2:
        return None
    from PIL import Image

    out = io.BytesIO()
    pixels = np.frombuffer(data, "<u2", offset=4).reshape(RADIO_H, RADIO_W)
    red, green, blue = pixels >> 11, pixels >> 5 & 63, pixels & 31
    Image.fromarray(np.dstack([red * 255 // 31, green * 255 // 63, blue * 255 // 31]).astype("uint8")).save(out, "PNG", compress_level=1)
    return counter, out.getvalue()


class Follower:
    """One reader of a live run's log for all open pages."""

    def __init__(self, folder):
        self.folder = folder
        self.pages, self.lock = [], threading.Lock()
        self.kept = {name: collections.deque() for name in ("frames", "path")}
        while not (folder / "run.json").exists() or not (folder / "log.jsonl").exists():
            time.sleep(0.05)
        self.config = json.loads((folder / "run.json").read_text())
        self.start = self.config["start"]
        self.chain, self.story = trace.Chain(self.config), Story()
        threading.Thread(target=self.follow, daemon=True).start()

    def lines(self):
        """What is new. A line that is only half written stays for the next time."""
        with open(self.folder / "log.jsonl") as log:
            rest = ""
            while True:
                *whole, rest = (rest + log.read()).split("\n")
                yield time.monotonic() - self.start, [json.loads(line) for line in whole]

    def follow(self):
        for now, due in self.lines():
            news = {name: [] for name in self.kept}
            for line in due:
                self.story.take(line)
                for kind, item in stored.frames_of(self.chain.take(line)):
                    news[kind].append(item)
            with self.lock:
                for name, items in self.kept.items():
                    items += news[name]
                    while items and items[0][0] < now - (PATH if name == "path" else KEEP):
                        items.popleft()
                news = {"now": round(now, 3), "state": self.chain.look(now), **news, "story": self.story.due()}
                for page in self.pages:
                    page.put(news)
            time.sleep(STEP)

    def join(self):
        page = queue.Queue()
        with self.lock:
            now = time.monotonic() - self.start
            page.put(
                {
                    "config": self.config,
                    "now": now,
                    **{name: list(items) for name, items in self.kept.items()},
                    "story": list(self.story.bins),
                    "state": self.chain.look(now),
                }
            )
            self.pages.append(page)
        return page

    def leave(self, page):
        with self.lock:
            self.pages.remove(page)


class Handler(http.server.BaseHTTPRequestHandler):
    """/ with no name after it is the live run; /?run=NAME a stored one, and &with=NAME another beside it (web/app.js)."""

    protocol_version = "HTTP/1.1"
    follower: Any = None  # of the live run, if there is one
    first: Any = None  # the stored run to show else
    seen: Any = None

    def log_message(self, format, *args):
        pass

    def reply(self, code, body=b"", kind="text/plain", keep=False, **more):
        self.send_response(code)
        more |= {"Content-Type": kind, "Content-Length": len(body), "Cache-Control": "max-age=3600" if keep else "no-store"}
        for name, value in more.items():
            self.send_header(name.replace("_", "-"), str(value))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        url = urllib.parse.urlsplit(self.path)
        asked = dict(urllib.parse.parse_qsl(url.query))
        if url.path in ("/events", "/picture", "/analog"):
            return (self.events if url.path == "/events" else self.picture)() if self.follower else self.reply(404)
        if url.path == "/" and not self.follower and "run" not in asked:
            return self.reply(302, Location=f"/?run={self.first}")
        if url.path in self.STORED:
            try:
                return self.STORED[url.path](self, asked)
            except ConnectionError:  # the browser went on to another picture
                return None
            except (OSError, KeyError, ValueError) as error:
                return self.reply(404, f"not there: {error}".encode())
        if url.path in ("/radio", "/goggles"):
            return self.screen(url.path) if self.follower else self.reply(404)
        file = WEB / ("index.html" if url.path == "/" else url.path[1:])
        if file.parent != WEB or file.suffix not in TYPES or not file.exists():
            return self.reply(404)
        return self.reply(200, file.read_bytes(), TYPES[file.suffix])

    def screen(self, which):
        """The radio's or the goggles' screen as a multipart stream. A stored run has none."""
        self.stream("multipart/x-mixed-replace; boundary=frame")
        folder, had, held, at = self.follower.folder, None, b"", 0.0
        goggles = None
        with contextlib.suppress(OSError):
            while True:
                if which == "/goggles":
                    if not goggles and self.goggles():
                        goggles = self.goggles().pictures()
                    got, kind = goggles and next(goggles), b"image/jpeg"
                    new, held = bool(got), got or held
                else:
                    got, kind = radio_png(folder, had), b"image/png"
                    new = bool(got)
                    had, held = got or (had, held)
                # A browser shows a part once the next one begins: the same one again when nothing follows
                if held and (new or (at and time.monotonic() - at > 0.1)):
                    self.wfile.write(b"--frame\r\nContent-Type: %s\r\nContent-Length: %d\r\n\r\n%s\r\n" % (kind, len(held), held))
                    at = time.monotonic() if new else 0.0
                time.sleep(0.04)

    def goggles(self):
        """The goggles of this run (goggles/seen.py), once they are there."""
        folder = self.follower.folder / "goggles"
        if not (folder / "goggles.json").exists():
            return None
        if not Handler.seen or Handler.seen.folder != folder or not Handler.seen.look().exists():
            from goggles.seen import Seen

            Handler.seen = Seen(folder)
        return Handler.seen

    def json(self, value):
        self.reply(200, gzip.compress(json.dumps(value, separators=(",", ":")).encode(), 3), "application/json", Content_Encoding="gzip")

    STORED = {
        "/runs": lambda self, _: self.json({"live": bool(self.follower), "runs": stored.last()}),
        "/stored": lambda self, asked: self.json(stored.whole(asked["run"])),
        "/again": lambda self, asked: self.reply(200, stored.again.draw(asked["run"], int(asked["n"])), "image/jpeg", keep=True),
    }

    def stream(self, kind):
        self.close_connection = True
        self.send_response(200)
        for name, value in (("Content-Type", kind), ("Cache-Control", "no-store"), ("Connection", "close")):
            self.send_header(name, value)
        self.end_headers()

    def events(self):
        self.stream("text/event-stream")
        page = self.follower.join()
        try:
            while True:
                self.wfile.write(f"data: {json.dumps(page.get(), separators=(',', ':'))}\n\n".encode())
        except OSError:
            pass
        finally:
            self.follower.leave(page)

    def picture(self):
        """The camera's pictures with what the goggles lay over them, as long as somebody reads."""
        self.stream("application/octet-stream")
        try:
            for piece in (analog if self.path == "/analog" else panel).pictures(self.follower.folder):
                self.wfile.write(piece)
        except OSError:
            pass

    def do_POST(self):
        origin = self.headers.get("Origin", "")
        if self.path != "/control" or origin.partition("//")[2] != self.headers.get("Host"):
            self.close_connection = True
            return self.reply(403)
        line = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if not self.follower:
            return self.reply(410, b"a stored run has no switches")
        if "key" in line:
            if goggles := self.goggles():
                goggles.key(line["key"], line["down"])
            return self.reply(200, b"ok\n")
        try:
            with socket.socket(socket.AF_UNIX) as s:
                s.settimeout(3)
                s.connect(str(self.follower.folder / "ctl.sock"))
                s.sendall(json.dumps(line).encode() + b"\n")
                answer = s.recv(500)
        except OSError:
            return self.reply(410, b"the run has ended")
        return self.reply(200 if answer == b"ok\n" else 400, answer)


def free_port(port):
    """The first one from `port` on that nobody listens on."""
    for wanted in range(port, port + 40):
        with socket.socket() as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind(("127.0.0.1", wanted))
                return wanted
            except OSError:
                continue
    raise SystemExit(f"no free port from {port} on")


def serve(folder, port, with_run):
    port = free_port(port)
    if with_run:  # the run holds the other end: when it is gone, so is the page
        threading.Thread(target=lambda: (sys.stdin.read(), os._exit(0)), daemon=True).start()
        (folder / "port").write_text(str(port))
    print(f"http://127.0.0.1:{port}/", flush=True)
    Handler.first = folder.name
    if with_run:
        Handler.follower = Follower(folder)
    server = http.server.ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.daemon_threads = True
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        return 0
