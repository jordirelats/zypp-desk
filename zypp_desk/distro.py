# SPDX-License-Identifier: GPL-3.0-or-later
"""Which openSUSE the computer this window looks after is (host.py): Tumbleweed, Slowroll, Leap (with its version)
or another one, from its /etc/os-release, read once.

What changes with it (the rest of Zypp Desk is the same everywhere):
- Tumbleweed and Slowroll are updated with 'zypper dup'. Slowroll is Tumbleweed published about once a month: its
  new versions come out once a month, and the words say Slowroll.
- Leap is never updated with dup: its fixes come as patches ('zypper patch'), and 'zypper update' brings the rest
  (routine.LEAP_ROUTINE). dup is only for moving to a new Leap version, with 'zypper --releasever=<new>'
  (check_new_leap, move_steps): zypper reads the repositories of the new version wherever their address says
  $releasever.
- Any other system (MicroOS, SUSE Linux Enterprise, one that cannot be read) keeps what Zypp Desk does on
  Tumbleweed.

On this computer reading /etc/os-release takes no time; on another computer it is a call over ssh, so the window
reads it in a thread (current()) and, until it is known there, does what it does on Tumbleweed (kind()).
"""

import os
import re
import threading
import time

from . import host

TUMBLEWEED, SLOWROLL, LEAP, OTHER = "tumbleweed", "slowroll", "leap", "other"
OS_RELEASE = "/etc/os-release"
REPOS_D = "/etc/zypp/repos.d"

_lock = threading.Lock()
_known = {}  # {"" for this computer, or the other computer's ssh destination: parse()}


def parse(text):
    """dict(kind, version, id, name) from the text of an os-release file. kind: TUMBLEWEED, SLOWROLL, LEAP or
    OTHER; version: VERSION_ID ('16.0' on Leap, '20261128' on Tumbleweed); name: PRETTY_NAME (or NAME)."""
    fields = {}
    for line in (text or "").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        key, sep, value = line.partition("=")
        if sep:
            fields[key.strip()] = value.strip().strip("\"'")
    ident = fields.get("ID", "").lower()
    if "slowroll" in ident:
        kind = SLOWROLL
    elif "tumbleweed" in ident:
        kind = TUMBLEWEED
    elif ident == "opensuse-leap":  # not Leap Micro ('opensuse-leap-micro'): it updates in its own way
        kind = LEAP
    else:
        kind = OTHER
    return dict(kind=kind, version=fields.get("VERSION_ID", ""), id=ident,
                name=fields.get("PRETTY_NAME") or fields.get("NAME", ""))


def _read_os_release():
    """The text of /etc/os-release of the computer this window looks after, '' when it cannot be read. (The tests
    replace it.)"""
    try:
        return host.read_text(OS_RELEASE, encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _key():
    return host.target()["dest"] if host.is_remote() else ""


def current():
    """parse() of the computer this window looks after, read once and then kept. On another computer it is a call
    over ssh: call it in a thread. A file that cannot be read is not kept (the next call tries again)."""
    key = _key()
    with _lock:
        info = _known.get(key)
    if info is not None:
        return info
    text = _read_os_release()
    info = parse(text)
    if not text:
        return info
    with _lock:
        return _known.setdefault(key, info)


def peek():
    """What current() read, or None when it has not read it yet."""
    with _lock:
        return _known.get(_key())


def reset():
    """Forget what was read (after moving to a new Leap version, the file says another version)."""
    with _lock:
        _known.pop(_key(), None)


def kind():
    """TUMBLEWEED, SLOWROLL, LEAP or OTHER. The window's own thread never waits for another computer: until a
    thread has read it there (current()), '' (Zypp Desk then does what it does on Tumbleweed)."""
    info = peek()
    if info is None and (not host.is_remote() or threading.current_thread() is not threading.main_thread()):
        info = current()
    return info["kind"] if info else ""


def version():
    """VERSION_ID ('16.0'), '' when it is not known."""
    info = peek()
    if info is None and (not host.is_remote() or threading.current_thread() is not threading.main_thread()):
        info = current()
    return info["version"] if info else ""


def short_name():
    """How texts call this system: "Tumbleweed", "Slowroll" or "Leap 16.0"."""
    which = kind()
    return "Slowroll" if which == SLOWROLL else f"Leap {version()}".strip() if which == LEAP else "Tumbleweed"


def here(text):
    """A text that says Tumbleweed, for this system: the name is the same in every language."""
    return text.replace("Tumbleweed", short_name())


def obs_target():
    """What the openSUSE Build Service and COPR call this system: dict(project (the one that packages for it are built
    against), folders (of download.opensuse.org/repositories/<project>/, the usual one first), copr (how its COPR chroots
    begin, or None when it has none))."""
    which, ver = kind(), version()
    if which == SLOWROLL:
        return dict(project="openSUSE:Slowroll", folders=("openSUSE_Slowroll",), copr=None)
    if which == LEAP and VERSION_RE.fullmatch(ver):
        return dict(project=f"openSUSE:Leap:{ver}", folders=(ver, f"openSUSE_Leap_{ver}"), copr=f"opensuse-leap-{ver}-")
    return dict(project="openSUSE:Factory", folders=("openSUSE_Tumbleweed", "openSUSE_Factory"), copr="opensuse-tumbleweed-")


def is_for_this(built_for):
    """A folder of the Build Service (or the project of openSUSE's own packages) is for this system: openSUSE_Tumbleweed,
    16.0, openSUSE_Leap_16.0, openSUSE:Backports:SLE-16.0, SUSE:SLE-15-SP6:Update…"""
    text = built_for or ""
    which, ver = kind(), version()
    if which == SLOWROLL:
        return "Slowroll" in text
    if which == LEAP and VERSION_RE.fullmatch(ver):
        major, minor = ver.split(".")
        return bool(re.search(rf"(^|[^0-9.]){re.escape(ver)}($|[^0-9.])|SLE[-_ ]?{major}[-_]SP{minor}($|[^0-9])", text))
    return "Tumbleweed" in text or "Factory" in text


# ------------------------------------------------------------------ a new Leap version
# The folders of download.opensuse.org/distribution/leap/ are the versions whose repositories exist (a folder can
# appear while that version is still a beta). get.opensuse.org says which ones are released ("Stable") and which
# no longer get updates ("EOL"): a version is offered only when both say so.
LEAP_INDEX = "https://download.opensuse.org/distribution/leap/"
DISTRIBUTIONS = "https://get.opensuse.org/api/v0/distributions.json"
_FOLDER = re.compile(r'href="(?:\./|/distribution/leap/)?(\d{1,3}\.\d{1,2})/"')
VERSION_RE = re.compile(r"[1-9][0-9]{0,2}\.[0-9]{1,2}")  # a Leap version: 15.6, 16.0, 16.1
RELEASED = {"stable", "maintained", "current", "supported"}
CHECK_EVERY_S = 6 * 3600
_checked = {}  # {(computer, version): (time.monotonic(), result)}


def version_key(v):
    """A Leap version for sorting: 42.1–42.3 came before 15.0."""
    major, minor = (int(x) for x in v.split("."))
    return (14 if major == 42 else major, minor)


def newer_leap(current_version, folders, states):
    """The Leap version to move to, or None. current_version: '16.0'; folders: the versions on
    download.opensuse.org; states: {version: state} from get.opensuse.org. Offered: a version newer than yours that
    is released and has its folder. A newer one of the same main version (16.0 → 16.1) comes first; else the newest
    of the next main version (15.6 → 16.x). dict(version, current, major (True when the main version changes), eol
    (True when yours no longer gets updates))."""
    if not VERSION_RE.fullmatch(current_version or ""):
        return None
    mine = version_key(current_version)
    states = {str(k): str(v or "").strip().lower() for k, v in (states or {}).items()}
    newer = sorted({v for v in folders or () if VERSION_RE.fullmatch(v) and version_key(v) > mine
                    and states.get(v) in RELEASED}, key=version_key)
    if not newer:
        return None
    same = [v for v in newer if version_key(v)[0] == mine[0]]
    if same:
        target = same[-1]
    else:
        next_major = version_key(newer[0])[0]
        target = [v for v in newer if version_key(v)[0] == next_major][-1]
    return dict(version=target, current=current_version, major=version_key(target)[0] != mine[0],
                eol=states.get(current_version) == "eol")


def leap_releases(get=None):
    """(the version folders of download.opensuse.org/distribution/leap/, {version: state} from get.opensuse.org).
    Network, https only; raises online.SearchError or ValueError when a service does not answer as expected."""
    import json
    from . import online
    get = get or online._get
    listing = get(LEAP_INDEX, accept="text/html", limit=512 * 1024).decode("utf-8", "replace")
    folders = sorted(set(_FOLDER.findall(listing)))
    data = json.loads(get(DISTRIBUTIONS, accept="application/json", limit=512 * 1024).decode("utf-8", "replace"))
    states = {}
    for entry in data.get("Leap") or []:
        if isinstance(entry, dict) and VERSION_RE.fullmatch(str(entry.get("version") or "")):
            states[str(entry["version"])] = str(entry.get("state") or "")
    return folders, states


def check_new_leap(current_version=None):
    """newer_leap() for the Leap of the computer this window looks after, asked of the network at most every
    CHECK_EVERY_S; None when there is none, it is not Leap, or a service does not answer (nothing is said then).
    In a thread."""
    current_version = current_version if current_version is not None else version()
    if kind() != LEAP or not VERSION_RE.fullmatch(current_version or ""):
        return None
    key = (_key(), current_version)
    with _lock:
        got = _checked.get(key)
    if got and time.monotonic() - got[0] < CHECK_EVERY_S:
        return got[1]
    try:
        folders, states = leap_releases()
    except Exception:  # no network, a service that changed: the page stays as it is
        return None
    found = newer_leap(current_version, folders, states)
    with _lock:
        _checked[key] = (time.monotonic(), found)
    return found


def repos_fixed_to(old_version, repos_d=REPOS_D):
    """[(alias, name, address)] of the enabled repositories whose address has `old_version` written in it instead of
    $releasever: zypper --releasever only changes $releasever, so after the move they would still give packages
    for the old version. Read on the computer this window looks after (the files are readable by everyone)."""
    if not VERSION_RE.fullmatch(old_version or ""):
        return []
    written = re.compile(r"(?<![0-9.])" + re.escape(old_version) + r"(?![0-9])")
    return [(alias, name, url) for alias, name, url, _kind in _enabled_repos(repos_d)
            if "releasever" not in url and written.search(url)]


def _enabled_repos(repos_d=REPOS_D):
    """[(alias, name, address, "baseurl" | "mirrorlist" | "metalink")] of the enabled repositories, as their files
    say them (with $releasever still written). Read on the computer this window looks after."""
    try:
        files = sorted(os.path.join(repos_d, f) for f in host.listdir(repos_d) if f.endswith(".repo"))
        texts = host.read_many(files)  # in one go (on another computer, one call)
    except OSError:
        return []
    out = []
    for path in files:
        data = texts.get(path)
        if data is None:
            continue
        for block in re.split(r"(?m)^\s*\[", data.decode("utf-8", "replace"))[1:]:
            alias, _sep, body = block.partition("]")
            fields = {}
            for line in body.splitlines():
                k, sep, v = line.partition("=")
                if sep and k.strip().lower() not in fields:
                    fields[k.strip().lower()] = v.strip()
            if fields.get("enabled", "1").lower() not in ("1", "yes", "true", "on"):
                continue
            kind_ = next((k for k in ("baseurl", "mirrorlist", "metalink") if fields.get(k)), "")
            if kind_:
                out.append((alias.strip(), fields.get("name") or alias.strip(), fields[kind_], kind_))
    return out


def at_version(url, version, arch="x86_64"):
    """A repository's address as zypper --releasever=version reads it."""
    major, _dot, minor = version.partition(".")
    for var, val in (("releasever_major", major), ("releasever_minor", minor), ("releasever", version),
                     ("basearch", arch), ("arch", arch)):
        url = url.replace("${" + var + "}", val).replace("$" + var, val)
    return url


def _not_found(url, timeout=10):
    """True when the server says that this repository does not exist (404 or 410 for its repodata/repomd.xml). No
    answer, or any other answer: False, because nobody knows. Asked over https whatever the address says (openSUSE's
    own are written with http on a Leap): an answer that anybody on the network could forge must not get a repository
    disabled. A server without https says nothing."""
    import urllib.error
    import urllib.parse
    import urllib.request
    from . import websources
    try:
        parts = urllib.parse.urlsplit(url)
        plain = parts.scheme.lower() == "http"
        if parts.scheme.lower() not in ("http", "https") or not parts.hostname or parts.username or (plain and parts.port):
            return False
    except ValueError:
        return False
    target = urllib.parse.urlunsplit(("https", parts.netloc, parts.path.rstrip("/") + "/repodata/repomd.xml", parts.query, ""))
    for method in ("HEAD", "GET"):
        req = urllib.request.Request(target, method=method, headers={"User-Agent": websources.USER_AGENT})
        try:
            with websources.https_open(req, timeout=timeout) as r:
                r.read(1)
            return False
        except urllib.error.HTTPError as e:
            if e.code in (404, 410):
                return True
            if method == "HEAD" and e.code in (400, 403, 405, 406, 501):
                continue  # (a server that only refuses HEAD)
            return False
        except (OSError, ValueError):
            return False
    return False


def repos_missing_in(new_version, repos_d=REPOS_D, not_found=None):
    """[(alias, name, the address for new_version)] of the enabled repositories that follow the version ($releasever in
    a baseurl) and that do not exist for new_version: with one of them enabled, zypper's refresh fails and the dup
    after it refuses to start (Leap 16 has no update repositories of its own, for example). Network, a few at a time;
    in a thread."""
    if not VERSION_RE.fullmatch(new_version or ""):
        return []
    try:
        arch = host.machine() or "x86_64"
    except OSError:
        arch = "x86_64"
    asked = [(alias, name, at_version(url, new_version, arch)) for alias, name, url, kind_ in _enabled_repos(repos_d)
             if kind_ == "baseurl" and "releasever" in url]
    if not asked:
        return []
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=6) as pool:
        gone = list(pool.map(not_found or _not_found, [url for _a, _n, url in asked]))
    return [row for row, is_gone in zip(asked, gone) if is_gone]


# The helper (zypp-desk-helper, the part that runs as root) accepts --releasever from this version on.
RELEASEVER_HELPER = (0, 8, 0)


def helper_takes_releasever(helper_version):
    """True when the installed helper (its VERSION, runner.helper_version()) lets zypper run with --releasever."""
    m = re.match(r"(\d+)\.(\d+)\.(\d+)", helper_version or "")
    return bool(m) and tuple(int(x) for x in m.groups()) >= RELEASEVER_HELPER


def move_steps(new_version, disable=()):
    """The two commands that move a Leap to new_version: the repositories read for it, then everything moved to it
    (downloaded whole first: if a download fails, nothing is installed), the second one only if the first worked.
    -n: nobody can answer in the middle; with a decision to make, zypper stops without changing anything.
    disable: the aliases of the repositories that do not exist for new_version (repos_missing_in), disabled first."""
    from .runner import Step
    if not VERSION_RE.fullmatch(new_version or ""):
        raise ValueError(f"not a Leap version: {new_version!r}")
    rv = f"--releasever={new_version}"
    first = [Step("zypper", ["-n", "modifyrepo", "--disable", "--", *disable], cond="always")] if disable else []
    return first + [Step("zypper", [rv, "-n", "-v", "refresh"], cond="success" if first else "always"),
                    Step("zypper", [rv, "-n", "-v", "dup", "--download-in-advance", "--auto-agree-with-licenses"],
                         cond="success")]
