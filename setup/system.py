# SPDX-License-Identifier: AGPL-3.0-or-later
"""What the computer itself has to have: packages of its distribution, and namespaces that a normal user may make."""

import ctypes
import os
import pathlib
import shutil
import subprocess

# what to look for (a program, or a header of the C compiler): its package on Debian and Ubuntu, and on Fedora
NEEDED = {
    "python3": ("python3", "python3"),
    "certificates": ("ca-certificates", "ca-certificates"),
    "git": ("git", "git"),
    "cc": ("gcc", "gcc"),
    "make": ("make", "make"),
    "patch": ("patch", "patch"),
    "xz": ("xz-utils", "xz"),
    "stdio.h": ("libc6-dev", "glibc-devel"),
    "jpeglib.h": ("libjpeg-dev", "libjpeg-turbo-devel"),
    "clang": ("clang", "clang"),
    "ld.lld": ("lld", "lld"),
    "llvm-objcopy": ("llvm", "llvm"),
    "readelf": ("binutils", "binutils"),
    "bash": ("bash", "bash"),
    "busybox": ("busybox", "busybox"),
    "ip": ("iproute2", "iproute"),
    "tc": ("iproute2", "iproute-tc"),
    "nsenter": ("util-linux", "util-linux"),
    "dnsmasq": ("dnsmasq-base", "dnsmasq"),
    "curl": ("curl", "curl"),
}
FOR_BROWSER = {
    "libnss3": ("libnss3", "nss"),
    "libgbm": ("libgbm1", "mesa-libgbm"),
    "libasound": ("libasound2t64", "alsa-lib"),
    "libatk-bridge": ("libatk-bridge2.0-0t64", "at-spi2-atk"),
    "libxkbcommon": ("libxkbcommon0", "libxkbcommon"),
    "libXcomposite": ("libxcomposite1", "libXcomposite"),
    "libXdamage": ("libxdamage1", "libXdamage"),
    "libXrandr": ("libxrandr2", "libXrandr"),
    "libXfixes": ("libxfixes3", "libXfixes"),
    "fc-list": ("fontconfig", "fontconfig"),
    "a font": ("fonts-dejavu-core", "dejavu-sans-fonts"),  # without any, it ends at the first page with much text
}
FOR_DJI = {"bwrap": ("bubblewrap", "bubblewrap"), "ARM programs": ("qemu-user-static", "qemu-user-static-aarch64")}
FOR_VM = {"qemu-system-aarch64": ("qemu-system-arm", "qemu-system-aarch64"), "mke2fs": ("e2fsprogs", "e2fsprogs")}
ARM = pathlib.Path("/proc/sys/fs/binfmt_misc")
CLONE_NEWNS, CLONE_NEWUSER, CLONE_NEWNET = 0x20000, 0x10000000, 0x40000000
APPARMOR = pathlib.Path("/proc/sys/kernel/apparmor_restrict_unprivileged_userns")
NAMESPACES = """this user may not make namespaces, which every run needs for a network of its own, and the goggles for a root of theirs."""
NO_FUSE = """this user has no /dev/fuse, which the flash of the emulated goggles needs. In a container: --device /dev/fuse, as in
.devcontainer/devcontainer.json. Else: sudo modprobe fuse"""
SMALL_SHM = """/dev/shm is too small for the goggles' screens: 1 GB is enough. In a container: --shm-size=1g, as in
.devcontainer/devcontainer.json."""
HOW = {
    "ubuntu": "Ubuntu's AppArmor forbids it to unknown programs. Until the next start of the computer:\n"
    "    sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0\n"
    "For good: put that setting into /etc/sysctl.d/60-userns.conf. It lets every program make namespaces again, as other distributions do.",
    "container": "In a container: start it as .devcontainer/devcontainer.json does (seccomp, AppArmor and system paths unconfined).",
    "other": "The kernel has them switched off for normal users (user.max_user_namespaces, kernel.unprivileged_userns_clone).",
}


def program(what):
    """Its path; LLVM's may only be there with a version behind the name (llvm-objcopy-21)."""
    found = shutil.which(what) or shutil.which(what, path="/usr/sbin:/sbin")
    if not found and what.startswith("llvm-"):
        found = max(map(str, pathlib.Path("/usr/bin").glob(f"{what}-[0-9]*")), default=None)
    return found


def has(what):
    if what == "certificates":
        return any(pathlib.Path(p).exists() for p in ("/etc/ssl/certs/ca-certificates.crt", "/etc/pki/tls/certs/ca-bundle.crt"))
    if what == "ARM programs":
        return bool(arm())
    if not what.endswith(".h"):
        return bool(program(what))
    if not shutil.which("cc"):
        return False
    look = ["cc", "-fsyntax-only", "-include", "stdio.h", "-include", what, "-xc", "/dev/null"]
    return not subprocess.run(look, capture_output=True, check=False).returncode


def arm():
    """How the kernel starts ARM programs: (qemu, whether it is there in every root)."""
    for name in ("qemu-aarch64", "qemu-aarch64-static"):
        if (ARM / name).exists():
            said = dict(line.partition(" ")[::2] for line in (ARM / name).read_text().splitlines())
            return pathlib.Path(said["interpreter"]), "F" in said["flags:"]
    return None


def missing(needed):
    return [what for what in needed if not has(what)]


def family():
    """0: Debian's package names, 1: Fedora's."""
    try:
        text = pathlib.Path("/etc/os-release").read_text().lower()
    except OSError:
        return None
    words = {word for line in text.splitlines() if line.startswith(("id=", "id_like=")) for word in line.split("=")[1].strip('"').split()}
    return 0 if words & {"debian", "ubuntu"} else 1 if words & {"fedora", "rhel"} else None


def how_to_install(needed, kind=None):
    """The command for the packages that are missing. kind: as family() says, which is asked if there is none."""
    kind = family() if kind is None else kind
    if kind is None:
        return "install what has " + ", ".join(needed)
    everything = {**NEEDED, **FOR_BROWSER, **FOR_DJI, **FOR_VM}
    packages = " ".join(dict.fromkeys(everything[what][kind] for what in needed))
    return ("sudo apt install --no-install-recommends " if kind == 0 else "sudo dnf install ") + packages


def refused():
    """What this computer does not allow, though a run needs it, or None."""
    if why := namespaces():
        return why
    if not os.access("/dev/fuse", os.R_OK | os.W_OK):
        return NO_FUSE
    room = os.statvfs("/dev/shm")
    return SMALL_SHM if room.f_blocks * room.f_frsize < 1 << 30 else None


def namespaces():
    """Why this user cannot make them, or None. Tried in a child: Ubuntu lets one make them and then refuses all that they are for."""
    pid = os.fork()
    if not pid:
        libc = ctypes.CDLL(None, use_errno=True)
        try:
            os.unshare(CLONE_NEWUSER | CLONE_NEWNS | CLONE_NEWNET)
            pathlib.Path("/proc/self/setgroups").write_text("deny")
            refused = libc.mount(None, b"/", None, 16384 | 1 << 18, None) or libc.mount(b"tmpfs", b"/tmp", b"tmpfs", 0, None)
        except OSError:
            refused = True
        os._exit(bool(refused))
    if not os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]):
        return None
    inside = any(pathlib.Path(p).exists() for p in ("/.dockerenv", "/run/.containerenv"))
    restricted = APPARMOR.exists() and APPARMOR.read_text().strip() == "1"
    why = [HOW["container"]] * inside + [HOW["ubuntu"]] * restricted or [HOW["other"]]
    return "\n".join([NAMESPACES, *why])
