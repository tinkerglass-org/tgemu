# SPDX-License-Identifier: AGPL-3.0-or-later
"""The page of the goggles: their screen live, their buttons, their state and log, and the platform's web app beside it on the same
address.
"""

import http.server
import json
import pathlib
import threading
import time
import urllib.parse
from typing import Any

from chain.page import TYPES, free_port
from goggles import run, sound
from goggles.build import RIG
from goggles.seen import Failed

WEB = pathlib.Path(__file__).parent.parent / "web"
MORE = {
    ".json": "application/json",
    ".webmanifest": "application/manifest+json",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".zip": "application/zip",
    ".wasm": "application/wasm",
    ".ico": "image/x-icon",
    ".webp": "image/webp",
    ".txt": "text/plain",
    ".mjs": "text/javascript",
    ".woff": "font/woff",
}
KEEP_LINES = 400


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    life: Any = None

    def log_message(self, format, *args):
        pass

    def reply(self, code, body=b"", kind="text/plain", **more):
        self.send_response(code)
        for name, value in ({"Content-Type": kind, "Content-Length": len(body), "Cache-Control": "no-store"} | more).items():
            self.send_header(name.replace("_", "-"), str(value))
        self.end_headers()
        self.wfile.write(body)

    def stream(self, kind):
        self.close_connection = True
        self.send_response(200)
        for name, value in (("Content-Type", kind), ("Cache-Control", "no-store"), ("Connection", "close")):
            self.send_header(name, value)
        self.end_headers()

    def do_GET(self):
        path = urllib.parse.unquote(urllib.parse.urlsplit(self.path).path)
        try:
            if path == "/screen":
                return self.screen()
            if path == "/state":
                return self.state()
            if path == "/sound.wav":
                return self.reply(200, sound.wav(sound.notes(self.life.machine.read("/dev/buzzer")), last=20), "audio/wav")
            if path.startswith("/usb/"):
                from goggles import usb

                return usb.get(self, path)
            return self.file(path)
        except (BrokenPipeError, ConnectionResetError):
            return None

    def file(self, path):
        """The page's own files at the top; else those of the platform's web app, whose folder is the site's root."""
        own = WEB / ("goggles.html" if path == "/" else path[1:])
        if own.parent == WEB and own.suffix in TYPES and own.exists():
            return self.reply(200, own.read_bytes(), TYPES[own.suffix])
        site = RIG / "site"
        file = (site / path[1:]).resolve()
        if file.is_dir():
            file /= "index.html"
        if site not in file.parents or not file.exists():
            return self.reply(404)
        body = file.read_bytes()
        if file.suffix == ".html":
            body = body.replace(b"<head>", b'<head><script src="/usb.js"></script>', 1)
        return self.reply(200, body, {**TYPES, **MORE}.get(file.suffix, "application/octet-stream"))

    def screen(self):
        self.stream("multipart/x-mixed-replace; boundary=frame")
        last = 0
        for jpeg in self.life.machine.pictures():
            # A browser shows a part only once the next one begins: the same picture twice when nothing follows.
            if jpeg:
                self.part(jpeg)
                last, held = time.monotonic(), jpeg
            elif last and time.monotonic() - last > 0.05:
                self.part(held)
                last = 0
            else:
                time.sleep(0.012)

    def part(self, jpeg):
        self.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: %d\r\n\r\n%s\r\n" % (len(jpeg), jpeg))

    def state(self):
        self.stream("text/event-stream")
        had, log = None, []
        while True:
            now = run.state(self.life)
            lines = self.life.machine.log().splitlines()[-KEEP_LINES:]
            if now != had or lines != log:
                fresh = lines if not log or log[-1] not in lines else lines[lines.index(log[-1]) + 1 :]
                self.wfile.write(b"data: %s\n\n" % run.dumps({**now, "log": fresh}))
                had, log = now, lines
            else:
                self.wfile.write(b": \n\n")
            time.sleep(0.25)

    def do_POST(self):
        origin = self.headers.get("Origin", "")
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        if origin.partition("//")[2] != self.headers.get("Host"):
            return self.reply(403)
        if self.path.startswith("/usb/"):
            from goggles import usb

            return usb.post(self, self.path, body)
        if self.path != "/do":
            return self.reply(404)
        ask = json.loads(body)
        try:
            if "key" in ask:
                self.life.machine.key(ask["key"], ask.get("down"))
            elif "power" in ask:
                self.life.power(ask["power"])
            elif "tg" in ask and ask["tg"] in ("start", "stop", "rollback"):
                self.life.tg(ask["tg"])
            elif "boot" in ask:
                self.life.tg("boot", "on" if ask["boot"] else "off")
            elif {"head", "flight", "wear"} & set(ask) & set(self.life.machine.can) and self.life.machine.on():
                self.life.machine.ask(**ask)
        except (OSError, Failed) as error:
            return self.reply(409, str(error).encode())
        return self.reply(200, b"ok")


def serve(life, port):
    port = free_port(port)
    Handler.life = life
    server = http.server.ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.daemon_threads = True
    print(f"http://127.0.0.1:{port}/", flush=True)
    (life.machine.folder / "port").write_text(str(port))
    try:
        server.serve_forever()
    finally:
        threading.Thread(target=server.shutdown, daemon=True).start()
