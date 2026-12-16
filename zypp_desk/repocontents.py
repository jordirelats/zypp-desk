# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Jordi Relats and contributors
"""What a repository has: every package of it, whether it is enabled or not.

zypper only searches the enabled repositories. The list of one is read here from zypper's own cache (which it keeps for
a disabled one too, from when it was enabled) or, when there is none, from a copy of its list that Zypp Desk downloads
to the user's cache. Nothing is enabled, zypper does not use that copy, and no password is asked.

The reading is done by a child (python3 -I repocontents.py): the list of openSUSE has more than 50,000 packages, and
the window never waits for it."""
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

SOLV_CACHE = "/var/cache/zypp/solv"
TIMEOUT_S = 90
MAX_LIST = 120 << 20
NS = "{http://linux.duke.edu/metadata/repo}"


def own_folder(repo):
    base = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    return os.path.join(base, "zypp-desk", "repo-lists", hashlib.sha256((repo.get("url") or "").encode()).hexdigest()[:24])


def source_of(repo):
    """(path, when, "zypper" | "own") of the list that can be read now, the newest one; None when there is none."""
    found = []
    path = os.path.join(SOLV_CACHE, repo["alias"], "solv")
    cookie = os.path.join(SOLV_CACHE, repo["alias"], "cookie")
    try:
        found.append((path, os.path.getmtime(cookie if os.path.exists(cookie) else path), "zypper"))
    except OSError:
        pass
    d = own_folder(repo)
    try:
        for f in os.listdir(d):
            if f.startswith("primary"):
                found.append((os.path.join(d, f), os.path.getmtime(os.path.join(d, f)), "own"))
    except OSError:
        pass
    return max(found, key=lambda x: x[1]) if found else None


def _open(url, timeout=20):
    if urllib.parse.urlsplit(url).scheme not in ("http", "https"):
        raise OSError("not a web address")
    return urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "zypp-desk"}), timeout=timeout)


def online_list(repo):
    """dict(url, size, sum) of the list of packages at the repository's address."""
    base = repo["url"].rstrip("/") + "/"
    with _open(urllib.parse.urljoin(base, "repodata/repomd.xml")) as r:
        root = ET.fromstring(r.read(2 << 20))
    for d in root.iter(NS + "data"):
        if d.get("type") == "primary":
            c, s = d.find(NS + "checksum"), d.find(NS + "size")
            return dict(url=urllib.parse.urljoin(base, d.find(NS + "location").get("href")),
                        size=int(s.text) if s is not None else 0,
                        sum=(c.get("type"), c.text) if c is not None and c.get("type") in ("sha256", "sha512") else None)
    raise OSError("no list of packages")


def download(repo):
    """Download the list to the user's cache; its path."""
    what = online_list(repo)
    if what["size"] > MAX_LIST:
        raise OSError("too big")
    d = own_folder(repo)
    os.makedirs(d, mode=0o700, exist_ok=True)
    name = "primary.xml." + what["url"].rsplit(".", 1)[-1]
    h = hashlib.new(what["sum"][0] if what["sum"] else "sha256")
    with _open(what["url"], 60) as r, tempfile.NamedTemporaryFile(dir=d, prefix=".new-", delete=False) as f:
        n = 0
        while True:
            b = r.read(1 << 18)
            if not b:
                break
            n += len(b)
            if n > MAX_LIST:
                break
            h.update(b)
            f.write(b)
    if n > MAX_LIST or (what["sum"] and h.hexdigest() != what["sum"][1]):
        os.unlink(f.name)
        raise OSError("the list arrived damaged")
    for old in os.listdir(d):
        if old.startswith("primary"):
            os.unlink(os.path.join(d, old))
    os.replace(f.name, os.path.join(d, name))
    return os.path.join(d, name)


def packages(repo, name=""):
    """dict(when, where, packages) of a repository, or None when there is no list of it here. packages: the dicts of
    backend.search (name, kind, summary, versions, best, installed…), sorted by name. name: only that one, with its
    description, address… ("info")."""
    src = source_of(repo)
    if src is None:
        return None
    ask = dict(path=src[0], where=src[2], name=name, repo=repo.get("name") or repo["alias"])
    r = subprocess.run([sys.executable, "-I", os.path.abspath(__file__)], input=json.dumps(ask), text=True,
                       capture_output=True, timeout=TIMEOUT_S)
    if r.returncode:
        raise OSError(r.stderr.strip().splitlines()[-1] if r.stderr.strip() else "could not be read")
    return dict(when=src[1], where=src[2], packages=json.loads(r.stdout))


def child(ask):
    import solv
    pool = solv.Pool()
    pool.setarch()
    repo = pool.add_repo("r")
    if ask["where"] == "zypper":
        ok = repo.add_solv(ask["path"])
    else:
        ok = repo.add_rpmmd(solv.xfopen(ask["path"]), None)
    if not ok:
        raise OSError("could not be read")
    have = {}
    out = subprocess.run(["rpm", "-qa", "--qf", "%{NAME}\t%{EPOCHNUM}:%{VERSION}-%{RELEASE}\t%{ARCH}\n"], text=True,
                         capture_output=True, env={**os.environ, "LC_ALL": "C"}).stdout
    for line in out.splitlines():
        n, evr, arch = line.split("\t")
        have[n] = (evr[2:] if evr.startswith("0:") else evr, arch)
    found = {}
    mine = os.uname().machine
    archs = {mine, "noarch", "src", "nosrc"} | ({"i586", "i686", "i386", "x86_64_v2", "x86_64_v3"}
                                                if mine == "x86_64" else set())
    for s in repo.solvables:
        if ":" in s.name or (ask["name"] and s.name != ask["name"]) or s.arch not in archs:
            continue
        d = found.setdefault(s.name, dict(name=s.name, kind="package", status="", versions=[], installed=None,
                                          updatable=False, newest=None))
        v = dict(edition=s.evr, arch=s.arch, repo=ask["repo"], status="not-installed")
        d["versions"].append(v)
        c = 1 if d["newest"] is None else s.evrcmp(d["newest"])
        if c > 0 or (c == 0 and s.arch == mine):
            d["newest"], d["best"] = s, v
            d["summary"] = s.lookup_str(solv.SOLVABLE_SUMMARY) or ""
    for d in found.values():
        s = d.pop("newest")
        if ask["name"]:
            kib = lambda n: f"{(s.lookup_num(n) or 0) / 1024:,.1f} KiB"  # noqa: E731
            d["info"] = dict(Version=s.evr, Arch=s.arch, Repository=ask["repo"], Vendor=s.vendor or "",
                             Summary=d["summary"], Description=s.lookup_str(solv.SOLVABLE_DESCRIPTION) or "",
                             **{"Upstream URL": s.lookup_str(solv.SOLVABLE_URL) or ""}, License=s.lookup_str(solv.SOLVABLE_LICENSE) or "")
            d["info"]["Installed Size"] = kib(solv.SOLVABLE_INSTALLSIZE)
        h = have.get(d["name"])
        if h:
            same = next((v for v in d["versions"] if v["edition"] == h[0]), None)
            if same:
                same["status"] = "installed"
            d["installed"] = same or dict(edition=h[0], arch=h[1], repo=None, status="installed")  # None: elsewhere
            d["from_here"] = bool(same)
    return sorted(found.values(), key=lambda d: (d["name"].endswith(("-debuginfo", "-debugsource")), d["name"].lower()))


if __name__ == "__main__":
    json.dump(child(json.load(sys.stdin)), sys.stdout)
