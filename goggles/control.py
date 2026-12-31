# SPDX-License-Identifier: AGPL-3.0-or-later
"""What can be done to goggles besides their buttons: a JSON object a line on a socket, {name: value}, answered with "ok" or with why not.
Which names there are is in goggles.json, `can`. Standard library only: the rig runs it on the system's Python."""

import json
import socket
import threading


def serve(path, does):
    """For ever. does: {name: what is called with the value}."""
    s = socket.socket(socket.AF_UNIX)
    s.bind(str(path))
    s.listen(16)
    while True:
        one, _ = s.accept()
        threading.Thread(target=answer, args=(one, does), daemon=True).start()


def answer(s, does):
    with s, s.makefile() as lines:
        for line in lines:
            said = "ok"
            try:
                for name, value in json.loads(line).items():
                    if name in does:
                        does[name](value)
            except (ValueError, TypeError, KeyError, OSError) as error:
                said = " ".join(str(error).split()) or type(error).__name__
            s.sendall(f"{said}\n".encode())
