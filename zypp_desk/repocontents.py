# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Jordi Relats and contributors
"""What a repository has: every package of it, whether it is enabled or not.

zypper only searches the enabled repositories. The list of one is read here from zypper's own cache (which it keeps for
a disabled one too, from when it was enabled) or, when there is none, from a copy of its list that Zypp Desk downloads
to the user's cache. Nothing is enabled, zypper does not use that copy, and no password is asked.

The list is read by a short Python process with libsolv (python3-solv), the library zypper itself uses: the list of
openSUSE has more than 50,000 packages, and the window never waits for it. On another computer (host.py), zypper's
cache is read there, by its own python3, and only the answer comes back; a downloaded copy stays on this computer and is
read here, with the packages that computer has."""
import base64
import hashlib
import http.client
import json
import os
import subprocess
import sys
import tempfile
import threading
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

from . import host
from .i18n import _
from .websources import https_open

SOLV_CACHE = "/var/cache/zypp/solv"
TIMEOUT_S = 120
MAX_LIST = 120 << 20  # the list of openSUSE is about 25 MiB
NS = "{http://linux.duke.edu/metadata/repo}"
RPM_QF = "%{NAME}\t%{EPOCHNUM}:%{VERSION}-%{RELEASE}\t%{ARCH}\n"
_download_lock = threading.Lock()


class NoSolv(OSError):
    """python3-solv is not installed where the list would be read."""


# The process that reads a list. In: dict(path, where ("zypper": zypper's cache, "own": a downloaded list), name ("":
# all of it; a name: only that package, with its description…), repo (its name, for the rows), machine, have (None:
# asked of rpm here; else {name: [edition, arch]})). Out: the packages as JSON. Exit 3: no python3-solv; 4: the file is
# not there; 5: it cannot be read.
READER = r"""
import json, os, resource, subprocess, sys
try:
    import solv
except ImportError:
    sys.exit(3)
resource.setrlimit(resource.RLIMIT_AS, (3 << 30,) * 2)  # a small file can hold a list as big as the memory
ask = json.load(sys.stdin)
pool = solv.Pool()
pool.setarch()
repo = pool.add_repo("r")
f = solv.xfopen(ask["path"])
if not f:
    sys.exit(4)
ok = repo.add_solv(f) if ask["where"] == "zypper" else repo.add_rpmmd(f, None)
f.close()
if not ok:
    sys.exit(5)
have = ask["have"]
if have is None:
    out = subprocess.run(["rpm", "-qa", "--qf", ask["qf"]], text=True, capture_output=True,
                         env=dict(os.environ, LC_ALL="C")).stdout
    have = {}
    for line in out.splitlines():
        n, evr, arch = line.split("\t")
        have[n] = [evr[2:] if evr.startswith("0:") else evr, arch]
mine = ask["machine"]
archs = {mine, "noarch"} | ({"i586", "i686", "i386", "x86_64_v2", "x86_64_v3"} if mine == "x86_64" else set())
found = {}
for s in repo.solvables:
    if ":" in s.name or (ask["name"] and s.name != ask["name"]) or s.arch not in archs:
        continue
    d = found.setdefault(s.name, dict(name=s.name, kind="package", status="", versions=[], installed=None,
                                      updatable=False, from_here=False, newest=None))
    v = dict(edition=s.evr, arch=s.arch, repo=ask["repo"], status="not-installed")
    d["versions"].append(v)
    c = 1 if d["newest"] is None else s.evrcmp(d["newest"])
    if c > 0 or (c == 0 and s.arch == mine):
        d["newest"], d["best"] = s, v
        d["summary"] = s.lookup_str(solv.SOLVABLE_SUMMARY) or ""
for d in found.values():
    s = d.pop("newest")
    if ask["name"]:
        d["info"] = {"Version": s.evr, "Arch": s.arch, "Repository": ask["repo"], "Vendor": s.vendor or "",
                     "Summary": d["summary"], "Description": s.lookup_str(solv.SOLVABLE_DESCRIPTION) or "",
                     "Upstream URL": s.lookup_str(solv.SOLVABLE_URL) or "",
                     "License": s.lookup_str(solv.SOLVABLE_LICENSE) or "",
                     "Installed Size": "%.1f KiB" % ((s.lookup_num(solv.SOLVABLE_INSTALLSIZE) or 0) / 1024)}
    h = have.get(d["name"])
    if h:
        same = next((v for v in d["versions"] if v["edition"] == h[0]), None)
        if same:
            same["status"] = "installed"
        d["installed"] = same or dict(edition=h[0], arch=h[1], repo=None, status="installed")  # None: from elsewhere
        d["from_here"] = bool(same)
debug = ("-debuginfo", "-debugsource")
json.dump(sorted(found.values(), key=lambda d: (d["name"].endswith(debug), d["name"].lower())), sys.stdout)
"""


def own_folder(repo):
    """Where the downloaded copy of a repository's list goes (one folder per address, whichever computer it is for)."""
    base = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    return os.path.join(base, "zypp-desk", "repo-lists",
                        hashlib.sha256((repo.get("url") or "").encode()).hexdigest()[:24])


def _zypper_list(repo):
    """(path, when) of zypper's own cache of the repository, on the computer the window looks after; None."""
    alias = repo.get("alias") or ""
    if not alias or "/" in alias or alias in (".", ".."):
        return None
    path = os.path.join(SOLV_CACHE, alias, "solv")
    try:
        when = host.getmtime(path)
    except OSError:
        return None
    try:
        when = host.getmtime(os.path.join(SOLV_CACHE, alias, "cookie"))  # (the last refresh)
    except OSError:
        pass
    return path, when


def source_of(repo):
    """(path, when, "zypper" | "own") of the list that can be read now, the newest one; None when there is none."""
    found = []
    z = _zypper_list(repo)
    if z:
        found.append((*z, "zypper"))
    d = own_folder(repo)
    try:
        for f in os.listdir(d):
            if f.startswith("primary"):
                found.append((os.path.join(d, f), os.path.getmtime(os.path.join(d, f)), "own"))
    except OSError:
        pass
    return max(found, key=lambda x: x[1]) if found else None


def is_folder(repo):
    """A folder, a disc or a share: zypper reads it, Zypp Desk does not download it."""
    url = repo.get("url") or ""
    return (repo.get("type") == "plaindir" or url.startswith("/") or
            urllib.parse.urlsplit(url).scheme in ("dir", "file", "iso", "hd", "cd", "dvd", "nfs", "smb", "cifs"))


def _at(url, rel):
    """rel at the repository's address url (whose query, for example a token, is kept: for that server only)."""
    u = urllib.parse.urlsplit(url)
    base = urllib.parse.urlunsplit((u.scheme, u.netloc, u.path.rstrip("/") + "/", "", ""))
    out = urllib.parse.urljoin(base, rel)
    same = urllib.parse.urlsplit(out)[:2] == (u.scheme, u.netloc)
    return out + ("?" + u.query if u.query and same and "?" not in out else "")


def _open(url, timeout=20):
    u = urllib.parse.urlsplit(url)
    if u.scheme not in ("http", "https"):
        raise OSError(_("it has no web address to read its list from"))
    user, at, netloc = u.netloc.rpartition("@")
    req = urllib.request.Request(urllib.parse.urlunsplit(u._replace(netloc=netloc)),
                                 headers={"User-Agent": "zypp-desk"})
    if at:  # an address with a user and a password: they go to that server only, not where it sends us
        req.add_unredirected_header("Authorization", "Basic " + base64.b64encode(
            urllib.parse.unquote_to_bytes(user)).decode("ascii"))
    try:
        # (an address that begins as https never goes on as http, where somebody on the network could change the list)
        return (https_open if u.scheme == "https" else urllib.request.urlopen)(req, timeout=timeout)
    except urllib.error.HTTPError as e:
        raise OSError(_("its address answered “{error}”").format(error=f"{e.code} {e.reason}")) from None
    except (urllib.error.URLError, OSError, http.client.HTTPException, ValueError) as e:
        why = getattr(e, "reason", None) or e
        raise OSError(_("its address did not answer ({error})").format(error=why)) from None


def online_list(repo):
    """dict(url, size, sum) of the list of packages at the repository's address (size 0: not said)."""
    if is_folder(repo):
        raise OSError(_("it is a folder, and zypper has no list of it: enable it and refresh it to see what it has"))
    url = repo.get("url") or ""
    with _open(_at(url, "repodata/repomd.xml")) as r:
        try:
            root = ET.fromstring(r.read(4 << 20))
        except ET.ParseError:
            raise OSError(_("its address has no list of packages")) from None
        except (OSError, http.client.HTTPException) as e:
            raise OSError(_("its address did not answer ({error})").format(error=e)) from None
    for d in root.iter(NS + "data"):
        loc = d.find(NS + "location")
        if d.get("type") != "primary" or loc is None or not loc.get("href"):
            continue
        c, s = d.find(NS + "checksum"), d.find(NS + "size")
        try:
            size = int(s.text) if s is not None and s.text else 0
        except ValueError:
            size = 0
        return dict(url=_at(url, loc.get("href")), size=size,
                    sum=(c.get("type"), (c.text or "").strip().lower())
                    if c is not None and c.get("type") in ("sha256", "sha512") else None)
    raise OSError(_("its address has no list of packages"))


def _copy(r, f, h):
    """The answer r to the file f and to the sum h; how many bytes. OSError when it is cut."""
    try:
        said = int(r.headers.get("Content-Length") or 0)
    except ValueError:
        said = 0
    n = 0
    try:
        while n <= MAX_LIST:
            b = r.read(1 << 18)
            if not b:
                if n < said:
                    raise OSError(_("the list arrived damaged; try again later"))
                break
            n += len(b)
            h.update(b)
            f.write(b)
    except (OSError, http.client.HTTPException) as e:
        if isinstance(e, http.client.HTTPException) or e.errno:
            raise OSError(_("its address did not answer ({error})").format(error=e)) from None
        raise
    return n


def download(repo):
    """Download the list to the user's cache; its path. Checked against the sum the repository gives for it."""
    what = online_list(repo)
    if what["size"] > MAX_LIST:
        raise OSError(_("its list is too big ({size} MiB)").format(size=what["size"] >> 20))
    d = own_folder(repo)
    ext = urllib.parse.urlsplit(what["url"]).path.rsplit("/", 1)[-1].rsplit(".", 1)[-1].lower()
    name = "primary.xml" + ("." + ext if ext in ("gz", "xz", "zst", "bz2") else "")
    h = hashlib.new(what["sum"][0] if what["sum"] else "sha256")
    with _download_lock:
        os.makedirs(d, mode=0o700, exist_ok=True)
        with _open(what["url"], 60) as r, tempfile.NamedTemporaryFile(dir=d, prefix=".new-", delete=False) as f:
            try:
                n = _copy(r, f, h)
                if n > MAX_LIST:
                    raise OSError(_("its list is too big ({size} MiB)").format(size=n >> 20))
                # cut half-way, or not what the repository says (some give no sum of it)
                if (what["size"] and n != what["size"]) or (what["sum"] and h.hexdigest() != what["sum"][1]):
                    raise OSError(_("the list arrived damaged; try again later"))
            except BaseException:
                os.unlink(f.name)
                raise
        for old in os.listdir(d):
            if old.startswith("primary"):
                os.unlink(os.path.join(d, old))
        os.replace(f.name, os.path.join(d, name))
    return os.path.join(d, name)


def _have_there():
    """{name: [edition, arch]} of what the other computer has (rpm there)."""
    p = host.run(["rpm", "-qa", "--qf", RPM_QF], capture_output=True, text=True, errors="replace",
                 env=dict(os.environ, LC_ALL="C"), timeout=120)
    have = {}
    for line in p.stdout.splitlines():
        bits = line.split("\t")
        if len(bits) == 3:
            have[bits[0]] = [bits[1][2:] if bits[1].startswith("0:") else bits[1], bits[2]]
    return have


def packages(repo, name=""):
    """dict(when, where, packages) of a repository, or None when there is no list of it here. packages: the dicts of
    backend.search (name, kind, summary, versions, best, installed…) and from_here, sorted by name, the debug packages
    last. name: only that one, with "info" (as zypper info: its description, address…)."""
    src = source_of(repo)
    if src is None:
        return None
    there = host.is_remote() and src[2] == "zypper"  # zypper's cache of the other computer: read there
    ask = dict(path=src[0], where=src[2], name=name, repo=repo.get("name") or repo["alias"], qf=RPM_QF,
               machine=host.machine() if host.is_remote() else os.uname().machine, have=None)
    if name:
        ask["have"] = {}  # (only what it is: the row already says whether you have it)
    elif host.is_remote() and not there:
        ask["have"] = _have_there()
    run, exe = (host.run, "python3") if there else (subprocess.run, sys.executable or "python3")
    try:
        p = run([exe, "-I", "-c", READER], input=json.dumps(ask), capture_output=True, text=True, errors="replace",
                timeout=TIMEOUT_S)
    except subprocess.TimeoutExpired:
        raise OSError(_("reading it took too long")) from None
    if p.returncode == 3:
        raise NoSolv(_("the python3-solv package is needed on {computer} to read it").format(computer=host.name())
                     if there else _("the python3-solv package is needed to read it"))
    if p.returncode:
        raise OSError(_("the list is damaged or in a format Zypp Desk does not know"))
    try:
        found = json.loads(p.stdout)
    except ValueError:
        raise OSError(_("the list is damaged or in a format Zypp Desk does not know")) from None
    return dict(when=src[1], where=src[2], packages=found)


def info(repo, name):
    """zypper info of a package of the repository (for one that zypper cannot see: a disabled repository)."""
    res = packages(repo, name)
    if not res or not res["packages"]:
        raise OSError(_("it is no longer in the list"))
    return res["packages"][0]["info"]
