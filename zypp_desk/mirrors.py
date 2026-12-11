# SPDX-License-Identifier: GPL-3.0-or-later
"""Test the mirrors before a download, and leave the bad ones aside for it (Settings › Downloads).

For its own repositories (download.opensuse.org, cdn.opensuse.org) openSUSE gives zypper a list of mirrors near you,
which libzypp keeps in /var/cache/zypp/raw/<alias>/mirrorlist. Each package comes from the repository's own address or
from one of those mirrors, and a connection keeps its mirror until an error: a mirror that is only slow (0.15 MB/s
where the others give 3) is never left, and an update of a few gigabytes takes hours.

Before downloading, Zypp Desk asks every mirror of those repositories for the first MiB of the biggest file of the
repository's metadata as zypper has it now: its name changes with every new version of the metadata, so a mirror
without it does not have today's files. A mirror is left aside for this download when it does not answer, does not
have that file, or is four times slower than the fastest mirror of the repository. The rule compares the mirrors with
each other: on a slow connection they are all slow, and none is left aside for it. Nothing is left aside when no
server answered at all, and never the repository's own address (zypper always uses it).

The test needs no password: everything it reads is readable by everybody, and it writes nothing of the system. The
root helper then takes those mirrors out of libzypp's cached lists (its verb mirrors-drop). zypper downloads a list
again 10 minutes after the last download of Zypp Desk, two hours after the test at the latest (the helper keeps the
lists it wrote fresh until then, for an update that runs in several parts). No configuration file changes.

The last test is kept in ~/.cache/zypp-desk/mirrors.json (Settings shows it).
"""

import concurrent.futures
import configparser
import glob
import json
import os
import re
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

from .i18n import _, ngettext

RAW = "/var/cache/zypp/raw"
REPOS_D = "/etc/zypp/repos.d"
PART = 1 << 20  # bytes asked to each server for its speed
LIMIT = 5.0  # seconds for each request
MIN_BYTES = 256 << 10  # a speed counts when it came from this much, or when the server took the whole time
SLOWER = 4  # a mirror this many times slower than the fastest of its repository is left aside
WORKERS = 6
REUSE_S = 15 * 60  # a test this recent is used again, for the repositories it tested
USER_AGENT = "Zypp Desk mirror test"
REPOMD_NS = "{http://linux.duke.edu/metadata/repo}"
# what the window may give the helper (the helper checks the same: helper/zypp-desk-helper)
ALIAS_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:+@-]{0,99}")
URL_RE = re.compile(r"https?://([A-Za-z0-9.-]{1,253})(:[0-9]{1,5})?/[!-~]{0,2000}")
# zypper subcommands that download packages
_DOWNLOADING = {"install", "in", "update", "up", "dist-upgrade", "dup", "patch", "source-install", "si",
                "install-new-recommends", "inr"}


def _cache_file():
    base = os.environ.get("XDG_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache")
    return os.path.join(base, "zypp-desk", "mirrors.json")


# ------------------------------------------------------------------ what can be tested
def repositories(only=None, raw=None, repos_d=None):
    """[{alias, name, base, mirrors, probe, size}] of the enabled repositories that have a list of mirrors in
    libzypp's cache and metadata to test them with. only: these aliases (None: every one)."""
    raw, repos_d = raw or RAW, repos_d or REPOS_D
    out = []
    for path in sorted(glob.glob(os.path.join(repos_d, "*.repo"))):
        cp = configparser.ConfigParser(interpolation=None, strict=False)
        try:
            cp.read(path, encoding="utf-8")
        except (configparser.Error, OSError, UnicodeDecodeError):
            continue
        for alias in cp.sections():
            sec = cp[alias]
            if sec.get("enabled", "1").strip() != "1" or (only is not None and alias not in only):
                continue
            if not ALIAS_RE.fullmatch(alias):
                continue
            mirrors = _mirror_list(os.path.join(raw, alias, "mirrorlist"))
            probe = _probe(os.path.join(raw, alias, "repodata", "repomd.xml"))
            if not mirrors or probe is None:
                continue
            base = (sec.get("baseurl", "").split() or [""])[0]
            out.append(dict(alias=alias, name=sec.get("name", alias).strip() or alias, base=base,
                            mirrors=mirrors, probe=probe[0], size=probe[1]))
    return out


def _mirror_list(path):
    """The mirrors of libzypp's cached list, in its order, each once."""
    try:
        with open(path, "rb") as f:
            items = json.loads(f.read(1 << 20).decode("utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return []
    out = []
    for it in items if isinstance(items, list) else []:
        url = it.get("url") if isinstance(it, dict) else None
        if isinstance(url, str) and URL_RE.fullmatch(url) and url not in out:
            out.append(url)
    return out


def _probe(path):
    """(the location, the size) of the biggest file of the repository's metadata (repomd.xml), or None."""
    try:
        root = ET.parse(path).getroot()
    except (OSError, ET.ParseError):
        return None
    best = None
    for d in root.findall(f"{REPOMD_NS}data"):
        loc = d.find(f"{REPOMD_NS}location")
        size = d.find(f"{REPOMD_NS}size")
        href = loc.get("href") if loc is not None else None
        try:
            n = int(size.text) if size is not None else 0
        except (TypeError, ValueError):
            n = 0
        if href and not href.startswith("/") and ".." not in href.split("/") and (best is None or n > best[1]):
            best = (href, n)
    return best


def host_of(url):
    return urllib.parse.urlsplit(url).hostname or url


def probe_url(mirror, href):
    return (mirror if mirror.endswith("/") else mirror + "/") + href


# ------------------------------------------------------------------ one request
class _NoRedirectToOther(urllib.request.HTTPRedirectHandler):
    """Only to http and https (urllib already refuses other schemes; said here too)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urllib.parse.urlsplit(newurl).scheme not in ("http", "https"):
            return None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_OPENER = urllib.request.build_opener(_NoRedirectToOther)


def fetch(url, full, limit=LIMIT, opener=None):
    """Ask a server for the first MiB of a file (full), or only for its first byte: {"status": "ok", "missing" (404,
    410) or "error" (any other answer, or none), "bytes", "took", "speed" (bytes/s, only full and counted)}."""
    want = PART if full else 1
    req = urllib.request.Request(url, headers={"Range": f"bytes=0-{want - 1}", "User-Agent": USER_AGENT})
    start = time.monotonic()
    got = 0
    try:
        with (opener or _OPENER).open(req, timeout=limit) as r:
            while got < want:
                chunk = r.read(min(65536, want - got))
                if not chunk:
                    break
                got += len(chunk)
                if time.monotonic() - start > limit:
                    break
    except urllib.error.HTTPError as e:
        return dict(status="missing" if e.code in (404, 410) else "error", code=e.code, bytes=0,
                    took=time.monotonic() - start, answered=True)
    except Exception as e:  # noqa: BLE001 - a test: any failure is a result (timeout, refused, DNS, TLS…)
        return dict(status="error", error=type(e).__name__, bytes=0, took=time.monotonic() - start, answered=False)
    took = max(time.monotonic() - start, 1e-3)
    out = dict(status="ok", bytes=got, took=took, answered=True)
    if full and (got >= min(MIN_BYTES, want) or took >= limit * 0.9):
        out["speed"] = got / took
    return out


# ------------------------------------------------------------------ the test
def test(only=None, prep=None, why="", reuse=True, fetcher=None, raw=None, repos_d=None, now=None):
    """Test the mirrors of these repositories (only: aliases; None: all of them). prep (runner.Prep): the count, and
    stop when "Stop now" is pressed. why: before what it was done, in words (the results window says it). reuse: what
    the last test (REUSE_S) found for a repository whose metadata and mirrors did not change. Returns the result
    (judge), also kept for Settings."""
    fetcher = fetcher or fetch
    now = time.time() if now is None else now
    repos = repositories(only, raw, repos_d)
    last = load() if reuse else None
    old = {}
    if last and 0 <= now - last.get("when", 0) < REUSE_S:
        old = {r["alias"]: r for r in last.get("repos", [])}
    speeds = {}  # host -> bytes/s or None
    present = {}  # (alias, url) -> "ok", "missing", "error"
    answered = False
    todo = []
    for r in repos:
        o = old.get(r["alias"])
        known = {s["url"]: s for s in (o or {}).get("servers", []) if s.get("verdict") != "always"}
        if o and o.get("probe") == r["probe"] and all(u in known for u in r["mirrors"]):
            for u in r["mirrors"]:
                present[(r["alias"], u)] = known[u].get("status", "ok")
                if known[u].get("speed"):
                    speeds.setdefault(host_of(u), known[u]["speed"])
            answered = answered or any(known[u].get("status") in ("ok", "missing") for u in r["mirrors"])
        else:
            todo.append(r)
    # first the speed of each host, one at a time per host (with its biggest file), then whether each mirror has
    # the file of each repository (the first byte): the second round does not slow down the first one's
    by_host = {}
    for r in todo:
        for u in r["mirrors"]:
            h = host_of(u)
            if h in speeds:
                continue
            if h not in by_host or r["size"] > by_host[h][0]["size"]:
                by_host[h] = (r, u)
    first = [(r, u, True) for r, u in by_host.values()]
    second = [(r, u, None) for r in todo for u in r["mirrors"] if by_host.get(host_of(u)) != (r, u)]
    total = len(first) + len(second)
    done = [0]
    title = _("Testing the servers")

    def count():
        if prep is not None:
            prep.count(done[0], total, _("Testing the servers: {n} of {total}").format(n=done[0], total=total))

    def run(batch):
        nonlocal answered
        if not batch:
            return
        with concurrent.futures.ThreadPoolExecutor(max_workers=WORKERS) as pool:
            futs = {}
            for r, u, full in batch:
                if prep is not None and prep.stopped():
                    break
                full = bool(full) or speeds.get(host_of(u)) is None  # its host's speed is still unknown
                futs[pool.submit(fetcher, probe_url(u, r["probe"]), full)] = (r, u)
            for fut in concurrent.futures.as_completed(futs):
                r, u = futs[fut]
                try:
                    res = fut.result()
                except Exception:  # noqa: BLE001
                    res = dict(status="error", answered=False)
                present[(r["alias"], u)] = res["status"]
                answered = answered or res.get("answered", False)
                if res.get("speed"):
                    speeds[host_of(u)] = max(res["speed"], speeds.get(host_of(u)) or 0)
                else:
                    speeds.setdefault(host_of(u), None)
                done[0] += 1
                count()

    if total and prep is not None:
        prep.count(0, total, title)
    run(first)
    if prep is None or not prep.stopped():
        run(second)
    result = judge(repos, present, speeds, answered, why, now)
    try:
        save(result)
    except OSError:
        pass
    return result


def judge(repos, present, speeds, answered, why="", now=None):
    """The result: for each repository its own address (always used) and each mirror with its verdict: "in"
    (used), "slow" (times: how many times slower than the fastest), "missing" (no file of today), "error" (no
    answer, or a wrong one). Nothing is left aside when no server answered at all (answered False)."""
    out = []
    for r in repos:
        rows = []
        for u in r["mirrors"]:
            st = present.get((r["alias"], u))
            if st is None:
                continue  # not tested ("Stop now")
            rows.append(dict(url=u, host=host_of(u), status=st, speed=speeds.get(host_of(u))))
        best = max((s["speed"] or 0 for s in rows if s["status"] == "ok"), default=0)
        for s in rows:
            if not answered:
                s["verdict"] = "in"
            elif s["status"] == "missing":
                s["verdict"] = "missing"
            elif s["status"] != "ok":
                s["verdict"] = "error"
            elif s["speed"] and best and s["speed"] * SLOWER < best:
                s["verdict"], s["times"] = "slow", max(SLOWER, round(best / s["speed"]))
            else:
                s["verdict"] = "in"
        own = [dict(url=r["base"], host=host_of(r["base"]), status="", speed=None, verdict="always")] \
            if r["base"] else []
        out.append(dict(alias=r["alias"], name=r["name"], probe=r["probe"], servers=own + rows))
    return dict(when=time.time() if now is None else now, why=why, answered=answered, repos=out,
                version=1)


def counts(result):
    """(servers tested, servers left aside) of a result."""
    rows = [s for r in result.get("repos", []) for s in r.get("servers", []) if s.get("verdict") != "always"]
    return len(rows), sum(1 for s in rows if s.get("verdict") != "in")


def drops(result):
    """[(alias, url)] of the mirrors left aside, that are still in libzypp's list."""
    out = []
    for r in result.get("repos", []):
        for s in r.get("servers", []):
            if s.get("verdict") in ("slow", "missing", "error") and ALIAS_RE.fullmatch(r["alias"]) \
                    and URL_RE.fullmatch(s["url"]):
                out.append((r["alias"], s["url"]))
    return out


def why_text(s):
    """Why a server is used or not, in words (the results window and the terminal)."""
    v = s.get("verdict")
    if v == "always":
        return _("always: it is the repository's own address (no need to test it)")
    if v == "slow":
        n = s.get("times", SLOWER)
        return ngettext("too slow: {n} time slower than the fastest", "too slow: {n} times slower than the fastest",
                        n).format(n=n)
    if v == "missing":
        return _("it does not have today's files")
    if v == "error":
        return _("it does not answer")
    return _("used")


# ------------------------------------------------------------------ the last test
def save(result, path=None):
    path = path or _cache_file()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".mirrors-", dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(result, f, separators=(",", ":"))
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def load(path=None):
    """The last test, or None."""
    try:
        with open(path or _cache_file(), encoding="utf-8") as f:
            r = json.load(f)
    except (OSError, ValueError):
        return None
    return r if isinstance(r, dict) and isinstance(r.get("repos"), list) else None


# ------------------------------------------------------------------ the step before a download
def downloads(steps):
    """True when one of these steps downloads packages from the repositories (not a simulation)."""
    from .runner import zypper_subcommand
    for st in steps:
        if getattr(st, "program", "") != "zypper" or not getattr(st, "root", False):
            continue
        a = list(st.args)
        sub = zypper_subcommand(a)
        if sub not in _DOWNLOADING:
            continue
        rest = a[a.index(sub) + 1:]
        if "--dry-run" in rest or "-D" in rest:
            continue
        return True
    return False


def wanted(settings):
    """The test runs before downloads: it is on, and this window looks after this computer."""
    from . import host
    return bool(settings.get("test_mirrors", True)) and not host.is_remote()


def step(only=None, why="", cond="always"):
    """The step that tests the mirrors (when its turn comes, in a thread) and then has the helper leave the bad ones
    aside; done without running when none is. Optional: when it fails, the download goes on as without it."""
    from .runner import Step

    st = Step("mirrors-drop", [], root=True, cond=cond, optional=True)

    def prepare(prep):
        args, st.mirrors_result = _prepare(prep, only, why)
        return args

    st.prepare = prepare
    st.band_title = _("Test the servers")
    st.band_cmd = _("Zypp Desk · 1 MiB from each server")
    st.mirrors_result = None
    st.mirrors_test = True
    st.mirrors_only, st.mirrors_why = only, why
    return st


def insert(steps, settings, only=None, why=""):
    """These steps with the test before the first one that downloads (it takes that step's condition: ';' or '&&'
    with the step before), when the test is on. The same list when there is nothing to download."""
    if not wanted(settings):
        return list(steps)
    for i, st in enumerate(steps):
        if downloads([st]):
            return list(steps[:i]) + [step(only, why, cond=getattr(st, "cond", "always"))] + list(steps[i:])
    return list(steps)


def _prepare(prep, only, why):
    """(the helper's arguments or None, the result or None)."""
    tested_repos = repositories(only)
    if not tested_repos:
        prep.say(_("Zypp Desk: none of these repositories has a list of mirrors to test."))
        return None, None
    prep.say(ngettext("Zypp Desk tests the servers of {n} repository (1 MiB from each):",
                      "Zypp Desk tests the servers of {n} repositories (1 MiB from each):",
                      len(tested_repos)).format(n=len(tested_repos)))
    result = test(only, prep, why)
    if prep.stopped():
        return None, result
    if not result["answered"]:
        prep.say(_("No server answered the test: zypper chooses them as usual."))
        return None, result
    out = drops(result)
    tested, aside = counts(result)
    for r in result["repos"]:
        for s in r["servers"]:
            if s.get("verdict") in ("slow", "missing", "error"):
                prep.say("  " + _("{repo}: {server} is not used in this download ({why})").format(
                    repo=r["name"], server=s["host"], why=why_text(s)))
    if not out:
        prep.say(ngettext("The {n} server answered well: zypper uses it.",
                          "The {n} servers answered well: zypper uses them all.", tested).format(n=tested))
        return None, result
    # what is in libzypp's lists now (zypper may have downloaded one again since the test)
    lists = {}
    args = []
    for alias, url in out:
        if alias not in lists:
            lists[alias] = set(_mirror_list(os.path.join(RAW, alias, "mirrorlist")))
        if url in lists[alias]:
            args += [alias, url]
    return args or None, result
