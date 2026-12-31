# SPDX-License-Identifier: AGPL-3.0-or-later
"""Fetches the sources at their commits and the tools by their checksums, each once."""

import base64
import hashlib
import os
import pathlib
import shutil
import subprocess
import tarfile
import urllib.request
import zipfile

from chain.paths import TOOLS, WORK
from setup.manifest import Missing, Source, tool


def git(folder, *words, **more):
    return subprocess.run(["git", "-C", folder, *words], check=True, **more)


def checkout(source):
    """The source's folder under the work folder, at its commit. Its commit alone is fetched, not the history."""
    done = source.folder / ".git/tgemu-fetched"
    if done.exists() and done.read_text() == source.commit:
        return source.folder
    print(f"fetching {source.name} {source.commit[:12]}", flush=True)
    if not (source.folder / ".git").exists():
        source.folder.mkdir(parents=True, exist_ok=True)
        git(source.folder, "init", "-q")
    try:
        git(source.folder, "fetch", "-q", "--depth", "1", source.path or source.url, source.commit)
    except subprocess.CalledProcessError:
        raise Missing(f"{source.name}: cannot fetch {source.commit} from {source.path or source.url}") from None
    git(source.folder, "-c", "advice.detachedHead=false", "checkout", "-q", "-f", "FETCH_HEAD")
    done.write_text(source.commit)
    return source.folder


def state(source):
    """What tells one state of a source from another: its commit, or the files of a checkout that is taken as it lies there."""
    if source.commit and source.path:  # it can be a branch of the user's, which moves
        ask = ["git", "-C", source.path, "rev-parse", "-q", "--verify", f"{source.commit}^{{commit}}"]
        return subprocess.run(ask, capture_output=True, text=True, check=False).stdout.strip() or source.commit
    if source.commit or not source.path:
        return source.commit
    seen = hashlib.sha256()
    for name in listed(source.path):
        file = source.path / os.fsdecode(name)
        seen.update(name + b"\0" + str(file.lstat().st_mtime_ns).encode())
    return seen.hexdigest()


def listed(tree):
    """The files of a checkout with what is not committed yet, without what git ignores."""
    names = git(tree, "ls-files", "-coz", "--exclude-standard", capture_output=True).stdout
    return sorted(name for name in names.split(b"\0") if name and os.path.lexists(os.path.join(os.fsencode(tree), name)))


def copy(source, to, *only):
    """A fresh copy of a source to build in. only: these paths of it."""
    if not source.there:
        raise Missing(f"{source.name} is not published yet; local.toml can name a checkout of it")
    shutil.rmtree(to, ignore_errors=True)
    to.mkdir(parents=True)
    if source.path and not source.commit:
        pack = ["tar", "-C", source.path, "--null", "--no-recursion", "-T", "-", "-cf", "-"]
        whole = subprocess.run(pack, input=b"\0".join(listed(source.path)), capture_output=True, check=True).stdout
        subprocess.run(["tar", "xm", "-C", to], input=whole, check=True)
        return to
    if source.path:
        commit, folder = source.commit, source.path
    else:
        commit, folder = "HEAD", checkout(source)
    archive = subprocess.Popen(["git", "-C", folder, "archive", commit, *only], stdout=subprocess.PIPE)
    # m: files of now. With the commit's date, make would take objects of an older pin for newer than them.
    subprocess.run(["tar", "xm", "-C", to], stdin=archive.stdout, check=True)
    if archive.wait():
        raise Missing(f"{source.name}: {folder} has no {commit}")
    return to


def submodules(source, to):
    """Puts the source's submodules into its copy, each at the commit that the source names."""
    folder, commit = (source.path, source.commit or "HEAD") if source.path else (source.folder, "HEAD")
    said = git(to, "config", "-f", ".gitmodules", "--get-regexp", r"\.(path|url)$", capture_output=True, text=True).stdout
    known = {}
    for line in said.splitlines():
        key, value = line.split(maxsplit=1)
        name, what = key.removeprefix("submodule.").rsplit(".", 1)
        known.setdefault(name, {})[what] = value
    for one in known.values():
        link = git(folder, "ls-tree", commit, one["path"], capture_output=True, text=True).stdout.split()
        if link[1:2] != ["commit"]:
            continue
        name = f"{source.name}-{pathlib.PurePath(one['path']).name}"
        copy(Source(name, one["url"], link[2]), to / one["path"])


def patch(tree, file):
    if subprocess.run(["patch", "-s", "-p1", "-d", tree, "-i", file], check=False).returncode:
        raise Missing(f"{file.name} does not fit this version of {tree.name}")


def download(url, sha256):
    """The file, once its checksum is right."""
    kept = WORK / "downloads" / url.partition("?")[0].rsplit("/", 1)[1]
    if kept.exists() and checksum(kept) == sha256:
        return kept
    kept.parent.mkdir(parents=True, exist_ok=True)
    print(f"fetching {url}", flush=True)
    part = kept.with_name(kept.name + ".part")
    with urllib.request.urlopen(url, timeout=60) as there, open(part, "wb") as here:
        if url.endswith("?format=TEXT"):  # the only way that Google's Git server gives a single file
            base64.decode(there, here)
        else:
            shutil.copyfileobj(there, here, 1 << 20)
    if (got := checksum(part)) != sha256:
        part.unlink()
        raise Missing(f"{url}: its SHA-256 is {got}, sources.toml has {sha256}")
    part.rename(kept)
    return kept


def checksum(file):
    with open(file, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def unpacked(name):
    """The folder with a tool of sources.toml, unpacked once for each version."""
    wanted = tool(name)
    folder = TOOLS / name
    done = folder / ".version"
    if done.exists() and done.read_text() == wanted.sha256:
        return folder
    archive, part = download(wanted.url, wanted.sha256), TOOLS / f"{name}.part"
    shutil.rmtree(part, ignore_errors=True)
    part.mkdir(parents=True)
    if archive.suffix == ".zip":
        with zipfile.ZipFile(archive) as z:
            for item in z.infolist():
                made = pathlib.Path(z.extract(item, part))
                mode = item.external_attr >> 16
                if mode & 0o170000 == 0o120000:  # zipfile writes a link as a file with its target in it
                    target = made.read_text()
                    made.unlink()
                    made.symlink_to(target)
                elif mode and made.is_file():
                    made.chmod(mode & 0o777)
    else:
        with tarfile.open(archive) as t:
            t.extractall(part, filter="data")
    (inner,) = part.iterdir()  # each of them has one folder at its top
    shutil.rmtree(folder, ignore_errors=True)
    inner.rename(folder)
    part.rmdir()
    done.write_text(wanted.sha256)
    archive.unlink()
    return folder


def link(name, target):
    """A program of ours, first in PATH (chain/paths.py)."""
    place = TOOLS / "bin" / name
    place.parent.mkdir(parents=True, exist_ok=True)
    place.unlink(missing_ok=True)
    place.symlink_to(target)
