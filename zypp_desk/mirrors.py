# SPDX-License-Identifier: GPL-3.0-or-later
"""Test the mirrors before a download, and leave the bad ones aside for it (Settings › Downloads).

For its own repositories (download.opensuse.org, cdn.opensuse.org) openSUSE gives zypper a list of mirrors near you,
which libzypp keeps in /var/cache/zypp/raw/<alias>/mirrorlist. Each package comes from the repository's own address or
from one of those mirrors, and a connection keeps its mirror until an error: a mirror that is only slow (0.15 MB/s
where the others give 3) is never left, and an update of a few gigabytes takes hours.

Before downloading, Zypp Desk asks every mirror of those repositories for the first MiB of the biggest file of the
repository's metadata of today: its name changes with every new version of the metadata, so a mirror without it does
not have today's files. Which file that is comes from the repository's own address (its repomd.xml, a few KB, which
the address serves itself); when that cannot be read, the one zypper has is used, and then a mirror without it is not
left aside (zypper's copy may be the old one). A mirror is left aside for this download when it does not answer, does
not have that file, or is four times slower than the fastest mirror of the repository. The rule compares the mirrors
with each other: on a slow connection they are all slow, and none is left aside for it. Nothing is left aside when no
server gave the file, and never the repository's own address (zypper always uses it). openSUSE's own address
(cdn.opensuse.org) passes each file on to a mirror it chooses itself, which can still be a slow one: the test makes
slow downloads rarer, it cannot rule them out. A repository without its own address keeps at least one mirror.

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
TOTAL = 25.0  # seconds for the whole test: what has not answered by then is not tested ("Stop now" ends it at once)
MAX_MIRRORS = 20  # tested of each repository's list, in its order (a list someone changed may name thousands)
LIST_MAX = 256 << 10  # bytes of a list of mirrors that is read (libzypp's are a few KB)
REPOMD_MAX = 1 << 20  # bytes of a repomd.xml
MIN_BYTES = 256 << 10  # a speed counts when it came from this much, or when the server took the whole time
SLOWER = 4  # a mirror this many times slower than the fastest of its repository is left aside
WORKERS = 6
REUSE_S = 15 * 60  # a test this recent is used again, for the repositories it tested
USER_AGENT = "Zypp Desk mirror test"
REPOMD_NS = "{http://linux.duke.edu/metadata/repo}"
# what the window may give the helper (the helper checks the same: helper/zypp-desk-helper)
ALIAS_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:+@-]{0,99}")
URL_RE = re.compile(r"https?://([A-Za-z0-9.-]{1,253})(:[0-9]{1,5})?/[!-~]{0,2000}")
MAX_DROPS = 256  # pairs the helper takes at once (helper/zypp-desk-helper)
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
            if not _true(sec.get("enabled", "1")) or (only is not None and alias not in only):
                continue
            if not ALIAS_RE.fullmatch(alias):
                continue
            mirrors = _mirror_list(os.path.join(raw, alias, "mirrorlist"), MAX_MIRRORS)
            probe = _probe(os.path.join(raw, alias, "repodata", "repomd.xml"))
            if not mirrors or probe is None:
                continue
            base = (sec.get("baseurl", "").split() or [""])[0]
            out.append(dict(alias=alias, name=sec.get("name", alias).strip() or alias, base=base,
                            mirrors=mirrors, probe=probe[0], size=probe[1]))
    return sorted(out, key=lambda r: (r["name"].casefold(), r["alias"]))


def _true(value):
    """libzypp's reading of a yes in a .repo file (str::strToTrue)."""
    return str(value).strip().lower() in ("1", "yes", "true", "on")


def _mirror_list(path, limit=None):
    """The mirrors of libzypp's cached list, in its order, each once (at most limit of them)."""
    try:
        with open(path, "rb") as f:
            data = f.read(LIST_MAX + 1)
        if len(data) > LIST_MAX:
            return []
        items = json.loads(data.decode("utf-8"))
    except (OSError, ValueError, UnicodeDecodeError, RecursionError):
        return []
    out = []
    for it in items if isinstance(items, list) else []:
        url = it.get("url") if isinstance(it, dict) else None
        if isinstance(url, str) and URL_RE.fullmatch(url) and url not in out:
            out.append(url)
            if limit and len(out) >= limit:
                break
    return out


def _probe(path):
    """(the location, the size) of the biggest file of the repository's metadata (repomd.xml), or None."""
    try:
        root = ET.parse(path).getroot()
    except (OSError, ET.ParseError):
        return None
    return _biggest(root)


def _probe_text(data):
    try:
        return _biggest(ET.fromstring(data))
    except (ET.ParseError, ValueError):
        return None


def _biggest(root):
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
def _inside(host):
    """True for an address of this computer or of the home network written as such (127.0.0.1, 192.168.1.1,
    localhost, fe80::…): a server of a list has no business sending the test there."""
    import ipaddress
    host = (host or "").strip("[]").lower()
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip.is_loopback or ip.is_private or ip.is_link_local or ip.is_unspecified or ip.is_multicast


class _NoRedirectToOther(urllib.request.HTTPRedirectHandler):
    """Only to http and https (urllib already refuses other schemes; said here too), at most 3 times, and never
    from a server out there to an address of this computer or the home network."""
    max_redirections = 3

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        to = urllib.parse.urlsplit(newurl)
        if to.scheme not in ("http", "https"):
            return None
        if _inside(to.hostname) and not _inside(urllib.parse.urlsplit(req.full_url).hostname):
            return None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_OPENER = urllib.request.build_opener(_NoRedirectToOther)


def fetch(url, full, limit=LIMIT, opener=None):
    """Ask a server for the first MiB of a file (full), or only for its first byte: {"status": "ok", "missing" (404,
    410) or "error" (any other answer, or none), "bytes", "took", "speed" (bytes/s, only full and counted)}. It
    takes about limit at most (read1: whatever has arrived, never waiting for a whole 64 KiB from a server that
    sends a byte now and then)."""
    want = PART if full else 1
    req = urllib.request.Request(url, headers={"Range": f"bytes=0-{want - 1}", "User-Agent": USER_AGENT})
    start = time.monotonic()
    got = 0
    try:
        with (opener or _OPENER).open(req, timeout=limit) as r:
            read = getattr(r, "read1", r.read)
            while got < want:
                chunk = read(min(65536, want - got))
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


def fetch_repomd(url, limit=LIMIT, opener=None):
    """The repository's repomd.xml of today, from its own address (a few KB), or None."""
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    start = time.monotonic()
    data = b""
    try:
        with (opener or _OPENER).open(req, timeout=limit) as r:
            read = getattr(r, "read1", r.read)
            while len(data) <= REPOMD_MAX:
                chunk = read(65536)
                if not chunk:
                    break
                data += chunk
                if time.monotonic() - start > limit:
                    return None
    except Exception:  # noqa: BLE001 - not there, no answer, TLS…: zypper's copy is used
        return None
    return data if len(data) <= REPOMD_MAX else None


def _repomd_url(base):
    return (base if base.endswith("/") else base + "/") + "repodata/repomd.xml"


def _pool_round(jobs, prep, deadline, each=None):
    """Run jobs [(key, fn, args)] six at a time; {key: result} of those that ended before the deadline or "Stop
    now" (prep.stopped()). The others are not waited for: their result is dropped. each(key): after each answer."""
    out = {}
    if not jobs:
        return out
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=WORKERS)
    futs = {}
    try:
        for key, fn, args in jobs:
            futs[pool.submit(fn, *args)] = key
        pending = set(futs)
        while pending:
            if prep is not None and prep.stopped():
                break
            left = deadline - time.monotonic()
            if left <= 0:
                break
            done, pending = concurrent.futures.wait(pending, timeout=min(left, 0.25),
                                                    return_when=concurrent.futures.FIRST_COMPLETED)
            for fut in done:
                try:
                    out[futs[fut]] = fut.result()
                except Exception:  # noqa: BLE001
                    out[futs[fut]] = None
                if each is not None:
                    each(futs[fut])
    finally:
        pool.shutdown(wait=False, cancel_futures=True)  # the ones still asking end on their own (LIMIT)
    return out


# ------------------------------------------------------------------ the test
def test(only=None, prep=None, why="", reuse=True, fetcher=None, raw=None, repos_d=None, now=None, manual=False,
         repomd_fetcher=None):
    """Test the mirrors of these repositories (only: aliases; None: all of them). prep (runner.Prep): the count, and
    stop when "Stop now" is pressed. why: before what it was done, in words (the results window says it). reuse: what
    a test of the last REUSE_S found for a repository whose metadata and mirrors did not change. manual: tested by
    hand (nothing is left aside: the results window says so). Returns the result (judge), also kept for Settings."""
    fetcher = fetcher or fetch
    repomd_fetcher = repomd_fetcher or fetch_repomd
    now = time.time() if now is None else now
    deadline = time.monotonic() + TOTAL
    repos = repositories(only, raw, repos_d)
    # today's metadata, from each repository's own address: the file to ask the mirrors for
    jobs = [(r["alias"], repomd_fetcher, (_repomd_url(r["base"]),)) for r in repos
            if r["base"].startswith(("http://", "https://"))]
    remote = _pool_round(jobs, prep, deadline)
    for r in repos:
        probe = _probe_text(remote[r["alias"]]) if remote.get(r["alias"]) else None
        r["sure"] = probe is not None  # the file is today's: a mirror without it is behind
        if probe is not None:
            r["probe"], r["size"] = probe
    last = load() if reuse else None
    old = {}
    for o in (last or {}).get("repos", []):
        t = o.get("tested", (last or {}).get("when", 0))
        if isinstance(t, (int, float)) and 0 <= now - t < REUSE_S:
            old[o["alias"]] = o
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
            answered = answered or any(known[u].get("status") == "ok" for u in r["mirrors"])
            r["tested"] = o.get("tested", (last or {}).get("when", now))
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
    if total and prep is not None:
        prep.say(ngettext("Zypp Desk tests the servers of {n} repository (1 MiB from each):",
                          "Zypp Desk tests the servers of {n} repositories (1 MiB from each):",
                          len(todo)).format(n=len(todo)))

    def count():
        if prep is not None:
            prep.count(done[0], total, _("Testing the servers: {n} of {total}").format(n=done[0], total=total))

    def tick(_key):
        done[0] += 1
        count()

    def run(batch):
        nonlocal answered
        jobs = []
        for k, (r, u, full) in enumerate(batch):
            full = bool(full) or speeds.get(host_of(u)) is None  # its host's speed is still unknown
            jobs.append((k, fetcher, (probe_url(u, r["probe"]), full)))
        got = _pool_round(jobs, prep, deadline, tick)
        for k, (r, u, _full) in enumerate(batch):
            if k not in got:
                continue  # not tested: "Stop now", or the whole test took too long
            res = got[k] or dict(status="error", answered=False)
            present[(r["alias"], u)] = res["status"]
            answered = answered or res.get("status") == "ok"  # a 404 alone says nothing of the line
            if res.get("speed"):
                speeds[host_of(u)] = max(res["speed"], speeds.get(host_of(u)) or 0)
            else:
                speeds.setdefault(host_of(u), None)

    if total and prep is not None:
        prep.count(0, total, title)
    run(first)
    if prep is None or not prep.stopped():
        run(second)
    for r in todo:
        r["tested"] = now
    result = judge(repos, present, speeds, answered, why, now)
    result["manual"] = bool(manual)
    result["asked"] = total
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
            # a speed only next to a server that gave this repository's file (not one measured elsewhere)
            rows.append(dict(url=u, host=host_of(u), status=st, speed=speeds.get(host_of(u)) if st == "ok" else None))
        best = max((s["speed"] or 0 for s in rows if s["status"] == "ok"), default=0)
        sure = r.get("sure", True)
        for s in rows:
            if not answered:
                s["verdict"] = "in"
            elif s["status"] == "missing" and not sure:
                s["verdict"] = "in"  # zypper's metadata may be the old one: its file may be gone from good mirrors
            elif s["status"] == "missing":
                s["verdict"] = "missing"
            elif s["status"] != "ok":
                s["verdict"] = "error"
            elif s["speed"] and best and s["speed"] * SLOWER < best:
                s["verdict"], s["times"] = "slow", max(SLOWER, round(best / s["speed"]))
            else:
                s["verdict"] = "in"
        if not r["base"] and rows and not any(s["verdict"] == "in" for s in rows):
            for s in rows:  # without its own address, zypper would have nothing to download from
                s["verdict"] = "in"
                s.pop("times", None)
        own = [dict(url=r["base"], host=host_of(r["base"]), status="", speed=None, verdict="always")] \
            if r["base"] else []
        out.append(dict(alias=r["alias"], name=r["name"], probe=r["probe"], servers=own + rows,
                        tested=r.get("tested", now if now is not None else time.time())))
    return dict(when=time.time() if now is None else now, why=why, answered=answered, repos=out,
                version=1)


def counts(result):
    """(servers tested, servers left aside) of a result."""
    rows = [s for r in result.get("repos", []) for s in r.get("servers", []) if s.get("verdict") != "always"]
    return len(rows), sum(1 for s in rows if s.get("verdict") != "in")


def best_speed(result):
    """The speed of the fastest server that gave its file in a test (bytes per second), 0 when none did."""
    return max((s.get("speed") or 0 for r in (result or {}).get("repos", []) for s in r.get("servers", [])
                if s.get("status") == "ok"), default=0)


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
        return _("it does not answer, or answers with an error")
    if s.get("status") == "missing":  # zypper's list was not today's (or no server answered): not left aside
        return _("it does not have the file of this computer's list; zypper may use it")
    if s.get("status") and s.get("status") != "ok":
        return _("it did not answer; zypper may use it")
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
    """The last test, or None. A file of another shape (an older version, broken by hand) is read as far as it
    makes sense: never something the window cannot show."""
    try:
        with open(path or _cache_file(), encoding="utf-8") as f:
            r = json.load(f)
    except (OSError, ValueError, RecursionError):
        return None
    if not isinstance(r, dict) or not isinstance(r.get("repos"), list) \
            or not isinstance(r.get("when", 0), (int, float)) or isinstance(r.get("when"), bool):
        return None
    repos = []
    for o in r["repos"]:
        if not isinstance(o, dict) or not isinstance(o.get("alias"), str) or not isinstance(o.get("servers"), list):
            continue
        servers = [s for s in o["servers"] if isinstance(s, dict) and isinstance(s.get("url"), str)
                   and isinstance(s.get("verdict"), str) and isinstance(s.get("speed") or 0, (int, float))]
        for s in servers:
            s["host"] = s["host"] if isinstance(s.get("host"), str) else host_of(s["url"])
            if not isinstance(s.get("times", 0), (int, float)):
                s.pop("times")
        o = dict(o, servers=servers, name=o["name"] if isinstance(o.get("name"), str) else o["alias"])
        if not isinstance(o.get("tested", 0), (int, float)):
            o.pop("tested")
        repos.append(o)
    return dict(r, repos=repos, why=r["why"] if isinstance(r.get("why"), str) else "",
                answered=bool(r.get("answered", True)), manual=bool(r.get("manual", False)), when=r.get("when", 0))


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
        if "--" in rest:
            rest = rest[:rest.index("--")]
        shorts = "".join(x[1:] for x in rest if x.startswith("-") and not x.startswith("--"))
        dry = "--dry-run" in rest or ("D" in shorts and sub not in ("source-install", "si"))  # si: -D no build deps
        if not dry:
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
        st.min_speed_set = _set_minimum(prep, st.mirrors_result)
        return args

    st.prepare = prepare
    st.band_title = _("Test the servers")
    st.band_cmd = _("Zypp Desk · 1 MiB from each server")
    st.mirrors_result = None
    st.min_speed_set = None  # the minimum download speed it gave the downloads after it (bytes per second)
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


QUEUE_NAMES = 10  # the queue tests the servers when it installs at least this many packages by name


def worth_it(steps):
    """For the queue: a test of a few seconds and a few MiB pays when it downloads a lot (an update, a patch, many
    packages), not for one package."""
    from .runner import zypper_subcommand
    names = 0
    for st in steps:
        if not downloads([st]):
            continue
        a = list(st.args)
        sub = zypper_subcommand(a)
        if sub not in ("install", "in"):
            return True  # update, dup, patch, inr, source-install
        names += sum(1 for x in a[a.index(sub) + 1:] if not x.startswith("-") and not x.endswith(".rpm"))
    return names >= QUEUE_NAMES


def insert_for_queue(steps, settings, why=""):
    """insert() for "Apply the queue": only when it is worth it, and never when it would ask for the password once
    more (a step that asks every time would no longer go together with the others: runner.batch_end)."""
    from .runner import password_asks
    if not worth_it(steps):
        return list(steps)
    out = insert(steps, settings, None, why)
    if len(out) != len(steps) and password_asks(out, False) > password_asks(list(steps), False):
        return list(steps)
    return out


def automatic_minimum(result, connections=None):
    """The minimum download speed for the downloads right after this test (bytes per second), or None for none: the
    highest of zyppconf.MIN_SPEEDS that leaves twice the room twice over:
    - to every repository: half the speed of the fastest server it still uses (the slowest repository decides);
    - to the line: half of what the fastest server gave, shared by the files libzypp downloads at once (on a slow
      line, each connection gets its part).
    A server that stays slower for a minute (libzypp's download.min_download_speed_time) is left for the next one
    of the list, also one that a redirection sends a file to (download.opensuse.org sends files to any mirror). If
    every server is slower, the runner downloads once more without it (runner.Runner._slow_again)."""
    from . import zyppconf
    if not result or not result.get("answered"):
        return None
    bests = []
    for r in result.get("repos", []):
        best = max((s.get("speed") or 0 for s in r.get("servers", [])
                    if s.get("status") == "ok" and s.get("verdict") == "in"), default=0)
        if best:
            bests.append(best)
    if not bests:
        return None
    limit = min(min(bests) / 2, max(bests) / (2 * max(1, connections or zyppconf.connections())))
    fits = [int(v) for v in zyppconf.MIN_SPEEDS if v != "0" and int(v) <= limit]
    return fits[-1] if fits else None


def _set_minimum(prep, result):
    """After the test: the minimum download speed of the zypper steps after it that download (Step.min_speed: the
    helper writes it in zypp.conf only while that zypper runs), unless zypp.conf already has one of yours.
    Returns it, or None."""
    from . import zyppconf
    if result is None or prep.stopped() or zyppconf.minimum_speed():
        return None
    value = automatic_minimum(result)
    if not value:
        return None
    later = [st for st in prep.later_steps() if downloads([st])]
    if not later:
        return None
    for st in later:
        st.min_speed = value
    result["min_speed"] = value  # for the results window, and Settings › Downloads
    try:
        save(result)
    except OSError:
        pass
    prep.say(_("Minimum speed for this download: {speed}. A server that stays slower for a minute is left for the "
               "next one; if every server is that slow, Zypp Desk downloads once more without a minimum.").format(
        speed=_kb(value)))
    return value


def _minimum_note(prep, result):
    """When zypp.conf has a minimum download speed and the fastest server of this test was not even twice as fast,
    the connection may be slower than it: if it stays so, zypper stops the download (nothing is installed)."""
    from . import zyppconf
    minimum, best = zyppconf.minimum_speed(), best_speed(result)
    if minimum and best and best < 2 * minimum:
        result["slow_line"] = dict(minimum=minimum, best=best)
        prep.say(_("Careful: zypp.conf has a minimum download speed of {minimum} (download.min_download_speed), "
                   "and the fastest server gave {best} in this test. If the connection stays this slow, zypper stops "
                   "the download and installs nothing.").format(minimum=_kb(minimum), best=_kb(best)))


def _kb(bps):
    return _("{speed} kB/s").format(speed=round(bps / 1e3))


kb_text = _kb  # a minimum speed in words (always whole kB/s)


def _prepare(prep, only, why):
    """(the helper's arguments or None, the result or None)."""
    tested_repos = repositories(only)
    if not tested_repos:
        prep.say(_("Zypp Desk: none of these repositories has a list of servers to test."))
        return None, None
    result = test(only, prep, why)
    if prep.stopped():
        return None, result
    if not result.get("asked"):
        oldest = min((r.get("tested", result["when"]) for r in result["repos"]), default=result["when"])
        prep.say(_("Zypp Desk uses the test of {time} (less than 15 minutes ago).").format(
            time=time.strftime("%H:%M", time.localtime(oldest))))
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
    _minimum_note(prep, result)
    if not out:
        prep.say(ngettext("The server answered well: zypper uses it.",
                          "The {n} servers answered well: zypper uses them all.", tested).format(n=tested))
        return None, result
    # what is in libzypp's lists now (zypper may have downloaded one again since the test)
    lists = {}
    args = []
    for alias, url in out:
        if alias not in lists:
            lists[alias] = set(_mirror_list(os.path.join(RAW, alias, "mirrorlist")))
        if url in lists[alias] and len(args) < 2 * MAX_DROPS:  # the rest stay (a rare list of hundreds)
            args += [alias, url]
    return args or None, result
