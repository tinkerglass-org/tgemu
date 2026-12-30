# SPDX-License-Identifier: AGPL-3.0-or-later
"""A program that a part starts, and that dies with it, however the part ends."""

import ctypes
import signal
import subprocess

PR_SET_PDEATHSIG = 1
libc = ctypes.CDLL(None)


def start(program, **options):
    return subprocess.Popen(program, preexec_fn=lambda: libc.prctl(PR_SET_PDEATHSIG, signal.SIGKILL), **options)
