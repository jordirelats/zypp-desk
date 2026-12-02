# SPDX-License-Identifier: GPL-3.0-or-later
"""What the new Tumbleweed brings and how it goes (Updates, under the routine; maquetes falten-v1-B, C and D).

Only on Tumbleweed (/etc/os-release says ID=opensuse-tumbleweed). The version you have is its VERSION_ID (20261128).
The new one is the one your repositories will give you: the candidate of the package openSUSE-release, which zypper
knows without the network (`zypper info`, as of the last refresh). When that cannot be told (no repository has the
package), it is the newest Changes.<date>.txt of https://download.opensuse.org/tumbleweed/iso/.

What it brings: openSUSE publishes, with each version, a file Changes.<date>.txt that starts with the list "Packages
changed:" (a name, and "(version before -> new version)" when the version changed). Every version after yours up to
the new one is read and they are joined: for a package that changes several times, the first version before and the
last one after. Only that list is kept, in ~/.cache/zypp-desk/tumbleweed/ (the rest of the file is the changelog; a
published file never changes, so it is never asked for again).

How it goes: the bugs of the product openSUSE Tumbleweed reported in Bugzilla since the day of the new version, from
its public REST API (no account), kept an hour. A bug reported does not mean it happens to you: it only helps to
decide whether to wait a day. (The site that scored each version, review.tumbleweed.boombatower.com, stopped in July
2021.)

The system (/etc/os-release, zypper) is the computer this window looks after (host.py); the network and the cache are
this computer's and this user's. Nothing here changes anything.
"""

import datetime as dt
import json
import re
import subprocess
import threading
import time
import urllib.error
import urllib.parse
from concurrent.futures import ThreadPoolExecutor

from . import backend, host, online
from .i18n import _

OS_RELEASE = "/etc/os-release"
TUMBLEWEED_IDS = ("opensuse-tumbleweed",)
RELEASE_PACKAGE = "openSUSE-release"
ISO = "https://download.opensuse.org/tumbleweed/iso/"
BUGZILLA = "https://bugzilla.opensuse.org"
PRODUCT = "openSUSE Tumbleweed"

LISTING_TTL = 3600  # the list of versions changes when a new one is published
BUGS_TTL = 3600
BUGS_LIMIT = 200
MAX_FILES = 31  # at most this many versions are read (a month of Tumbleweed); older ones are not counted
FETCHERS = 4
LISTING_MAX = 4 * 1024 * 1024
CHANGES_MAX = 32 * 1024 * 1024  # a whole rebuild has a long changelog; only its first list is kept
BUGS_MAX = 4 * 1024 * 1024
KEEP_DAYS = 120  # what is kept in the cache and not used for this long goes away

CRITICAL = ("Blocker", "Critical")
SERIOUS = ("Major",)
SEVERITY_ORDER = {"Blocker": 0, "Critical": 1, "Major": 2, "Normal": 3, "Minor": 4, "Enhancement": 5}
NOT_A_BUG = ("DUPLICATE", "INVALID")  # closed as the same as another one, or as no bug at all

# the packages that say most about a version, the most important first: (key, source package names). The Changes
# files name source packages. Only the first package of each key counts as important.
IMPORTANT = (
    ("kernel", r"kernel-source"),
    ("plasma", r"plasma6-workspace|plasma6-desktop|plasma5-workspace"),
    ("gnome", r"gnome-shell"),
    ("frameworks", r"kf6-kcoreaddons"),
    ("qt", r"qt6-base"),
    ("mesa", r"Mesa"),
    ("firefox", r"MozillaFirefox"),
    ("libreoffice", r"libreoffice"),
    ("glibc", r"glibc"),
    ("systemd", r"systemd"),
    ("gcc", r"gcc\d*"),
    ("zypper", r"zypper|libzypp"),
    ("grub", r"grub2"),
    ("pipewire", r"pipewire"),
    ("openssl", r"openssl-3"),
)
_IMPORTANT_RE = [(key, re.compile(rf"(?:{names})")) for key, names in IMPORTANT]
# families of packages that change together: the rest of the list says "Qt 6.12.1" instead of 19 names
FAMILIES = {"qt6": "qt", "kf6": "frameworks", "plasma6": "plasma"}

DATE_RE = re.compile(r"\d{8}")
_HEAD_RE = re.compile(r"^(\S.*?):\s*$")
_ITEM_RE = re.compile(r"^\s+(\S+)(?:\s+\((.*)\))?\s*$")
_LIST_RE = re.compile(r"(?m)^(Packages\s+\w+|New\s+packages|Removed\s+packages|Deleted\s+packages|"
                      r"Added\s+packages):\s*$")
_tidied = False
_busy = threading.Lock()  # one reader of the network at a time: two looks at once would ask twice


def friendly_names():
    """{key: "the kernel {version}"}: how the band names an important package (each language with its article)."""
    return {
        "kernel": _("the kernel {version}"),
        "plasma": _("Plasma {version}"),
        "gnome": _("GNOME {version}"),
        "frameworks": _("KDE Frameworks {version}"),
        "qt": _("Qt {version}"),
        "mesa": _("Mesa {version}"),
        "firefox": _("Firefox {version}"),
        "libreoffice": _("LibreOffice {version}"),
        "glibc": _("glibc {version}"),
        "systemd": _("systemd {version}"),
        "gcc": _("GCC {version}"),
        "zypper": _("zypper {version}"),
        "grub": _("GRUB {version}"),
        "pipewire": _("PipeWire {version}"),
        "openssl": _("OpenSSL {version}"),
    }


def friendly(key, version=""):
    """'the kernel 7.3.6' ('the kernel' without a version)."""
    text = friendly_names().get(key, key + " {version}")
    return " ".join(text.format(version=version or "").split())


# ------------------------------------------------------------------ the versions
def valid_date(text):
    """True for a version of Tumbleweed: a real day written YYYYMMDD."""
    if not DATE_RE.fullmatch(text or ""):
        return False
    try:
        dt.datetime.strptime(text, "%Y%m%d")
    except ValueError:
        return False
    return True


def when(version):
    """The day of a version (20261130 → 2026-11-30)."""
    return dt.datetime.strptime(version, "%Y%m%d").date()


def days_old(version, today=None):
    """How many days ago the version came out (0 today; never less than 0, whatever the clock says)."""
    return max(0, ((today or dt.date.today()) - when(version)).days)


def os_release():
    """The fields of /etc/os-release of the computer this window looks after ({} when it cannot be read)."""
    out = {}
    try:
        text = host.read_text(OS_RELEASE, encoding="utf-8", errors="replace")
    except (OSError, ValueError):
        return out
    for line in text.splitlines():
        k, sep, v = line.strip().partition("=")
        if sep and k and not k.startswith("#"):
            out[k] = v.strip().strip("\"'")
    return out


def release_version(edition):
    """'20261130' from an edition of openSUSE-release ('20261130-4428.1'), or None."""
    v = (edition or "").split(":", 1)[-1].split("-", 1)[0].strip()
    return v if valid_date(v) else None


def candidate():
    """The version of Tumbleweed your repositories will give you (the candidate of openSUSE-release, as of the last
    refresh; zypper chooses it as an update would: priorities, then versions), or None when no repository has it or
    zypper cannot be asked. Read-only, no network."""
    try:
        d = backend.info(RELEASE_PACKAGE)
    except (OSError, subprocess.SubprocessError, backend.ZypperError):
        return None
    repo = (d.get("Repository") or "").strip()
    if not repo or repo in ("@System", "(System Packages)"):
        return None  # only the installed one: no repository has it
    return release_version(d.get("Version", ""))


def local_stamp():
    """What makes the candidate change: the installed version (os-release), a refresh of the repositories, the
    repositories themselves. While it is the same, zypper is not asked again (each zypper loads every repository)."""
    out = []
    for path in (OS_RELEASE, backend.REPOS_D):
        try:
            out.append(host.stat(path).st_mtime)
        except OSError:
            out.append(None)
    try:
        out.append(backend.repos_refreshed_at())
    except OSError:
        out.append(None)
    t = host.target()
    out.append(t["dest"] if t else "")
    return tuple(out)


def find_new(last=None):
    """Whether there is a newer Tumbleweed than yours. None when this is not Tumbleweed (or its version cannot be
    read); otherwise dict(mine, new (None when there is nothing newer), source ("repos": what your repositories will
    give you; "web": the newest published, when the repositories cannot tell), candidate, stamp).

    last: the previous answer. When nothing changed on the computer since (local_stamp), its candidate is used
    without asking zypper again."""
    osr = os_release()
    if osr.get("ID") not in TUMBLEWEED_IDS:
        return None
    mine = osr.get("VERSION_ID", "")
    if not valid_date(mine):
        return None
    stamp = local_stamp()
    if last and last.get("stamp") == stamp and None not in stamp[:3]:
        cand = last.get("candidate")
    else:
        cand = candidate()
    out = dict(mine=mine, new=None, source="repos", candidate=cand, stamp=stamp)
    if cand is not None:
        if cand > mine:
            out["new"] = cand
        return out
    out["source"] = "web"
    try:
        listing = iso_listing()
    except (online.SearchError, OSError, ValueError):
        return out
    newer = [d for d in listing["dates"] if d > mine]
    if newer:
        out["new"] = max(newer)
    return out


# ------------------------------------------------------------------ the cache
def cache_dir():
    return online._cache_dir("tumbleweed")


def _read_json(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _write(path, text):
    try:
        tmp = path.with_name(path.name + ".part")
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(path)
    except OSError:
        pass  # a cache that cannot be written only means asking again next time


def tidy(now=None):
    """Remove what has not been used for KEEP_DAYS (lists of changes of old versions, old bug lists)."""
    now = now or time.time()
    try:
        files = list(cache_dir().iterdir())
    except OSError:
        return
    for p in files:
        try:
            if p.is_file() and now - p.stat().st_mtime > KEEP_DAYS * 86400:
                p.unlink()
        except OSError:
            pass


def _touch(path):
    try:
        path.touch()
    except OSError:
        pass


# ------------------------------------------------------------------ what it brings
def iso_listing(want=None, folder=""):
    """{"time", "dates" (the versions with a Changes.<date>.txt), "years" (the folders Changes.<year>/ that hold the
    older ones)} of ISO, or of one of those folders. Kept LISTING_TTL; a kept one that already names `want` is used
    however old (it only grows). Raises online.SearchError."""
    name = "listing.json" if not folder else f"listing-{folder.strip('/')}.json"
    path = cache_dir() / name
    now = time.time()
    kept = _read_json(path)
    if kept and isinstance(kept.get("dates"), list) and isinstance(kept.get("time"), (int, float)) \
            and (0 <= now - kept["time"] < LISTING_TTL or (want and want in kept["dates"])):
        return kept
    body = online._get(ISO + folder, accept="text/html", limit=LISTING_MAX)
    text = body.decode("utf-8", "replace")
    dates = sorted({d for d in re.findall(r'href="(?:\./)?Changes\.(\d{8})\.txt"', text) if valid_date(d)})
    years = sorted(set(re.findall(r'href="(?:\./)?Changes\.(\d{4})/"', text)))
    if not dates and not years:
        raise online.SearchError(_("The list of Tumbleweed versions cannot be read."))
    data = {"time": now, "dates": dates, "years": years}
    _write(path, json.dumps(data))
    return data


def _not_found(err):
    """True when the server answered that the file is not there (not when it could not be reached)."""
    cause = getattr(err, "__cause__", None)
    return isinstance(cause, urllib.error.HTTPError) and cause.code in (403, 404, 410)


def changes_head(date, base=ISO):
    """The start of Changes.<date>.txt, before its changelog ('=== Details ==='): the lists of packages. From the cache
    when it was read before (a published file never changes). Raises online.SearchError."""
    path = cache_dir() / f"Changes.{date}.txt"
    try:
        text = path.read_text(encoding="utf-8")
        if _LIST_RE.search(text):
            _touch(path)
            return text
    except OSError:
        pass
    body = online._get(base + f"Changes.{date}.txt", accept="text/plain", limit=CHANGES_MAX)
    head = body.decode("utf-8", "replace").replace("\r\n", "\n").split("\n=== Details", 1)[0]
    if not _LIST_RE.search(head):  # not a list of changes (a page of a portal, an error): not kept
        raise online.SearchError(_("The list of changes of {version} cannot be read.").format(version=date))
    _write(path, head.rstrip("\n") + "\n")
    return head


def _section(header):
    h = header.lower()
    if "changed" in h or "updated" in h:
        return "changed"
    if "new" in h or "added" in h:
        return "added"
    if "removed" in h or "deleted" in h or "dropped" in h:
        return "removed"
    return None


def parse_changes(text):
    """The packages of a Changes file: [dict(name, old, new, kind "changed"/"added"/"removed")], in its order.
    "Packages changed:" lists "  name" or "  name (old -> new)"; a section of new or removed packages, when a file
    has one, counts too."""
    rows, kind = [], None
    for line in (text or "").splitlines():
        if line.startswith("==="):
            break
        m = _HEAD_RE.match(line)
        if m and not line[:1].isspace():
            kind = _section(m.group(1))
            continue
        if not kind or not line.strip():
            continue
        m = _ITEM_RE.match(line)
        if not m or not online.RPM_NAME_RE.fullmatch(m.group(1)):
            continue
        old, new = "", ""
        inside = (m.group(2) or "").strip()
        if "->" in inside:
            old, _sep, new = (x.strip() for x in inside.partition("->"))
        elif inside:
            new = inside
        rows.append(dict(name=m.group(1), old=old[:80], new=new[:80], kind=kind))
    return rows


_KINDS = {("added", "removed"): None,  # came and went between yours and the new one: you never get it
          ("added", "changed"): "added", ("added", "added"): "added",
          ("changed", "removed"): "removed", ("removed", "removed"): "removed",
          ("removed", "added"): "changed", ("removed", "changed"): "changed",
          ("changed", "changed"): "changed", ("changed", "added"): "changed"}


def merge(lists):
    """Join the packages of several versions, the oldest first: one row per package, with the first version before
    and the last one after."""
    out = {}
    for rows in lists:
        for r in rows:
            m = out.get(r["name"])
            if m is None:
                out[r["name"]] = dict(r)
                continue
            if not m["old"] and r["old"] and m["kind"] != "added":
                m["old"] = r["old"]
            if r["new"]:
                m["new"] = r["new"]
            m["kind"] = _KINDS.get((m["kind"], r["kind"]), r["kind"])
    rows = []
    for m in out.values():
        if m["kind"] is None:
            continue
        if m["kind"] == "removed":
            m["new"] = ""
        rows.append(m)
    return rows


def importance(name):
    """(rank, key) of an important package, or None."""
    for rank, (key, rx) in enumerate(_IMPORTANT_RE):
        if rx.fullmatch(name):
            return rank, key
    return None


def order(rows):
    """The important packages first (the most important first, one per key), then the rest by name. Each row gets
    "important" (True/False) and "key"."""
    seen = set()
    for r in rows:
        imp = importance(r["name"]) if r["kind"] != "removed" else None
        r["key"] = imp[1] if imp else ""
        r["important"] = bool(imp) and imp[1] not in seen
        r["rank"] = imp[0] if imp else len(IMPORTANT)
        if r["important"]:
            seen.add(imp[1])
    return sorted(rows, key=lambda r: (not r["important"], r["rank"] if r["important"] else 0, r["name"].lower()))


def brings(info):
    """What the new version brings compared with yours. info: find_new()'s answer.

    dict(rows (order()), dates (the versions read, oldest first), urls (where each came from), missing (versions
    whose list could not be read: not published or not reachable), partial (True when the versions in between could
    not all be known: more than MAX_FILES, or the list of versions could not be read), first (the oldest version
    read)). Raises online.SearchError when nothing at all could be read."""
    global _tidied
    if not _tidied:
        _tidied = True
        tidy()
    mine, new = info["mine"], info["new"]
    dates, where, partial = [new], {new: ISO}, False
    try:
        listing = iso_listing(want=new)
        found = {d: ISO for d in listing["dates"]}
        # the versions of earlier years are in Changes.<year>/
        for y in listing.get("years") or []:
            if mine[:4] <= y < new[:4]:
                try:
                    sub = iso_listing(folder=f"Changes.{y}/")
                except online.SearchError:
                    partial = True
                    continue
                for d in sub["dates"]:
                    found.setdefault(d, ISO + f"Changes.{y}/")
        between = sorted(d for d in found if mine < d <= new)
        if new not in found:
            between.append(new)
        if len(between) > MAX_FILES:
            partial = True
            between = between[-MAX_FILES:]
        dates, where = between, {d: found.get(d, ISO) for d in between}
    except (online.SearchError, OSError, ValueError):
        partial = True  # only the new version itself
    down = threading.Event()

    def one(date):
        if down.is_set():
            return date, None, "failed"
        try:
            return date, parse_changes(changes_head(date, where[date])), None
        except online.SearchError as e:
            if not _not_found(e):
                down.set()  # the server does not answer: the other files are not asked for
            return date, None, "missing" if _not_found(e) else "failed"

    with _busy, ThreadPoolExecutor(max_workers=FETCHERS) as ex:
        got = list(ex.map(one, dates))
    read = [(d, rows) for d, rows, why in got if rows is not None]
    if not read and any(why == "failed" for _d, _r, why in got):
        raise online.SearchError(_("download.opensuse.org cannot be reached now."))
    return dict(rows=order(merge(rows for _d, rows in read)), dates=[d for d, _r in read],
                urls=[where[d] + f"Changes.{d}.txt" for d, _r in read],
                missing=[d for d, rows, _w in got if rows is None], partial=partial,
                first=read[0][0] if read else None, mine=mine, new=new)


# ------------------------------------------------------------------ how it goes
def bug_url(number):
    return f"{BUGZILLA}/show_bug.cgi?id={int(number)}"


def buglist_url(version):
    """The same list in Bugzilla, in the browser: the bugs of Tumbleweed reported since that day, serious first."""
    q = urllib.parse.urlencode({"product": PRODUCT, "chfield": "[Bug creation]",
                                "chfieldfrom": when(version).isoformat(), "chfieldto": "Now",
                                "order": "bug_severity,bug_id"}, quote_via=urllib.parse.quote)
    return f"{BUGZILLA}/buglist.cgi?{q}"


def bugs_query_url(version):
    q = urllib.parse.urlencode({"product": PRODUCT, "creation_time": when(version).isoformat() + "T00:00:00Z",
                                "include_fields": "id,summary,severity,priority,component,creation_time,status,"
                                                  "resolution",
                                "limit": str(BUGS_LIMIT)}, quote_via=urllib.parse.quote, safe=",:")
    return f"{BUGZILLA}/rest/bug?{q}"


def _clean_bug(b):
    """One bug of the answer with only what is shown, as plain short strings (it comes from the network)."""
    if not isinstance(b, dict):
        return None
    try:
        number = int(b.get("id"))
    except (TypeError, ValueError):
        return None
    if number <= 0:
        return None

    def s(k, n):
        v = b.get(k)
        return " ".join(v.split())[:n] if isinstance(v, str) else ""

    return dict(id=number, summary=s("summary", 300) or f"#{number}", severity=s("severity", 30) or "Normal",
                priority=s("priority", 30), component=s("component", 60), status=s("status", 30),
                resolution=s("resolution", 30), creation_time=s("creation_time", 25))


def summarize(raw):
    """dict(bugs (the serious first, then by number; not the duplicates and the ones that were no bug), critical
    and serious (how many), color "red" (critical or blocking ones), "orange" (serious ones) or "green", more (the
    answer was cut at BUGS_LIMIT))."""
    bugs = [b for b in raw if b.get("resolution", "").upper() not in NOT_A_BUG]
    bugs.sort(key=lambda b: (SEVERITY_ORDER.get(b["severity"], 3), b["id"]))
    critical = sum(b["severity"] in CRITICAL for b in bugs)
    serious = sum(b["severity"] in SERIOUS for b in bugs)
    return dict(bugs=bugs, critical=critical, serious=serious, more=len(raw) >= BUGS_LIMIT,
                color="red" if critical else "orange" if serious else "green")


def bugs(version, now=None):
    """The Tumbleweed bugs reported in Bugzilla since the day of `version` (summarize()), kept BUGS_TTL. Raises
    online.SearchError when Bugzilla cannot be asked."""
    now = now or time.time()
    path = cache_dir() / f"bugs-{version}.json"
    kept = _read_json(path)
    if kept and isinstance(kept.get("bugs"), list) and isinstance(kept.get("time"), (int, float)) \
            and 0 <= now - kept["time"] < BUGS_TTL:
        raw = [b for b in (_clean_bug(x) for x in kept["bugs"]) if b]
    else:
        body = online._get(bugs_query_url(version), accept="application/json", limit=BUGS_MAX)
        try:
            data = json.loads(body)
        except ValueError:
            raise online.SearchError(_("Bugzilla sent an answer that cannot be read.")) from None
        if not isinstance(data, dict) or data.get("error") or not isinstance(data.get("bugs"), list):
            raise online.SearchError(_("Bugzilla sent an answer that cannot be read."))
        raw = [b for b in (_clean_bug(x) for x in data["bugs"]) if b]
        _write(path, json.dumps({"time": now, "bugs": raw}))
    out = summarize(raw)
    out["version"] = version
    return out
