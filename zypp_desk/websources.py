# SPDX-License-Identifier: GPL-3.0-or-later
"""Web sources: packages installed from RPM files downloaded from a web site.

zypper cannot know that a new version of a program exists if its RPM came from a folder. A web source says
where to look and which file to take:

- "github": the latest release of a GitHub project; GitHub publishes the SHA-256 of each file. A project that
  publishes several programs (tags such as "web-v…", "desktop-v…") is followed with a tag prefix: the newest
  release whose tag starts with it, and the version is what follows the prefix.
- "url": a fixed address that always gives the latest file (some vendors offer one). The version is read
  from the address it redirects to, when it has one.
- "page": a download page; the newest link that matches a pattern is taken.
  A .zip with an RPM inside is opened.
- "manual": not followed; only a note (packages made on this computer, pages that cannot be read).

When the version cannot be read from the address, Zypp Desk remembers which file it saw last
(its ETag, or its date and size) and says when it changes; downloading it tells the version.

Downloads go to a private folder (~/.cache/zypp-desk/downloads), are checked (SHA-256 when it is
published, the package name, the rpm signature) and move to the source's folder (usually the folder
that is already a local zypper repository) once they are installed.

The list lives in ~/.config/zypp-desk/web-sources.json.
"""

import hashlib
import http.client
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from email.utils import parsedate_to_datetime
from pathlib import Path

from . import VERSION
from .backend import ENV_C, vercmp
from .i18n import _, ngettext

API = "https://api.github.com/repos/{repo}/releases/latest"
RELEASES = "https://api.github.com/repos/{repo}/releases?per_page=100"  # newest first; GitHub gives 100 at most
# a tag prefix: what git allows in a tag name, short, without spaces or anything a shell or a pattern would read
TAG_PREFIX_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/+@-]{0,99}")
USER_AGENT = f"ZyppDesk/{VERSION}"
TYPES = ("github", "url", "page", "manual")
MAX_PAGE = 4 * 1024 * 1024
MAX_RPM_IN_ZIP = 2 * 1024 * 1024 * 1024
MAX_DOWNLOAD = 2 * 1024 * 1024 * 1024
ARCH_RE = re.compile(r"x86[_-]64|amd64|aarch64|arm64|i[3-6]86|noarch", re.I)
VERSION_RE = re.compile(r"\d+(?:[._]\d+)+")
# words of a file name that say it is a version to try out, not a finished one
PRERELEASE_RE = re.compile(r"(?<![a-z])(?:rc|beta|alpha|nightly|preview|snapshot|unstable|testing)[-_.]?\d*(?![a-z])"
                           r"|\d(?:rc|beta|alpha)\d*(?![a-z])", re.I)
_ARCH_NAMES = {"x86_64": "x86_64", "x86-64": "x86_64", "amd64": "x86_64", "aarch64": "aarch64", "arm64": "aarch64"}
TAG_VERSION_RE = re.compile(r"(?:\d+(?:\.\d+)+|\d+(?:_\d+)+)(?:(?:a|b|rc|alpha|beta)\d+)?", re.I)
# The patterns that choose the file: Python's re holds the whole program while it matches, so a pattern must be
# one that cannot take long (usable_pattern; safe_pattern, stricter, for a pattern that comes from a file), and it
# is only compared with names and links of a sane length.
PATTERN_MAX = 300
NAME_MAX = 256  # a file name or a link longer than this is not compared with the pattern
LINKS_MAX = 1000  # links of a download page compared with the pattern, at most


def _path():
    base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "zypp-desk" / "web-sources.json"


def load():
    try:
        data = json.loads(_path().read_text(encoding="utf-8"))
    except OSError:
        return []
    except ValueError:
        data = None
    if not isinstance(data, list):
        _keep_bad()
        return []
    return [s for s in data if _well_formed(s)]


_TEXTS = ("package", "type", "folder", "repo", "url", "page", "pattern", "tag_prefix", "note", "signer")


def _well_formed(s):
    """A source as this file writes them: a package name, and text where text goes (a file written by hand, or by
    something else, with a number or a list there would stop the pages that read it)."""
    return (isinstance(s, dict) and isinstance(s.get("package"), str) and s["package"]
            and all(isinstance(s[k], str) for k in _TEXTS if s.get(k) is not None))


def _keep_bad():
    """The file cannot be read as a list of sources: a copy is kept beside it (the next save writes a new one)."""
    try:
        kept = _path().with_name("web-sources.json.bad")
        shutil.copyfile(_path(), kept)
        os.chmod(kept, 0o600)
    except OSError:
        pass


def save(sources):
    p = _path()
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".web-sources-", suffix=".tmp", dir=p.parent)  # (0600: an address can have a key)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(json.dumps(sources, indent=2, ensure_ascii=False))
        os.replace(tmp, p)
    except BaseException:
        os.unlink(tmp)
        raise


def new_source(package, kind, folder="", *, repo="", pattern="", url="", page="", note="", tag_prefix=""):
    s = {"package": package, "type": kind, "folder": folder}
    if kind == "github":
        s.update(repo=repo, pattern=pattern)
        if tag_prefix:
            s["tag_prefix"] = tag_prefix
    elif kind == "url":
        s.update(url=url)
    elif kind == "page":
        s.update(page=page, pattern=pattern)
    if note or kind == "manual":
        s["note"] = note
    if kind == "manual" and page:
        s["page"] = page
    return s


def origin_text(source):
    """Where a source looks, in a few words, for the table."""
    t = source.get("type", "github")
    if t == "github":
        prefix = source.get("tag_prefix") or ""
        return "github.com/" + source.get("repo", "") + (f" · {prefix}…" if prefix else "")
    if t == "url":
        return urllib.parse.urlsplit(source.get("url", "")).netloc
    if t == "page":
        return urllib.parse.urlsplit(source.get("page", "")).netloc
    return source.get("note") or _("not followed")


def installed_version(package):
    p = subprocess.run(["rpm", "-q", "--qf", "%{VERSION}-%{RELEASE}\n", "--", package], capture_output=True,
                       text=True, errors="replace", env=ENV_C)
    lines = p.stdout.split()
    return lines[-1] if p.returncode == 0 and lines else None


def guess_pattern(package, filename=None):
    """A regular expression for the release file, from the file installed before when we know it."""
    if filename:
        m = re.match(rf"^{re.escape(package)}-[\d.]+(-\d+)?(.*)$", filename)
        if m:
            return rf"^{re.escape(package)}-.*{re.escape(m.group(2))}$"
    from . import host
    try:
        arch = host.machine() or "x86_64"  # (of the computer the window looks after)
    except OSError:
        arch = "x86_64"
    return rf"^{re.escape(package)}-.*\.{re.escape(arch)}.*\.rpm$"


_FLAGS_GROUP = re.compile(r"\(\?[aiLmsux]+\)")
_COUNT = re.compile(r"\{(\d*)(,?)(\d*)\}")


def _pattern_shape(value):
    """(open, product, bars) of a regular expression: how many open repetitions (*, +, {n,}, or a long {m,n})
    with 1 more when it does not start with ^ (re.search tries every position), the product of the small bounded
    ones (?, {m,n}) and how many |. None when it is not a usable pattern at all: too long, it does not compile, a
    repeated group ((a+)+, (\\d|\\d)*: the time can double with each character), a back reference or a
    look-around."""
    if not isinstance(value, str) or not value or len(value) > PATTERN_MAX:
        return None
    try:
        re.compile(value)
    except (re.error, RecursionError, OverflowError, ValueError):
        return None
    anchored = value.startswith("^")
    open_reps, bars, product, depth = 0, 0, 1, 0
    can_repeat = group_end = False
    i, n = 0, len(value)
    while i < n:
        c = value[i]
        if c == "\\":
            if i + 1 >= n or value[i + 1] in "123456789":
                return None  # a back reference
            i += 2
            can_repeat, group_end = True, False
            continue
        if c == "[":  # a set of characters: one character, whatever is inside
            j = i + 1
            if j < n and value[j] == "^":
                j += 1
            if j < n and value[j] == "]":
                j += 1
            while j < n and value[j] != "]":
                j += 2 if value[j] == "\\" else 1
            if j >= n:
                return None
            i = j + 1
            can_repeat, group_end = True, False
            continue
        if c == "(":
            if value.startswith("(?:", i):
                i += 3
            elif value.startswith("(?P<", i):
                j = value.find(">", i)
                if j < 0:
                    return None
                i = j + 1
            elif value.startswith("(?", i):
                m = _FLAGS_GROUP.match(value, i)
                if not m:
                    return None  # look-around, a back reference by name, a condition, scoped flags
                i = m.end()
                continue
            else:
                i += 1
            depth += 1
            can_repeat = group_end = False
            continue
        if c == ")":
            depth -= 1
            i += 1
            can_repeat, group_end = True, True
            continue
        if c == "|":
            bars += 1
            if depth == 0:
                anchored = False  # ^ only holds for the first alternative
            i += 1
            can_repeat = group_end = False
            continue
        if c in "*+?" or (c == "{" and _COUNT.match(value, i)):
            if c == "{":
                m = _COUNT.match(value, i)
                lo, comma, hi = m.groups()
                i = m.end()
                if not comma:
                    unbounded, width = False, 1
                elif not hi:
                    unbounded, width = True, 0
                else:
                    width = int(hi) - int(lo or 0) + 1
                    unbounded = width > 10
            else:
                unbounded, width = c in "*+", 2
                i += 1
            if not can_repeat or group_end:
                return None  # a repeated group
            if i < n and value[i] in "?+":  # lazy or possessive
                i += 1
            if unbounded:
                open_reps += 1
            else:
                product *= max(width, 1)
            can_repeat = False
            continue
        i += 1
        can_repeat, group_end = c not in "^$", False
    return open_reps + (0 if anchored else 1), product, bars


def usable_pattern(value):
    """True for a pattern that cannot take very long, whoever wrote it (see _pattern_shape): no repeated group,
    back reference or look-around, at most three open repetitions, a few small bounded ones and a few |. What
    Programs from the web checks before it uses a pattern, and what its window accepts."""
    shape = _pattern_shape(value)
    return bool(shape) and shape[0] <= 3 and shape[1] <= 64 and shape[2] <= 6


def safe_pattern(value):
    """True for a pattern that takes at most about a millisecond on any name of NAME_MAX characters: for a
    pattern that comes from a file (another computer). At most two open repetitions counting the start (one when
    it does not start with ^), and with two of them nothing else that repeats or alternates (but one |). Every
    pattern Zypp Desk proposes (guess_pattern, guess_link_pattern) passes."""
    shape = _pattern_shape(value)
    if not shape or len(value) > 200:
        return False
    k, product, bars = shape
    if k > 2 or product > 16 or bars > 2:
        return False
    return k < 2 or (product == 1 and bars <= 1)


def guess_link_pattern(package):
    """A regular expression for the link to take on a download page: the package name followed by anything,
    ending in .rpm or .zip (the page check compares it with the whole address, ignoring case)."""
    return rf"{re.escape(package)}[-_][^/]*\.(rpm|zip)$"


def version_in_url(url):
    """The version written in a download address: in the file name, or else in a folder name.

    'someapp-2.9.3.rpm' → 2.9.3; '…/prod/7.2.5.6661/someapp_openSUSE_x86_64.rpm' → 7.2.5.6661.
    Architecture names (x86_64…) do not count. None when there is no version.
    """
    parts = [urllib.parse.unquote(p) for p in urllib.parse.urlsplit(url).path.split("/") if p]
    if not parts:
        return None
    name = ARCH_RE.sub("", parts[-1])
    m = VERSION_RE.search(name)
    if m:
        return m.group(0).replace("_", ".")
    for folder in reversed(parts[:-1]):
        if re.fullmatch(r"[vV]?\d+(?:\.\d+)+", folder):
            return folder.lstrip("vV")
    return None


class _HttpsOnlyRedirects(urllib.request.HTTPRedirectHandler):
    """Follow redirects only to https addresses: nothing is ever read over plain http.

    Some sites redirect to an http address that also works over https (firmaelectronica.gob.es does):
    the redirect is upgraded to https, as browsers do; if https does not answer there, the request fails.
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        newurl = urllib.parse.urljoin(req.full_url, newurl)
        if newurl.startswith("http://"):
            newurl = "https://" + newurl[len("http://"):]
        if not newurl.startswith("https://"):
            raise urllib.error.URLError(_("The server sent the download to an address that is not https."))
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_opener = urllib.request.build_opener(_HttpsOnlyRedirects)


def https_open(req, timeout=30):
    """urlopen for https only, redirects included. Used by every network request of Zypp Desk."""
    if not req.full_url.startswith("https://"):
        raise ValueError(_("Only https downloads are allowed."))
    return _opener.open(req, timeout=timeout)


def _request(url, method="GET", accept=None):
    headers = {"User-Agent": USER_AGENT}
    if accept:
        headers["Accept"] = accept
    return https_open(urllib.request.Request(url, method=method, headers=headers))


CHECK_TTL = 600  # seconds: the pages share what was looked at in the last ten minutes
_memo = {}
_http_lock = threading.Lock()


def _http_cache_path():
    base = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    return base / "zypp-desk" / "github-cache.json"


def _http_cache():
    try:
        return json.loads(_http_cache_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _get_json(url, keep=None):
    """GitHub's answer, asked with the ETag of the last one: an unchanged answer (304) does not count
    against the 60 questions an hour GitHub allows without an account. When the limit is reached, the
    last answer is used if there is one. keep: what to keep of the answer (it is kept in the cache too)."""
    with _http_lock:
        entry = _http_cache().get(url)
    if not url.startswith("https://"):
        raise ValueError(_("Only https downloads are allowed."))
    headers = {"User-Agent": USER_AGENT, "Accept": "application/vnd.github+json"}
    if entry and entry.get("etag"):
        headers["If-None-Match"] = entry["etag"]
    try:
        with https_open(urllib.request.Request(url, headers=headers)) as r:
            data = json.load(r)
            etag = r.headers.get("ETag")
        if keep:
            data = keep(data)
    except urllib.error.HTTPError as e:
        if e.code == 304 and entry:
            return entry["data"]
        if e.code in (403, 429) and e.headers.get("X-RateLimit-Remaining") == "0":
            if entry:
                return entry["data"]
            reset = int(e.headers.get("X-RateLimit-Reset") or 0)
            minutes = max(1, int((reset - time.time()) / 60) + 1)
            raise ValueError(ngettext("GitHub answers only 60 questions an hour without an account: try again in "
                                      "{n} minute.", "GitHub answers only 60 questions an hour without an account: "
                                      "try again in {n} minutes.", minutes).format(n=minutes)) from None
        raise
    if etag:
        with _http_lock:
            cache = _http_cache()
            cache[url] = {"etag": etag, "data": data}
            _save_http_cache(cache)
    return data


def _save_http_cache(cache):
    """Write the cache through a temporary file of its own: the window and the tray icon (two processes) may
    write at the same moment, and neither must lose the file or read half of it. A cache that cannot be
    written only means asking GitHub again next time."""
    path = _http_cache_path()
    tmp = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".github-cache-", suffix=".tmp", dir=path.parent)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(cache, fh)
        os.replace(tmp, path)
        tmp = None
    except OSError:
        pass
    finally:
        if tmp:
            try:
                os.unlink(tmp)
            except OSError:
                pass


def _head(url):
    """Final address after redirects, size, date and a fingerprint of the file there."""
    with _request(url, "HEAD") as r:
        final = r.geturl()
        if not final.startswith("https://"):
            raise ValueError(_("Only https downloads are allowed."))
        size = int(r.headers.get("Content-Length") or 0) or None
        etag = r.headers.get("ETag") or ""
        modified = r.headers.get("Last-Modified") or ""
    try:
        published = parsedate_to_datetime(modified).date().isoformat() if modified else ""
    except (TypeError, ValueError):
        published = ""
    return {"url": final, "size": size, "published": published,
            "fingerprint": etag or (f"{modified}|{size}" if modified else "")}


def _links(page):
    """Absolute https links of a web page (only what is written in the HTML: no JavaScript)."""
    with _request(page) as r:
        base = r.geturl()
        data = r.read(MAX_PAGE + 1)
        charset = r.headers.get_content_charset() or "utf-8"
    if len(data) > MAX_PAGE:
        raise ValueError(_("The page is too big."))
    return page_links(data.decode(charset, errors="replace"), base)


def absolute(base, link):
    """The absolute address of a link of a page, or None when it is not one (https://[name]/, https://host:PORT/)."""
    try:
        u = urllib.parse.urljoin(base, link)
        urllib.parse.urlsplit(u).port  # looked at only when it is asked for
    except ValueError:
        return None
    return u


def page_links(text, base):
    """The absolute https links written as href="…" in the HTML text of a page at base, in order, once each: what a
    "page" source looks at (the authors' web sites only propose a page source for a link that is here)."""
    out, seen = [], set()
    for m in re.finditer(r"""href\s*=\s*["']([^"'<>\s]+)["']""", text, re.I):
        u = absolute(base, m.group(1).replace("&amp;", "&"))
        if u and u.startswith("https://") and u not in seen:
            seen.add(u)
            out.append(u)
    return out


def _pattern(source, flags=0):
    """The source's pattern, compiled, when it is one that cannot take very long (usable_pattern)."""
    if not usable_pattern(source.get("pattern")):
        raise ValueError(_("The pattern that chooses the file of {name} could take too long: change it with "
                           "“Edit {name}…”.").format(name=source.get("package") or "?"))
    return re.compile(source["pattern"], flags)


def clean_tag_prefix(value):
    """A tag prefix that can be used ("desktop-v"), or "" for anything else."""
    value = value.strip() if isinstance(value, str) else ""
    return value if TAG_PREFIX_RE.fullmatch(value) else ""


def _release_fields(releases):
    """What is used of GitHub's list of releases: no drafts nor pre-releases, and only the fields read here (the
    whole answer of a project with many releases is some megabytes, and it is kept in the cache)."""
    out = []
    for r in releases if isinstance(releases, list) else []:
        if not isinstance(r, dict) or r.get("draft") or r.get("prerelease"):
            continue
        out.append({"tag_name": r.get("tag_name"), "published_at": r.get("published_at"),
                    "html_url": r.get("html_url"),
                    "assets": [{k: a.get(k) for k in ("name", "browser_download_url", "size", "digest")}
                               for a in r.get("assets") or [] if isinstance(a, dict)]})
    return out


def _release(source):
    """The release to look at, and the tag prefix: the latest release, or, with a prefix, the newest one whose
    tag starts with it (as the latest one: no drafts nor pre-releases)."""
    raw = source.get("tag_prefix") or ""
    prefix = clean_tag_prefix(raw)
    if raw and not prefix:
        raise ValueError(_("The beginning of the tags chosen for {name} cannot be used: change it with “Edit {name}…”.").format(
            name=source.get("package") or "?"))
    if not prefix:
        return _get_json(API.format(repo=source["repo"])), ""
    rels = _get_json(RELEASES.format(repo=source["repo"]), keep=_release_fields)
    rel = next((r for r in rels if isinstance(r.get("tag_name"), str) and r["tag_name"].startswith(prefix)), None)
    if rel is None:
        raise ValueError(_("None of the last 100 releases of {repo} has a tag that starts with “{prefix}”.").format(
            repo=source["repo"], prefix=prefix))
    return rel, prefix


def machine():
    from .localrpm import machine_arch
    return machine_arch()


def runs_here(arch):
    """A package made for this processor (the ARCH of its header) runs on this computer."""
    from .localrpm import RUNS_ALSO
    mine = machine()
    return not arch or arch in (mine, "noarch", *RUNS_ALSO.get(mine, ()))


def named_for_another(name):
    """The file name says it is for another processor (…aarch64.rpm on an x86_64 computer) and not for this one."""
    said = {_ARCH_NAMES.get(m.lower(), "i686" if m.lower().startswith("i") else m.lower()) for m in ARCH_RE.findall(name)}
    return bool(said) and not any(runs_here(a) for a in said)


def _check_github(source):
    rel, prefix = _release(source)
    tag = rel.get("tag_name") or ""
    rx = _pattern(source)
    # the first file that matches, and is not named for another processor: such a file would not work here
    asset = next((a for a in rel.get("assets", []) if isinstance(a.get("name"), str)
                  and len(a["name"]) <= NAME_MAX and rx.search(a["name"]) and not named_for_another(a["name"])), None)
    digest = (asset or {}).get("digest") or ""
    return {
        "tag": tag, "version": re.sub(r"^[vV]", "", tag[len(prefix):]),
        "published": (rel.get("published_at") or "")[:10],
        "page": rel.get("html_url", ""),
        "asset": asset["name"] if asset else None, "url": asset["browser_download_url"] if asset else None,
        "size": asset.get("size") if asset else None,
        "sha256": digest.split(":", 1)[1] if digest.startswith("sha256:") else None,
    }


def _file_version(source, found):
    """The version of what GitHub offers, when its tag may say something else (v2.4.1.2_stable_2026-11-30, release-1.2.4):
    the one inside the RPM, of which only the first bytes are read, once; else the one written in its name or in the tag."""
    key = f"version:{source['package']}"
    mark = [found.get("url"), found.get("sha256") or found.get("size")]
    with _http_lock:
        known = _http_cache().get(key)
    if known and known.get("mark") == mark:
        return known["data"]
    if (found.get("url") or "").lower().endswith(".rpm"):
        from . import webrepos
        try:
            info = webrepos.rpm_file(found["url"])
        except webrepos.Error:
            info = None
        if info and info["name"] == source["package"]:
            with _http_lock:
                _save_http_cache(dict(_http_cache(), **{key: {"mark": mark, "data": info["version"]}}))
            return info["version"]
    if re.fullmatch(r"[\d.]+", found["version"]):
        return found["version"]
    if found.get("asset"):
        m = TAG_VERSION_RE.search(ARCH_RE.sub("", found["asset"])) or TAG_VERSION_RE.search(found["version"])
    else:  # no file for this computer: web-v2026.11 may be another program of the same project
        m = TAG_VERSION_RE.match(found["version"])
    return m.group(0).replace("_", ".") if m else found["version"]


def _check_url(url, page=""):
    h = _head(url)
    return {"tag": "", "version": version_in_url(h["url"]), "published": h["published"], "page": page or url,
            "asset": Path(urllib.parse.unquote(urllib.parse.urlsplit(h["url"]).path)).name or None,
            "url": h["url"], "size": h["size"], "sha256": None, "fingerprint": h["fingerprint"]}


def _check_page(source):
    rx = _pattern(source, re.I)
    host = urllib.parse.urlsplit(source["page"]).hostname or ""
    links = [u for u in _links(source["page"])[:LINKS_MAX] if len(u) <= NAME_MAX
             and _same_site(urllib.parse.urlsplit(u).hostname or "", host) and rx.search(urllib.parse.unquote(u))]
    if not links:
        raise ValueError(_("No link on the page matches {pattern}.").format(pattern=source["pattern"]))

    def file_name(u):
        return urllib.parse.unquote(urllib.parse.urlsplit(u).path).rsplit("/", 1)[-1]
    links = [u for u in links if not named_for_another(file_name(u))] or links  # (the download refuses the others)
    versioned = [(version_in_url(u), u) for u in links]
    versioned = [(v, u) for v, u in versioned if v]
    # a version to try out (2.0.0-rc1, beta) is not the newest one when there is a finished one
    versioned = [(v, u) for v, u in versioned if not PRERELEASE_RE.search(file_name(u))] or versioned
    if versioned:
        best = versioned[0]
        for v, u in versioned[1:]:
            if vercmp(v, best[0]) > 0:
                best = (v, u)
        link = best[1]
    else:
        link = links[0]  # the first one on the page: pages list the newest first
    return _check_url(link, source["page"])


def forget():
    """What the web said in the last ten minutes is not used any more: the next check() asks again."""
    _memo.clear()


def no_file_text(version):
    """What a program whose new version has no file for this computer says, wherever it shows."""
    return _("Version {version} is out, but its file for this computer is not there yet. The authors often add it a "
             "little later: look again in a while.").format(version=version or "?")


def check(source, force=False):
    """Look for the latest version. Returns a dict with what was found (never downloads).

    'newer' is True or False when the version is known; when it is not, it is None and 'changed' says
    whether the file is different from the one seen last time. What the web said is kept for ten minutes
    (CHECK_TTL) unless force is true; the installed version is always read again.
    """
    kind = source.get("type", "github")
    key = json.dumps({k: v for k, v in source.items() if k not in ("seen", "folder", "note")}, sort_keys=True)
    memo = _memo.get(key)
    if kind == "manual":
        found = {"manual": True, "version": None, "asset": None, "url": None, "page": source.get("page", "")}
    elif memo and not force and time.monotonic() - memo[0] < CHECK_TTL:
        found = dict(memo[1])
    else:
        if kind == "github":
            found = _check_github(source)
        elif kind == "url":
            found = _check_url(source["url"])
        elif kind == "page":
            found = _check_page(source)
        else:
            raise ValueError(_("Unknown kind of source: {kind}").format(kind=kind))
        if found.get("url"):  # a release whose file is not there yet: it may be there in a minute, so look again
            _memo[key] = (time.monotonic(), dict(found))
    inst = installed_version(source["package"])
    inst_v = inst.split("-")[0] if inst else None
    found["installed"] = inst
    if found.get("manual"):
        found["newer"] = False
    elif found.get("version"):
        plain = re.fullmatch(r"[\d.]+", found["version"])
        if kind == "github" and (not plain or (inst_v and vercmp(found["version"], inst_v) > 0)):
            found["version"] = _file_version(source, found)
        # had: what the page remembers when the file downloaded turns out to be the version that is installed
        found["had"] = f"{found.get('tag') or found.get('url')} {inst}"
        newer = bool(inst_v and vercmp(found["version"], inst_v) > 0 and found["had"] != source.get("seen"))
        # announced, but none of its files is for this computer: the authors often add them some minutes later (or
        # they changed its name). It cannot be installed, so it does not count as an update; the pages say it
        found["no_file"] = bool(not found.get("url") and (newer or not inst_v))
        found["newer"] = newer and not found["no_file"]
    else:
        found["newer"] = None
        fp = found.get("fingerprint")
        found["changed"] = not (fp and fp == source.get("seen"))
    return found


class Stopped(Exception):
    """You stopped a download: nothing of it stays."""


def missing_key(source, found, waiting=()):
    """Before a download: the key that signs the file, when this computer does not know it yet (zypper would refuse the
    file). Only the first bytes of the file are read. waiting: [(fingerprint, path)] of the keys whose import is prepared.

    None when there is nothing to say: rpm knows the key, the file is not signed, or it cannot be told (the download
    checks it anyway). Else dict(signers, waiting: the path of a prepared key that signs it or "", key: what
    webrepos.vendor_key says of the key the authors publish or None, key_url, key_problem: why the key at the address
    that is known is not offered: "" | "unread" (nothing could be read there) | "other" (the key there does not sign
    the file) | "old" (it has expired or was revoked), others: the names of the prepared keys that do not sign it)."""
    from . import keys, known, webrepos
    url = found.get("url") or ""
    if urllib.parse.urlsplit(url).path.lower().endswith(".zip"):
        return None  # the RPM is inside
    try:
        info = webrepos.rpm_file(url)
        signers = sorted((info or {}).get("signers") or (), key=len, reverse=True)
        if not signers or any(keys.matches_id(k, s) for k in keys.installed_keys().values() for s in signers):
            return None
    except Exception:  # the download itself says what is wrong
        return None
    others = []
    for fpr, path in waiting:
        try:
            read = keys.inspect_key(Path(path).read_bytes())
        except (OSError, ValueError):
            continue
        if any(keys.matches_id(k, s) for k in read for s in signers):
            return dict(signers=signers, waiting=path, key=None, key_url="", key_problem="", others=[])
        others.append(fpr)
    address = known.key_address(source["package"])
    key, problem = None, ""
    if address:  # (as webrepos.file_key, and why not)
        try:
            k = webrepos.vendor_key(address, signers)
        except (webrepos.Error, ValueError, OSError, subprocess.SubprocessError):
            problem = "unread"
        else:
            if k["signs"] and not k["revoked"] and not k["expired"]:
                key = k
            else:
                problem = "old" if k["signs"] else "other"
    return dict(signers=signers, waiting="", key=key, key_url=address, key_problem=problem, others=others)


def download(source, found, progress=None, stop=None, key=""):
    """Download the file into a private folder and verify it.

    Returns dict(path, sha256, sha256_checked, signature, version, same). The file stays in
    ~/.cache/zypp-desk/downloads until the user accepts it (see place()); a file that fails a check is
    deleted. A .zip is opened and the package's RPM taken out of it. 'version' is the one inside the
    RPM; 'same' says it is the installed one. key: the file of a key whose import is prepared, which verifies the
    signature too. stop: a threading.Event; once set, the download ends (Stopped).
    """
    folder = download_dir()
    name = Path(found["asset"] or "download").name
    final = folder / name
    part = final.with_name(final.name + ".part")
    try:
        return _download(source, found, folder, final, part, progress, stop, key)
    except BaseException:
        part.unlink(missing_ok=True)  # nothing half downloaded stays behind
        raise


def _cut_short():
    return ValueError(_("The download was cut short: the file did not arrive whole, and it was deleted. Try again."))


def _download(source, found, folder, final, part, progress, stop=None, key=""):
    h = hashlib.sha256()
    done = 0
    with _request(found["url"]) as r, open(part, "wb") as out:
        sent = int(r.headers.get("Content-Length") or 0)
        total = sent or int(found.get("size") or 0)
        # what has arrived, as it arrives (read1): on a very slow line a full read() of 64 KiB takes a minute, and
        # "Stop now" would wait for it
        read = getattr(r, "read1", r.read)
        while True:
            if stop is not None and stop.is_set():
                raise Stopped
            try:
                chunk = read(1 << 16)
            except http.client.IncompleteRead as e:
                raise _cut_short() from e
            if stop is not None and stop.is_set():
                raise Stopped
            if not chunk:
                break
            out.write(chunk)
            h.update(chunk)
            done += len(chunk)
            if done > MAX_DOWNLOAD:
                raise ValueError(_("The file is bigger than 2 GiB: it was not downloaded."))
            if progress:
                progress(done, total)
    # (the size GitHub gives is the file's; the one of another web may be of the file that was there before)
    if any(size and done != size for size in (sent, source.get("type", "github") == "github" and found.get("size"))):
        raise _cut_short()
    digest = h.hexdigest()
    if found.get("sha256") and digest != found["sha256"]:
        part.unlink(missing_ok=True)
        raise ValueError(_("The SHA-256 does not match: GitHub publishes {expected}, the file has {got}. "
                           "The file was deleted.").format(expected=found["sha256"], got=digest))
    if zipfile.is_zipfile(part):
        rpm = _rpm_from_zip(part, source["package"], folder)
        part.unlink(missing_ok=True)
        part = rpm
    head = _rpm_header(part)
    if head["name"] != source["package"]:
        part.unlink(missing_ok=True)
        raise ValueError(_("The file contains the package “{found}”, not “{expected}”. It was deleted.")
                         .format(found=head["name"] or "?", expected=source["package"]))
    if not runs_here(head["arch"]):
        part.unlink(missing_ok=True)
        raise ValueError(_("This package is made for computers whose processor is {arch}. The processor of this "
                           "computer is {machine}, so it would not work here. Look for the file whose name ends in "
                           "{machine}.rpm or noarch.rpm.").format(arch=head["arch"], machine=machine()))
    if source.get("type", "github") != "github" or part.suffix != ".rpm":
        # files like someapp_openSUSE_x86_64.rpm carry no version: name them as rpm does, to keep each version
        final = folder / _safe_name(f"{head['name']}-{head['version']}-{head['release']}.{head['arch']}.rpm")
    part.replace(final)
    inst = installed_version(source["package"])
    sig, signer = signature_of_file(final, with_signer=True)
    if sig.startswith("nokey:") and key:
        sig, signer = signature_with_key(final, key)
    if sig == "bad" and rpm_on_file(["-K", "--nosignature"], final).returncode:
        final.unlink(missing_ok=True)
        from .localrpm import DAMAGED
        raise ValueError(DAMAGED)
    return {"path": str(final), "sha256": digest, "sha256_checked": bool(found.get("sha256")),
            "file_sha256": sha256_of(final), "signature": sig, "signer": signer,
            "version": f"{head['version']}-{head['release']}",
            "same": inst == f"{head['version']}-{head['release']}"}


def sha256_of(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _safe_name(name):
    """A file name made from an RPM header: no folders, nothing odd."""
    return re.sub(r"[^A-Za-z0-9._+~^-]", "_", name).lstrip(".") or "download.rpm"


def _same_site(host, page_host):
    host, page_host = host.lower(), page_host.lower()
    return host == page_host or host.endswith("." + page_host) or page_host.endswith("." + host)


def rpm_on_file(args, path, **kw):
    """rpm about a package file of this computer. rpm gets the open file (/proc/self/fd/N), not its name: rpm expands
    [ ] { } * ? in a name as a shell does ("tool[1].rpm" would be read from "tool1.rpm", the file next to it), and
    prints the name among its answers. --nomanifest: a text file with the names of other packages is not one."""
    fd = -1
    try:
        fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NONBLOCK | os.O_NOCTTY)
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError(_("This is not a file."))
        only = ["--nomanifest"] if "-qp" in args else []  # rpm -K has no manifests, nor the option
        return subprocess.run(["rpm", *args, *only, "--", f"/proc/self/fd/{fd}"], capture_output=True, env=ENV_C,
                              pass_fds=(fd,), **kw)
    except OSError as e:
        empty = "" if kw.get("text") else b""
        return subprocess.CompletedProcess(args, 1, empty, str(e) if kw.get("text") else str(e).encode())
    finally:
        if fd >= 0:
            os.close(fd)


def _rpm_header(path):
    p = rpm_on_file(["-qp", "--qf", "%{NAME}\t%{VERSION}\t%{RELEASE}\t%{ARCH}"], path, text=True, errors="replace")
    f = p.stdout.strip().split("\t") if p.returncode == 0 else []
    if len(f) != 4:
        return {"name": "", "version": "", "release": "", "arch": ""}
    return dict(zip(("name", "version", "release", "arch"), f))


def _rpm_from_zip(zpath, package, folder):
    """Take the RPM of this package out of a .zip, by file name only (nothing else is extracted)."""
    with zipfile.ZipFile(zpath) as z:
        members = [m for m in z.infolist() if m.filename.lower().endswith(".rpm") and not m.is_dir()]
        for m in members:
            if m.file_size > MAX_RPM_IN_ZIP:
                continue
            target = folder / (Path(m.filename).name + ".part")
            keep = False
            try:
                with z.open(m) as src, open(target, "wb") as out:
                    shutil.copyfileobj(src, out, 1 << 16)
                keep = _rpm_header(target)["name"] == package
            finally:
                if not keep:
                    target.unlink(missing_ok=True)
            if keep:
                return target
    raise ValueError(_("The .zip file has no RPM of {package}.").format(package=package))


def folder_versions(folders):
    """Every RPM file in these folders, with its package, version and what it is to the system:
    'installed' (the version you have), 'older', 'newer' (not installed yet) or 'not-installed'.
    Used to offer to throw away old versions that pile up in the folder of programs from the web."""
    files, seen = [], set()
    for folder in folders:
        d = Path(os.path.expanduser(folder))
        if not d.is_dir():
            continue
        for f in sorted(d.iterdir()):
            try:
                real = f.resolve()
                if f.suffix != ".rpm" or not f.is_file() or real in seen:
                    continue
                seen.add(real)
                size = f.stat().st_size
            except OSError:
                continue
            head = _rpm_header(f)
            if head["name"]:
                files.append({"path": str(f), "folder": str(d), "name": head["name"],
                              "version": f"{head['version']}-{head['release']}", "size": size})
    installed = {n: installed_version(n) for n in {x["name"] for x in files}}
    for x in files:
        cur = installed.get(x["name"])
        x["installed"] = cur
        if not cur:
            x["state"] = "not-installed"
        elif x["version"] == cur:
            x["state"] = "installed"
        else:
            x["state"] = "older" if vercmp(x["version"], cur) < 0 else "newer"
    return files


def clean_downloads(max_age=3600):
    """Remove what an earlier run left in the private download folder (a closed window, a crash).
    Files younger than an hour stay: another Zypp Desk window may be downloading them."""
    d = download_dir()
    now = time.time()
    for f in d.iterdir():
        try:
            if f.is_file() and now - f.stat().st_mtime > max_age:
                f.unlink()
        except OSError:
            pass
    # the private copies of opened .rpm files (localrpm.private_copy): one folder per file
    opened = d / "opened"
    try:
        subs = list(opened.iterdir()) if opened.is_dir() and not opened.is_symlink() else []
    except OSError:
        subs = []
    for sub in subs:
        try:
            if sub.is_symlink() or not sub.is_dir():
                if now - sub.lstat().st_mtime > max_age:
                    sub.unlink()
                continue
            for f in sub.iterdir():
                if (f.is_symlink() or f.is_file()) and now - f.lstat().st_mtime > max_age:
                    f.unlink()
            sub.rmdir()  # only when it is empty now
        except OSError:
            pass


def download_dir():
    """The private download folder: only you can read it or write in it (mode 0700, also when an older version
    made it with other permissions)."""
    base = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    d = base / "zypp-desk" / "downloads"
    d.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        st = d.stat()
        if st.st_uid == os.getuid() and st.st_mode & 0o077:
            d.chmod(0o700)
    except OSError:
        pass
    return d


def place(path, source):
    """Move an accepted download into the source's folder (often a local zypper repository)."""
    folder = Path(os.path.expanduser(source["folder"]))
    folder.mkdir(parents=True, exist_ok=True)
    final = folder / Path(path).name
    shutil.move(path, final)
    return str(final)


_SIGNED_RE = re.compile(r"signature, key (?:ID |fingerprint: )(\w+): (OK|NOKEY)$", re.I)


def signature_with_key(path, key):
    """signature_of_file(with_signer=True) with one more key, in a keyring of its own that is deleted afterwards: rpm does
    not know the key until its import is done."""
    with tempfile.TemporaryDirectory(prefix="zypp-desk-key-") as d:
        apart = [x for name, value in (("_dbpath", d), ("_rpmlock_path", d + "/lock"), ("_keyringpath", d + "/keys"))
                 for x in ("--define", f"{name} {value}")]
        subprocess.run(["rpmkeys", *apart, "--import", key], capture_output=True, env=ENV_C)
        return signature_of_file(path, True, apart)


def signature_of_file(path, with_signer=False, options=()):
    """'verified', 'nokey:<key id>', 'bad' (also a damaged file) or 'unsigned' — from rpm -K. With with_signer, also the
    key id that signed it (when rpm verified it), so that each source can remember its key."""
    p = rpm_on_file([*options, "-Kv"], path, text=True, errors="replace")
    # one line for each check, indented (the first line is the name of the file, not a check)
    checks = [ln.strip() for ln in (p.stdout + p.stderr).splitlines() if ln.startswith("    ")]
    sigs = [ln for ln in checks if "signature" in ln.lower()]
    said = [m for ln in sigs if (m := _SIGNED_RE.search(ln))]
    ok = [m for m in said if m.group(2) == "OK"]
    broken = any(re.search(r": BAD\b", ln) for ln in checks)  # a signature, or the sums of a damaged file
    if p.returncode == 0 and ok and len(ok) == len(sigs):
        result, signer = "verified", ok[0].group(1).lower()
    elif not broken and (m := next((m for m in said if m.group(2) == "NOKEY"), None)):
        result, signer = "nokey:" + m.group(1), None
    elif sigs or broken:
        result, signer = "bad", None
    else:
        result, signer = "unsigned", None
    return (result, signer) if with_signer else result
