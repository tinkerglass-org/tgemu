# SPDX-License-Identifier: AGPL-3.0-or-later
"""TinkerGlass's Network on this PC, from its core or as the mod it was: its own network program, and the mod's portal, in a chroot with the
goggles' paths, inside network namespaces. Pairs of veth interfaces stand for the Wi-Fi card, stand-ins only for hostapd and
wpa_supplicant; the clients are real ones (busybox udhcpc, curl). Needs a process namespace of its own, for the /proc of the chroot:
tests/test_apps_network.py makes one.
"""

import contextlib
import os
import pathlib
import shutil
import signal
import subprocess
import sys
import time

from apps.common import PROGRAMS
from chain.paths import BIN, BUILD, PLATFORM, ROOT
from setup.mods import network_in_core

STAND_INS = BUILD / "native/system"
CORE = network_in_core(PLATFORM)
CURRENT = "vendor/tinkerglass/current"
BIN_FOLDERS = (
    (f"{CURRENT}/core/bin", f"{CURRENT}/mods/network/bin") if CORE else (f"{CURRENT}/mods/network/bin",)
)  # other mods know the last
SYSTEM_NAMES = ("hostapd", "hostapd_cli", "wpa_supplicant", "wpa_cli", "getprop", "iw")


def outside():
    return os.environ.get("APPS_NETWORK_INNER") != "1"


def in_own_root(file):
    """Runs a test again, as root of namespaces of its own: the chroot needs one of processes for its /proc. Its exit code."""
    env = {**os.environ, "APPS_NETWORK_INNER": "1", "PYTHONPATH": str(ROOT)}
    line = f"ip link set lo up; exec {sys.executable} {pathlib.Path(file).resolve()}"
    return subprocess.run(["unshare", "-Urmpnf", "--mount-proc", "sh", "-c", line], env=env, check=False).returncode


def run(cmd, check=True, input=None, timeout=30, env=None):
    return subprocess.run(cmd, input=input, capture_output=True, text=True, timeout=timeout, check=check, env=env)


class Netroot:
    def __init__(self, root):
        self.root = pathlib.Path(root)
        shutil.rmtree(self.root, ignore_errors=True)
        self.root.mkdir(parents=True)
        self._setup_mounts()
        self._install()

    def _setup_mounts(self):
        r = self.root
        for d in (
            "usr",
            "dev",
            "proc",
            "etc",
            "tmp",
            "config",
            "system/bin",
            "system/xbin",
            "vendor/tinkerglass/current/mods/network/bin",
            "vendor/tinkerglass/current/mods/network/assets",
            "vendor/tinkerglass/current/core/bin",
            "vendor/firmware",
            "data/misc/wifi",
            "data/tinkerglass/run",
            "data/tinkerglass/run/network",
            "data/tinkerglass/data/network",
            "data/tinkerglass/config",
            "data/tinkerglass/state",
            "sys/class/net/wlan0/phy80211",
            "sys/class/net/lo",
            "sys/module/sprdwl_ng",
            "sys/module/cfg80211",
            "blackbox/system",
        ):
            (r / d).mkdir(parents=True, exist_ok=True)
        for name, target in (("lib", "usr/lib"), ("lib64", "usr/lib64"), ("bin", "usr/bin"), ("sbin", "usr/sbin")):
            path = r / name
            if path.exists() or path.is_symlink():
                path.unlink()
            path.symlink_to(target)
        run(["mount", "--rbind", "/usr", str(r / "usr")])
        run(["mount", "-t", "proc", "proc", str(r / "proc")])
        for name in ("null", "zero", "urandom", "random"):
            target = r / "dev" / name
            if not target.exists():
                target.touch()
            with contextlib.suppress(Exception):
                run(["mount", "--bind", f"/dev/{name}", str(target)])
        for name in ("passwd", "group", "nsswitch.conf", "services", "protocols"):
            src = pathlib.Path("/etc") / name
            if src.exists():
                shutil.copy(src, r / "etc" / name)
        (r / "etc/passwd").write_text("root:x:0:0:root:/root:/bin/sh\n")
        (r / "etc/group").write_text("root:x:0:\n")
        (r / "etc/resolv.conf").write_text("")
        (r / "etc/ld.so.preload").write_text("/nochown.so\n")
        (r / "tmp").chmod(0o1777)
        (r / "sys/class/net/wlan0/address").write_text("02:00:00:00:ab:12\n")
        (r / "sys/class/net/lo/address").write_text("00:00:00:00:00:00\n")
        (r / "data/misc/wifi/wifi_board_config.ini").write_text("dji\n")
        (r / "vendor/firmware/wifi_board_ww.ini").write_text("world\n")

    def _install(self):
        r = self.root
        for folder in BIN_FOLDERS:
            shutil.copy2(PROGRAMS / "network", r / folder / "network")
        if not CORE:
            shutil.copy2(PROGRAMS / "network_portal", r / BIN_FOLDERS[0] / "network_portal")
            for src in (PLATFORM / "mods/network/assets").iterdir():
                if src.is_file():
                    shutil.copy2(src, r / CURRENT / "mods/network/assets" / src.name)
        for name in SYSTEM_NAMES:
            shutil.copy2(BIN / "wifi_card", r / "system/bin" / name)
        for name, target in (("ip", "/usr/sbin/ip"), ("busybox", "/usr/bin/busybox")):
            link = r / ("system/xbin/busybox" if name == "busybox" else f"system/bin/{name}")
            if link.is_symlink() or link.exists():
                link.unlink()
            link.symlink_to(target)
        shutil.copy2(PROGRAMS / "dnsmasq_wrap", r / "system/bin/dnsmasq")
        shutil.copy2(PROGRAMS / "hub_clock", r / "vendor/tinkerglass/current/core/bin/tinkerglass_hub")
        shutil.copy2(STAND_INS / "lib64/libnochown.so", r / "nochown.so")
        (r / "clock").write_text("1700000000 120\n")

    def env(self, extra=None):
        e = {
            "PATH": "/usr/bin:/usr/sbin:/bin:/sbin:/system/bin:/system/xbin",
            "HOME": "/tmp",
            "TG_RUN_ROOT": "/data/tinkerglass/run",
            "TG_RUN_DIR": "/data/tinkerglass/run/network",
            "TG_CONFIG_FILE": "/config/network.conf",
            "TG_LAUNCHED_BY": "menu",
            "ASAN_OPTIONS": "detect_leaks=0:abort_on_error=0",
            "UBSAN_OPTIONS": "print_stacktrace=1",
        }
        if extra:
            e.update(extra)
        return e

    def chroot(self, args, timeout=60, extra_env=None, preload=True):
        """Run a command in the chroot, output to files (daemons must not hold our pipes)."""
        out = self.root / "cmd.out"
        err = self.root / "cmd.err"
        with open(out, "wb") as fo, open(err, "wb") as fe:
            cmd = [str(shutil.which("chroot")), str(self.root), *args]
            if preload:
                cmd[2:2] = ["/usr/bin/env", "LD_PRELOAD=/nochown.so"]
            p = subprocess.run(cmd, env=self.env(extra_env), stdout=fo, stderr=fe, timeout=timeout, check=False)
        return p.returncode, out.read_text(errors="replace"), err.read_text(errors="replace")

    def network(self, *args, timeout=90, extra_env=None, folder=BIN_FOLDERS[0]):
        return self.chroot([f"/{folder}/network", *args], timeout=timeout, extra_env=extra_env)

    def write_conf(self, text):
        (self.root / "config/network.conf").write_text(text)

    def state(self):
        path = self.root / "data/tinkerglass/run/network/network.state"
        if not path.exists():
            return {}
        d = {}
        for line in path.read_text().splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                d[k] = v
        return d

    def log(self):
        p = self.root / "data/tinkerglass/run/network/network.log"
        return p.read_text(errors="replace") if p.exists() else ""

    def run_file(self, name):
        return self.root / "data/tinkerglass/run/network" / name

    def procs(self, names=None):
        """Live (not zombie) processes in this pid namespace with comm in names (None: all comm names)."""
        names = set(names or ())
        out = []
        for entry in pathlib.Path("/proc").iterdir():
            if not entry.name.isdigit():
                continue
            pid = int(entry.name)
            try:
                stat = (entry / "stat").read_text()
                comm = stat[stat.index("(") + 1 : stat.rindex(")")]
                state = stat.rsplit(")", 1)[1].split()[0]
            except (OSError, ValueError, IndexError):
                continue
            if state in ("Z", "X") or pid == os.getpid():
                continue
            if names and comm not in names:
                continue
            out.append((pid, comm))
        return out

    def chroot_procs(self):
        """Live processes whose command line is one of the chroot's goggles programs or stand-ins."""
        out = []
        for pid, comm in self.procs():
            try:
                cmd = pathlib.Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace").strip()
            except OSError:
                continue
            ours = comm in ("network", "hostapd", "wpa_supplicant", "network_portal", "network_portal_", "network_mdns")
            if comm == "dnsmasq" and ("/system/bin/dnsmasq" in cmd or "/data/tinkerglass" in cmd):
                ours = True
            if ours:
                out.append({"pid": pid, "comm": comm, "cmd": cmd[:140]})
        return out

    def close(self, network_down=True):
        if network_down:
            with contextlib.suppress(Exception):
                self.network("down", timeout=10)
        self.kill_all()
        for p in ("proc", "dev/null", "dev/zero", "dev/urandom", "dev/random", "usr"):
            path = self.root / p
            with contextlib.suppress(Exception):
                subprocess.run(["umount", "-l", str(path)], capture_output=True)

    def kill_all(
        self,
        names=("network", "hostapd", "dnsmasq", "wpa_supplicant", "network_portal", "network_mdns", "network_portal_", "fixture", "sleep"),
    ):
        for pid, _comm in self.procs(names):
            with contextlib.suppress(OSError):
                os.kill(pid, signal.SIGKILL)


class Helper:
    """A process in a fresh network namespace to act as a client or router."""

    def __init__(self):
        self.proc = subprocess.Popen(["unshare", "-n", "sleep", "3600"])
        ours = os.readlink("/proc/self/ns/net")
        for _ in range(100):
            with contextlib.suppress(OSError):
                if os.readlink(f"/proc/{self.proc.pid}/ns/net") != ours:
                    break
            time.sleep(0.02)
        self.pid = self.proc.pid

    def cmd(self, *args, check=True, timeout=20, background=False, env=None):
        full = ["nsenter", "-t", str(self.pid), "-n", *map(str, args)]
        if background:
            return subprocess.Popen(full, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
        return subprocess.run(full, capture_output=True, text=True, timeout=timeout, check=check, env=env)

    def link(self, ip, cidr, peer):
        run(["ip", "link", "set", peer, "netns", str(self.pid)])
        self.cmd("ip", "link", "set", "lo", "up")
        self.cmd("ip", "link", "set", "eth0", "name", "eth0")
        # the moved link name is whatever we gave it; rename is done by caller before or use name
        self.cmd("ip", "addr", "add", cidr, "dev", "eth0")
        self.cmd("ip", "link", "set", "eth0", "up")

    def stop(self):
        self.proc.kill()
        self.proc.wait()


def create_bridge_hotspot():
    """A bridge named wlan0 (the fake Wi-Fi card) with two veth ports into two client namespaces."""
    run(["ip", "link", "add", "wlan0", "type", "bridge"])
    run(["ip", "link", "set", "wlan0", "up"])
    helpers = []
    for name in ("c1", "c2"):
        peer = name + "p"
        run(["ip", "link", "add", peer, "type", "veth", "peer", "name", name])
        h = Helper()
        run(["ip", "link", "set", name, "master", "wlan0"])
        run(["ip", "link", "set", name, "up"])
        run(["ip", "link", "set", peer, "netns", str(h.pid)])
        h.cmd("ip", "link", "set", "lo", "up")
        h.cmd("ip", "link", "set", peer, "name", "eth0")
        h.cmd("ip", "link", "set", "eth0", "up")
        helpers.append(h)
    return helpers


def cleanup_links(names=("wlan0", "c1", "c2", "veth1", "veth0", "r1p")):
    for name in names:
        with contextlib.suppress(Exception):
            subprocess.run(["ip", "link", "del", "name", name], capture_output=True)


def dhcp_client(helper, script):
    """Run the real busybox udhcpc on eth0 in the client namespace with a tiny script; returns ip/wat."""
    script.write_text(
        "#!/bin/sh\n"
        'case "$1" in\n'
        "deconfig) ip addr flush dev $interface ;;\n"
        "bound|renew) ip addr flush dev $interface; ip addr add $ip/$mask dev $interface; "
        "ip route replace default via $router dev $interface;;\n"
        "esac\n"
    )
    script.chmod(0o755)
    r = helper.cmd("/usr/bin/busybox", "udhcpc", "-i", "eth0", "-n", "-q", "-t", "5", "-T", "2", "-s", str(script), check=False, timeout=20)
    return {"rc": r.returncode, "out": r.stdout + r.stderr}


def router_dnsmasq_conf(path, lease="12h"):
    return (
        f"interface=eth0\nbind-interfaces\nport=0\nuser=root\ndhcp-authoritative\nno-resolv\nno-hosts\n"
        f"dhcp-range=192.168.77.50,192.168.77.150,255.255.255.0,{lease}\n"
        f"dhcp-option=3,192.168.77.1\ndhcp-leasefile={path}\npid-file={path}.pid\n"
    )


def start_router_dnsmasq(router, conf_path, lease="12h"):
    conf = pathlib.Path(conf_path)
    conf.parent.mkdir(parents=True, exist_ok=True)
    conf.write_text(router_dnsmasq_conf(str(conf) + ".leases", lease))
    env = {**os.environ, "LD_PRELOAD": str(STAND_INS / "lib64/libnochown.so")}
    return router.cmd("/usr/sbin/dnsmasq", "-d", "-C", str(conf_path), background=True, env=env)


def stop_bg(p):
    if p is None:
        return
    if p.poll() is None:
        p.terminate()
        try:
            p.wait(timeout=2)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait()


def curl(helper, url, extra=(), timeout=5, host=None):
    args = ["curl", "-sS", "--max-time", str(timeout)]
    if host:
        args += ["-H", f"Host: {host}"]
    args += [*list(extra), url]
    r = helper.cmd(*args, check=False, timeout=timeout + 2)
    return {"rc": r.returncode, "out": r.stdout, "err": r.stderr}


LOOKUP = """
import socket, sys
server, name = sys.argv[1:]
asked = bytes((0, 7, 1, 0, 0, 1, 0, 0, 0, 0, 0, 0)) + b"".join(bytes((len(part),)) + part.encode() for part in name.split("."))
with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
    s.settimeout(1)
    s.sendto(asked + bytes((0, 0, 1, 0, 1)), (server, 53))
    said = s.recv(512)
print(socket.inet_ntoa(said[-4:]) if said[:2] == asked[:2] and said[6:8] == bytes((0, 1)) else said.hex())
"""


def lookup(helper, server, name):
    """The one address that the name server gives for the name."""
    r = helper.cmd(sys.executable, "-c", LOOKUP, server, name, check=False, timeout=5)
    return {"rc": r.returncode, "out": r.stdout.strip(), "err": r.stderr.strip()[-200:]}


def portal_headers(helper, url, path="", host=None):
    args = ["curl", "-sS", "-D", "-", "-o", "/dev/null", "--max-time", "5"]
    if host:
        args += ["-H", f"Host: {host}"]
    args.append(url)
    r = helper.cmd(*args, check=False, timeout=8)
    lines = r.stdout.splitlines()
    status = int(lines[0].split()[1]) if lines and lines[0].startswith("HTTP/") else None
    hdrs = {ln.split(":", 1)[0].lower(): ln.split(":", 1)[1].strip() for ln in lines[1:] if ":" in ln}
    return {"status": status, "headers": hdrs, "body": r.stdout[:200]}


def start_router_dhcp(router, lease, workroot, tag="router-dhcp"):
    log = workroot / f"{tag}.log"
    f = open(log, "wb")
    p = router.cmd("/usr/bin/python3", str(ROOT / "apps/dhcp_server.py"), str(lease), background=True)
    p._logfile = f
    time.sleep(0.25)
    return p


def join_topology(nr, workroot, lease=10, with_ntp=False):
    run(["ip", "link", "add", "wlan0", "type", "veth", "peer", "name", "r1p"])
    router = Helper()
    run(["ip", "link", "set", "r1p", "netns", str(router.pid)])
    router.cmd("ip", "link", "set", "lo", "up")
    router.cmd("ip", "link", "set", "r1p", "name", "eth0")
    router.cmd("ip", "link", "set", "eth0", "up")
    router.cmd("ip", "addr", "add", "192.168.77.1/24", "dev", "eth0")
    ntp = None
    if with_ntp:
        router.cmd("ip", "addr", "add", "162.159.200.123/32", "dev", "lo")
        ntp = router.cmd("/usr/bin/python3", str(ROOT / "apps/ntp_server.py"), "162.159.200.123", "123", background=True)
        time.sleep(0.3)
    dhcp = start_router_dhcp(router, lease, workroot, f"router-{nr.root.name}")
    return router, ntp, dhcp
