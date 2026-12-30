# SPDX-License-Identifier: GPL-3.0-or-later
"""Find the RPM repository that a program's own authors publish on their web site.

Many programs are not in openSUSE, the Build Service, COPR or Flathub in the form their authors make: the
authors keep their own repository (Kopia, Brave, Visual Studio Code, Google Chrome…) and explain on their web
site how to add it. This module finds that explanation and checks what it finds; nothing is changed here.
The web is read from this computer; the installed packages, the repositories and the processor are those of the
computer the window looks after (host.py).

Where the web site comes from, in this order:
1. a package with this name that zypper already knows (installed, or in an enabled repository): its URL;
2. the Flathub app with this name: its home page;
3. the GitHub project with this name: its home page, and its README.
A GitHub address found by 1 or 2 is followed to the project's own home page as well.
Before all that, the programs of known.py: their authors keep an address that always gives the newest version, but their
page does not say it where it can be read (only a script does).
Each result says where its site came from (origin) and whether that is a trusted reference (trusted): the URL of
the installed package or of a package of an openSUSE repository, a Flathub app its developers verified, the address
the user typed, or one of known.py. A site found only by its name (the GitHub search, an app Flathub has not
verified, a package of a repository that is not openSUSE's) may belong to anybody who chose that name.

What is looked for, on the home page and on the pages of the same site that talk about installing or
downloading (at most PAGES_PER_SITE pages, only https, nothing is run):
- .repo files (links, or addresses in “zypper addrepo”, “dnf config-manager” and similar commands);
- repository definitions written in the page (“baseurl=… gpgkey=…”);
- signing keys named in “rpm --import”.

Each repository found is checked before it is shown: its metadata (repodata/repomd.xml) is read over
https, its package list says which packages it has, its signing key is read (fingerprint), and the newest
package is checked to be signed with that key (only the first bytes of the package are downloaded, and its
signature header is read here, without rpm).

Limits, so that a search stays quick and light: DEADLINE seconds in all, PAGES_PER_SITE pages of SITES sites,
REPOS_MAX repositories, pages of MAX_PAGE, a package list read as a stream (never whole in memory). A search can be
stopped (search(cancelled=…): a new search, or the window closed): downloads, pages and repositories look at it
and the search ends with Cancelled. A download is read in pieces as they arrive, so a server that sends a byte now
and then cannot hold the search past its deadline. One damaged repository is left out (skipped) without stopping the
others. Everything that comes from a page is data: addresses must be https and pass repoprio.url_problem, names are
cut and cleaned, and keys pass the same checks as the Signing keys page (keys.inspect_key, save_for_import).

The authors' own Flatpak app: a .flatpakref is read as GLib reads it (what flatpak uses), its key is checked, and
flatpak never gets the file of the web site: Zypp Desk writes a new one with only the values it checked and showed
(ref_file_text, write_ref_file), so what is installed is what the question said.
"""

import base64
import bz2
import configparser
import gzip
import html
import io
import json
import lzma
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zlib
from html.parser import HTMLParser
from http.client import HTTPException
from pathlib import Path

from . import host, keys, known, online
from .backend import ENV_C, vercmp
from .i18n import _
from .websources import USER_AGENT, absolute, https_open, page_links

VENDOR = "vendor"
ARCH = platform.machine() or "x86_64"  # this computer's; _arch() is the one of the computer the window looks after
MAX_PAGE = 2 * 1024 * 1024
MAX_REPOMD = 1024 * 1024
MAX_PRIMARY = 24 * 1024 * 1024           # compressed
MAX_PRIMARY_XML = 160 * 1024 * 1024      # once uncompressed (read as a stream)
RPM_HEAD = 128 * 1024                    # the start of a package: its lead and signature header
SITES = 3
PAGES_PER_SITE = 10
REPOS_MAX = 8
FILES_PER_SITE = 12                      # download buttons of one site looked at (only their headers are read)
RPMS_MAX = 4                             # RPM files whose first bytes are read, at most
FLATPAKS_MAX = 2                         # .flatpakref files read, at most
MAX_FLATPAKREF = 64 * 1024
DEADLINE = 75                            # seconds for the whole search
TIMEOUT = 20
NAME_MAX = 80
CHUNK = 256 * 1024                       # a download is read in pieces of this size (a stop is seen between them)
NS_REPO = "{http://linux.duke.edu/metadata/repo}"
NS_COMMON = "{http://linux.duke.edu/metadata/common}"

_GOOD_LINK = re.compile(r"install|download|linux|\brpm\b|\byum\b|\bdnf\b|zypper|fedora|opensuse|suse|\brepos?\b|"
                        r"setup|get-?started|getting-started|quick-?start", re.I)
_BAD_LINK = re.compile(r"windows|macos|\bmac\b|android|\bios\b|blog|news|forum|community|careers|jobs|pricing|"
                       r"privacy|terms|legal|login|sign-?in|sign-?up|cookie", re.I)
# a link to a file is not a page to read (an .rpm in a page is taken apart, _rpm_link); a button whose text names
# a file for another system is not followed either, but one that says .rpm is: it may lead to the RPM
_BAD_FILE = re.compile(r"\.(zip|exe|dmg|msi|deb|rpm|apk|appimage|tar|gz|xz|png|jpe?g|svg|pdf)$", re.I)
_BAD_TEXT_FILE = re.compile(r"\.(zip|exe|dmg|msi|deb|apk|appimage|tar\.\w+|tgz)\s*$", re.I)
_URL = r"https?://[^\s\"'<>()\\`]+"
_ADDRESS = re.compile(_URL)
_REPO_FILE = re.compile(r".*\.repo\b")  # in one address already found: with _URL before it, "https://https://…" takes hours
_ZYPPER_AR = re.compile(r"zypper\s+(?:-\S+\s+)*(?:ar|addrepo)\s+(?:-\S+\s+)*(" + _URL + r")")
_RPM_IMPORT = re.compile(r"rpm\s+(?:-\S+\s+)*--import\s+(" + _URL + r")")
# a value of a .repo line as written in a page: "\$basearch" is kept, an escaped newline or quote (JSON) ends it
_VALUE = r"((?:[^\s\\\"'<>`]|\\\$)+)"
_BASEURL = re.compile(r"baseurl\s*=\s*" + _VALUE, re.I)
_LOCALE = re.compile(r"^/(?!en(?:-us)?/)[a-z]{2}(?:[-_][a-zA-Z]{2,4})?/")
_DISTRO_RHEL = re.compile(r"fedora|\bfc\d+\b|\bel\d+\b|/el/|rhel|centos|rocky|alma", re.I)
_DISTRO_SUSE = re.compile(r"opensuse|\bsuse\b|sles|tumbleweed", re.I)


# where the web site of a result comes from (result["origin"]); the first five are trusted references
INSTALLED, OPENSUSE, FLATHUB_VERIFIED, TYPED, KNOWN = "installed", "opensuse", "flathub-verified", "typed", "known"
REPOSITORY, FLATHUB, GITHUB = "repository", "flathub", "github"
TRUSTED_ORIGINS = (INSTALLED, OPENSUSE, FLATHUB_VERIFIED, TYPED, KNOWN)


class Error(Exception):
    pass


class NotAPage(Error):
    """What an address gives is a file to download (a program, an archive), not a page to read. final: the
    address it ended at; filename: the file's name (from the answer or the address); chain: the addresses it was
    sent through, in order."""

    def __init__(self, final="", filename="", chain=()):
        super().__init__(final)
        self.final, self.filename, self.chain = final, filename, list(chain)


class Cancelled(Exception):
    """The search was stopped (a newer search, or the window closed). Not an Error: nothing catches it on the
    way out of search()."""


_tls = threading.local()  # the stop and the deadline of the search running in this thread (search(cancelled=…))


def _check_cancel():
    stop = getattr(_tls, "cancelled", None)
    if stop is not None and stop():
        raise Cancelled()


def _out_of_time():
    """True once the search running in this thread is past its deadline (never outside a search)."""
    end = getattr(_tls, "deadline", None)
    return end is not None and time.monotonic() > end


# ------------------------------------------------------------------ network

# what a page to read may be sent as, besides text/…: an install script or a page's JavaScript may hold the zypper
# commands too; README.md, .txt and .repo files come as text/plain or as any type at all
_PAGE_TYPES = ("application/xhtml+xml", "application/xml", "application/json", "application/javascript",
               "application/ecmascript", "application/x-javascript", "application/x-sh", "application/x-shellscript",
               "application/yaml", "application/x-yaml", "application/toml", "application/markdown")
_TEXT_FILES = (".md", ".txt", ".repo", ".sh")


def _not_a_page(url, final, headers):
    """True when the answer's headers say it is a file to download, not a page: sent as an attachment, or of a
    type that is not text (a download button that leads to a program or an archive)."""
    if "attachment" in (headers.get("Content-Disposition") or "").lower():
        return True
    ctype = (headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
    if not ctype or ctype.startswith("text/") or ctype in _PAGE_TYPES or ctype.endswith(("+xml", "+json")):
        return False
    return not any(urllib.parse.urlsplit(u).path.endswith(_TEXT_FILES) for u in (url, final))


def _file_name(final, headers):
    """The name of a downloaded file: the one the answer gives (Content-Disposition), else the end of its address.
    One line to show: no line breaks, control characters or characters that turn the text round (_clean)."""
    cd = headers.get("Content-Disposition") or ""
    m = re.search(r"filename\*\s*=\s*[^']*''([^;]+)", cd, re.I) or re.search(r'filename\s*=\s*"?([^";]+)', cd, re.I)
    name = urllib.parse.unquote(m.group(1)).strip() if m else ""
    if not name:
        name = urllib.parse.unquote(urllib.parse.urlsplit(final).path.rsplit("/", 1)[-1])
    name = _clean(os.path.basename(name.replace("\\", "/")), NAME_MAX * 3)
    return "" if name in (".", "..") else name


def _as_browser(url):
    """The address with what a browser would encode itself (a space, an accent) encoded; ValueError when it is not one."""
    p = urllib.parse.urlsplit(url)
    return p._replace(path=urllib.parse.quote(p.path, safe="/%:@!$&'()*+,;=~"),
                      query=urllib.parse.quote(p.query, safe="/%:@!$&'()*+,;=~?[]")).geturl()


def _open(url, limit, headers=None, page=False, meta=None):
    """(body, final address); at most limit + 1 bytes are read. page: the address is a page to read, and a
    file to download (_not_a_page, or a start with NUL bytes) ends with NotAPage before more is read. meta (a
    dict) gets the answer's headers and the addresses it was sent through (chain). The body is read in pieces as
    they arrive (read1): the stop and the deadline of the search are looked at between them, so a server that
    sends a byte now and then holds the search at most TIMEOUT seconds more."""
    if not url.startswith("https://"):
        raise Error(_("Only https addresses are allowed."))
    _check_cancel()
    if _out_of_time():
        raise Error(_("there was no time left to check it"))
    try:
        req = urllib.request.Request(_as_browser(url), headers={"User-Agent": USER_AGENT, **(headers or {})})
        with https_open(req, timeout=TIMEOUT) as r:
            final = r.geturl()
            chain = list(getattr(req, "redirect_dict", {}) or {})  # urllib notes each redirect there, in order
            if meta is not None:
                meta.update(headers=r.headers, chain=chain, status=getattr(r, "status", 200))
            if page and _not_a_page(url, final, r.headers):
                raise NotAPage(final, _file_name(final, r.headers), chain)
            read = getattr(r, "read1", None) or r.read
            parts, got, head_seen = [], 0, not page
            while got <= limit:  # in pieces: a stopped search does not finish a big download
                _check_cancel()
                if _out_of_time():
                    raise Error(_("there was no time left to check it"))
                piece = read(min(CHUNK, limit + 1 - got))
                if not piece:
                    break
                parts.append(piece)
                got += len(piece)
                if not head_seen and got >= 4096:  # a page never starts with NUL bytes; a program does
                    head_seen = True
                    if b"\0" in b"".join(parts)[:4096]:
                        raise NotAPage(final, _file_name(final, r.headers), chain)
            body = b"".join(parts)
            if not head_seen and b"\0" in body[:4096]:
                raise NotAPage(final, _file_name(final, r.headers), chain)
    except urllib.error.HTTPError as e:
        raise Error(_("The site answered with an error ({code}).").format(code=e.code)) from e
    except (urllib.error.URLError, OSError, ValueError, HTTPException) as e:
        raise Error(_("Could not reach the site: {reason}").format(reason=getattr(e, "reason", e))) from e
    return body, final


def _get(url, limit=MAX_PAGE):
    body, _final = _open(url, limit)
    if len(body) > limit:
        raise Error(_("The answer is too big."))
    return body


def _exists(url):
    try:
        _open(url, 64 * 1024)
        return True
    except Error:
        if _out_of_time():  # not an answer: the search has no time left
            raise
        return False


def _clean(text, limit=NAME_MAX):
    """A name from a web page, fit to show and to give to zypper as --name: one line, no control characters."""
    text = " ".join("".join(c for c in (text or "") if c.isprintable()).split())
    return text[:limit].strip()


def _https(url):
    """The https form of an address (vendors often still write http in their instructions)."""
    url = html.unescape(url).strip().rstrip(".,;)")
    if url.startswith("http://"):
        url = "https://" + url[len("http://"):]
    return url


def _arch():
    """The processor of the computer the window looks after (host.py): the packages must be for it."""
    if not host.is_remote():
        return ARCH
    try:
        return host.machine() or "x86_64"
    except OSError:  # the other computer did not answer: the most common one
        return "x86_64"


# ------------------------------------------------------------------ where the web site comes from

def _github_repo(url):
    m = re.match(r"https?://(?:www\.)?github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)", url or "")
    return f"{m.group(1)}/{m.group(2).removesuffix('.git')}" if m else None


SOLV_URL = r"""
import json, sys
try:
    import solv
except ImportError:
    sys.exit(3)
job = json.load(sys.stdin)
for alias, path in job["repos"]:
    pool = solv.Pool()
    try:
        f = solv.xfopen(path)
        if not f:
            continue
        repo = pool.add_repo(alias)
        ok = repo.add_solv(f)
        f.close()
        if not ok:
            continue
        for d in pool.Dataiterator(solv.SOLVABLE_NAME, job["term"], solv.Dataiterator.SEARCH_STRING):
            url = d.solvable.lookup_str(solv.SOLVABLE_URL)
            if url:
                sys.stdout.write(alias + "\t" + url)
                sys.exit(0)
    finally:
        pool.free()
"""


def _opensuse_aliases(folder="/etc/zypp/repos.d"):
    """The aliases of openSUSE's own repositories (the .repo files are readable by everyone), on the computer the
    window looks after (all the files in one go: host.read_many)."""
    from .repoprio import proposal
    out = set()
    files = sorted(_repo_files(folder))
    try:
        texts = host.read_many(files)
    except OSError:
        return out
    for f in files:
        cp = configparser.ConfigParser(interpolation=None, strict=False)
        if texts.get(f) is None:
            continue  # it could not be read (configparser.read leaves such a file out too)
        try:
            text = texts[f].decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")  # as open() reads it
            cp.read_string(text, source=f)
        except (configparser.Error, UnicodeDecodeError):
            continue
        for sec in cp.sections():
            url = (cp[sec].get("baseurl") or "").split()
            if proposal({"alias": sec, "url": url[0] if url else "", "name": cp[sec].get("name", "")}) == 99:
                out.add(sec)
    return out


def _repo_files(folder):
    try:
        return [os.path.join(folder, n) for n in host.listdir(folder) if n.endswith(".repo")]
    except OSError:
        return []


def _package_url(term):
    """(URL, origin, repository) of a package with this name: installed (rpm; origin INSTALLED), or in a
    repository (zypper's own cache, read with python3-solv like the health review; one such reader at a time).
    openSUSE's repositories are read first, and only they give OPENSUSE; another repository gives REPOSITORY.
    (None, None, "") when there is none. Both are asked of the computer the window looks after (host.py)."""
    p = host.run(["rpm", "-q", "--qf", "%{URL}", "--", term], capture_output=True, text=True, errors="replace", env=ENV_C, timeout=30)
    if p.returncode == 0 and p.stdout.startswith("http"):
        return p.stdout.strip(), INSTALLED, ""
    from . import health
    remote = host.is_remote()
    try:
        # on another computer, its own python3 says whether python3-solv is there (SOLV_URL ends with 3 if not)
        if not remote and not health._has_solv():
            return None, None, ""
        official = _opensuse_aliases()
        # there, SOLV_URL leaves out a repository without a solv file (one question less per repository)
        repos = [[a, os.path.join(health.SOLV_CACHE, a, "solv")] for a in host.listdir(health.SOLV_CACHE)
                 if not a.startswith("@") and (remote or os.path.isfile(os.path.join(health.SOLV_CACHE, a, "solv")))]
        repos.sort(key=lambda r: r[0] not in official)
        with health._solv_lock:
            _check_cancel()  # a search stopped while it waited for the reader
            p = host.run(["python3" if remote else (sys.executable or "python3"), "-I", "-c", SOLV_URL],
                         capture_output=True, text=True, input=json.dumps({"term": term, "repos": repos}),
                         errors="replace", timeout=90)
    except (OSError, subprocess.SubprocessError):
        return None, None, ""
    alias, _tab, url = (p.stdout.strip() if p.returncode == 0 else "").partition("\t")
    if not url.startswith("http"):
        return None, None, ""
    return url, (OPENSUSE if alias in official else REPOSITORY), alias


_plain = known.plain


# names in the middle of an app ID that say where it is hosted or which desktop it belongs to, not whose it is
_ID_NOT_VENDOR = {"github", "gitlab", "codeberg", "sourceforge", "sourcehut", "flathub", "freedesktop", "gnome",
                  "kde", "app", "apps", "desktop"}


def _id_vendor(app_id):
    """The names in the middle of an app ID that may be its makers' (bitwarden in com.bitwarden.desktop, the
    user in io.github.user.App), in the plain form of _plain."""
    return {_plain(p) for p in app_id.split(".")[1:-1]} - _ID_NOT_VENDOR - {""}


def app_name(app_id):
    """A short name for a Flatpak app ID: its last part, or the one before when the last only says what kind of
    app it is (bitwarden in com.bitwarden.desktop, kdenlive in org.kde.kdenlive)."""
    parts = [p for p in (app_id or "").split(".") if p]
    for p in reversed(parts[1:]):
        if _plain(p) not in _ID_NOT_VENDOR:
            return p
    return parts[-1] if parts else ""


def _flathub_match(term, hits):
    """(app, trusted) of the Flathub app that this name means, or (None, False). First an app whose whole name
    or last part of its ID is the name (zed, dev.zed.Zed). Then, only when there is none, one whose maker in its
    ID is the name (com.bitwarden.desktop) or whose name starts with it as a word (Bitwarden Password Manager);
    verified apps first. trusted: the app is verified and the name is the whole name, the last part of the ID or
    its maker (Flathub verified that maker's site); a name that only starts with the word is not trusted."""
    t = _plain(term)
    if not t:
        return None, False
    for h in hits:
        if _plain(h["name"]) == t or _plain(h["app_id"].rsplit(".", 1)[-1]) == t:
            return h, bool(h.get("verified"))
    loose = []
    for h in hits:
        by_maker = t in _id_vendor(h["app_id"])
        words = (h["name"] or "").split()
        by_word = bool(words) and _plain(words[0]) == t
        if by_maker or by_word:
            loose.append((h, by_maker))
    loose.sort(key=lambda x: not x[0].get("verified"))  # stable: Flathub's order among the same kind
    if not loose:
        return None, False
    h, by_maker = loose[0]
    return h, bool(h.get("verified")) and by_maker


def _flathub_app(term):
    """(app, trusted) of the Flathub app with this name (_flathub_match): the result of online.search_flathub,
    or (None, False). Flathub that does not answer is not an error here."""
    try:
        hits = online.search_flathub(term)
    except (online.SearchError, Error):
        return None, False
    return _flathub_match(term, hits)


def _flathub_homepage(term):
    """(home page, app ID, trusted) of the Flathub app with this name (_flathub_match), or (None, None, False)."""
    h, trusted = _flathub_app(term)
    if h is None:
        return None, None, False
    try:
        d = json.loads(_get(f"https://flathub.org/api/v2/appstream/{h['app_id']}"))
    except (Error, ValueError):
        return None, None, False
    return (d.get("urls") or {}).get("homepage"), h["app_id"], trusted


def _github(url):
    """GitHub's API, through the cache of the web sources (ETag: an unchanged answer does not count against the 60
    questions an hour GitHub allows without an account)."""
    from . import websources
    try:
        return websources._get_json(url)
    except (ValueError, OSError, urllib.error.URLError):
        return None


def _github_info(full):
    return _github(f"https://api.github.com/repos/{full}")


def _github_search(term):
    q = urllib.parse.quote(f"{term} in:name")
    d = _github(f"https://api.github.com/search/repositories?q={q}&sort=stars&per_page=5")
    t = term.lower()
    for i in (d or {}).get("items", []):
        if i.get("name", "").lower() == t:
            return i
    return None


def sites(term):
    """[(url, how, origin, origin_name)] the web sites to look at, the most trusted first; 'how' says in words
    where the address came from, 'origin' which kind of reference it is (TRUSTED_ORIGINS are trusted) and
    'origin_name' the repository, Flathub app or GitHub project it came through."""
    out, seen = [], set()

    def add(url, how, origin, name):
        url = _https(url or "")
        if not url.startswith("https://"):
            return
        host = urllib.parse.urlsplit(url).hostname or ""
        if host and host not in seen:
            seen.add(host)
            out.append((url, how, origin, name))

    def follow_github(url, how, origin, name):
        full = _github_repo(url)
        if not full:
            add(url, how, origin, name)
            return
        info = _github_info(full)
        if info and info.get("homepage"):
            add(info["homepage"], how + " → " + _("home page of {project} on GitHub").format(project=full), origin,
                name)
        add(f"https://raw.githubusercontent.com/{full}/HEAD/README.md",
            how + " → " + _("README of {project} on GitHub").format(project=full), origin, name)

    url, origin, repo = _package_url(term)
    if url:
        how = (_("address of the package {name}").format(name=term) if origin != REPOSITORY else
               _("address of the package {name} in the repository {repo}").format(name=term, repo=repo))
        follow_github(url, how, origin, repo)
    _check_cancel()
    home, app, trusted = _flathub_homepage(term)
    if home:
        follow_github(home, _("home page of {app} on Flathub").format(app=app),
                      FLATHUB_VERIFIED if trusted else FLATHUB, app)
    _check_cancel()
    if not out:
        g = _github_search(term)
        if g:
            follow_github(g["html_url"], _("GitHub project {project}").format(project=g["full_name"]), GITHUB,
                          g["full_name"])
    return out[:SITES * 2]


# ------------------------------------------------------------------ reading pages

class _Page(HTMLParser):
    BLOCK = {"p", "div", "pre", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "section", "article",
             "table", "ul", "ol", "dd", "dt", "blockquote"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.text, self.links, self._skip, self._a = [], [], 0, None

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "noscript", "svg"):
            self._skip += 1
        if tag in self.BLOCK:
            self.text.append("\n")
        if tag == "a":
            href = dict(attrs).get("href")
            if href:
                self._a = [href, []]

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript", "svg") and self._skip:
            self._skip -= 1
        if tag in self.BLOCK:
            self.text.append("\n")
        if tag == "a" and self._a:
            self.links.append((self._a[0], " ".join("".join(self._a[1]).split())))
            self._a = None

    def handle_data(self, data):
        if self._skip:
            return
        self.text.append(data)
        if self._a:
            self._a[1].append(data)


class _Links(list):
    """The links of a page, [(address, text)], with .hrefs: the addresses that a "page" source of Programs from the
    web finds there too (websources.page_links: written as href="…"; not the ones only in a script or in the text)."""
    hrefs = frozenset()


def _read_page(url):
    body, final = _open(url, MAX_PAGE, page=True)
    text = body[:MAX_PAGE].decode("utf-8", "replace")
    if url.endswith((".md", ".txt", ".repo")) or not re.search(r"<(html|body|div|p)\b", text[:4096], re.I):
        return final, text, _Links()
    p = _Page()
    try:
        p.feed(text)
    except Exception:  # a broken page: what was read so far
        pass
    links = [(absolute(final, h), t) for h, t in p.links]
    # an address written in the HTML has its & written as &amp;, and one in a script's JSON its / as \/ and its &
    # as \u0026 (Bitwarden's download buttons for Linux are only there)
    raw = text.replace("\\/", "/").replace("\\u0026", "&")
    links += [(absolute(final, html.unescape(h)), "") for h in re.findall(_URL, raw)]
    out = _Links((h, t) for h, t in links if h)
    out.hrefs = frozenset(u.split("#", 1)[0] for u in page_links(text, final))
    return final, "".join(p.text), out


def _base_domain(host):
    parts = (host or "").lower().split(".")
    if len(parts) >= 3 and len(parts[-1]) == 2 and parts[-2] in ("co", "com", "org", "net", "gov", "ac", "edu"):
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


def _same_site(url, site):
    host = urllib.parse.urlsplit(url).hostname or ""
    return _base_domain(host) == _base_domain(urllib.parse.urlsplit(site).hostname or "")


def _link_score(url, text):
    parts = urllib.parse.urlsplit(url)
    path, query = parts.path, urllib.parse.unquote(parts.query)  # ?platform=windows is a page for Windows too
    if (_BAD_LINK.search(path) or _BAD_LINK.search(query) or _BAD_LINK.search(text) or _BAD_FILE.search(path)
            or _BAD_TEXT_FILE.search(text) or _LOCALE.match(path) or path.endswith(".xml")):
        return 0
    hits = _GOOD_LINK.findall(path) + _GOOD_LINK.findall(query) + _GOOD_LINK.findall(text)
    return sum(3 if h.lower() == "linux" else 1 for h in hits)


# ------------------------------------------------------------------ what a page says

def _ini_near(text, start):
    """The repository definition around 'baseurl=' at start: [section], name, gpgkey, repo_gpgcheck."""
    before, after = text[max(0, start - 600):start], text[start:start + 900]
    sec = re.findall(r"\[([A-Za-z0-9_.:-]+)\]", before)
    name = re.findall(r"(?m)^\s*name\s*=\s*(.+)$", before + after.split("\n[", 1)[0])
    key = re.search(r"gpgkey\s*=\s*" + _VALUE, after) or re.search(r"gpgkey\s*=\s*" + _VALUE, before)
    rg = re.search(r"repo_gpgcheck\s*=\s*(\d)", after.split("\n[", 1)[0])
    return {"section": sec[-1] if sec else "", "name": name[0].strip() if name else "",
            "gpgkey": key.group(1) if key else "", "repo_gpgcheck": rg.group(1) if rg else None}


def repo_files(text):
    """The addresses of .repo files written in a page."""
    return [m.group(0) for u in _ADDRESS.findall(text) if ".repo" in u and (m := _REPO_FILE.match(u))]


def candidates(text, links, page):
    """What a page says about RPM repositories: [dict(kind, url, gpgkey, name, page)]."""
    found = []
    for m in _BASEURL.finditer(text):
        ini = _ini_near(text, m.start())
        found.append(dict(kind="baseurl", url=m.group(1), page=page, **ini))
    for url in set(repo_files(text)) | {h for h, _t in links if re.search(r"\.repo$", h.split("?")[0])}:
        found.append(dict(kind="repofile", url=url, page=page, gpgkey="", name="", section="", repo_gpgcheck=None))
    for url in _ZYPPER_AR.findall(text):
        if not url.endswith(".repo"):
            found.append(dict(kind="baseurl", url=url, page=page, gpgkey="", name="", section="",
                              repo_gpgcheck=None))
    imports = [_https(u) for u in _RPM_IMPORT.findall(text)]
    for c in found:
        if not c["gpgkey"] and imports:
            c["gpgkey"] = imports[0]
    return found


def _repo_file(url):
    """The repositories in a .repo file: [dict(section, name, baseurl, gpgkey, repo_gpgcheck)]."""
    text = _get(_https(url), limit=256 * 1024).decode("utf-8", "replace")
    cp = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        cp.read_string(text)
    except configparser.Error as e:
        raise Error(_("The .repo file cannot be read: {error}").format(error=e)) from e
    out = []
    for sec in cp.sections():
        s = cp[sec]
        base = (s.get("baseurl") or "").split()
        if not base:
            continue
        out.append({"section": sec, "name": s.get("name", sec), "url": base[0],
                    "gpgkey": (s.get("gpgkey") or "").split()[0] if s.get("gpgkey") else "",
                    "repo_gpgcheck": s.get("repo_gpgcheck"), "enabled": s.get("enabled", "1")})
    return out


def _expand(url, arch=None):
    """(address with the processor filled in, None) or (None, why it does not fit this computer)."""
    url = _https(url.replace("\\$", "$"))
    url = re.sub(r"\$\{?(basearch|arch)\}?", arch or _arch(), url)
    if "$" in url:
        return None, _("it is made for one Fedora or Red Hat version ({var})").format(
            var=re.search(r"\$\{?\w+\}?", url).group(0))
    if not url.startswith("https://"):
        return None, _("it is not on an https address")
    return url.rstrip("/") + "/", None


def distro_of(url):
    if _DISTRO_SUSE.search(url):
        return "suse"
    if _DISTRO_RHEL.search(url):
        return "rhel"
    return "any"


# ------------------------------------------------------------------ checking a repository

class _Capped(io.RawIOBase):
    """A stream that stops with an Error after limit bytes (a package list that would fill the memory)."""

    def __init__(self, f, limit):
        self.f, self.left = f, limit

    def readable(self):
        return True

    def readinto(self, b):
        data = self.f.read(min(len(b), 1 << 16))
        self.left -= len(data)
        if self.left < 0:
            raise Error(_("The package list is too big."))
        b[:len(data)] = data
        return len(data)


def _primary_stream(data, name, stack):
    """The uncompressed package list as a stream. stack: things to close afterwards."""
    if name.endswith(".gz"):
        f = gzip.GzipFile(fileobj=io.BytesIO(data))
    elif name.endswith(".xz"):
        f = lzma.LZMAFile(io.BytesIO(data))
    elif name.endswith(".bz2"):
        f = bz2.BZ2File(io.BytesIO(data))
    elif name.endswith(".zst"):
        if not shutil.which("zstd"):
            raise Error(_("The package list is compressed with zstd, and zstd is not installed."))
        tmp = tempfile.NamedTemporaryFile(suffix=".zst")
        stack.append(tmp)
        tmp.write(data)
        tmp.flush()
        proc = subprocess.Popen(["zstd", "-dc", "--no-progress", "--", tmp.name], stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL)
        stack.append(proc)
        f = proc.stdout
    else:
        f = io.BytesIO(data)
    stack.append(f)
    return io.BufferedReader(_Capped(f, MAX_PRIMARY_XML))


MAX_ELEMENTS = 50_000  # of one package: a kernel with all it provides has some thousands


def read_repo(base):
    """dict(signed_metadata, packages={name: dict(name, version, arch, summary, description, url, location,
    size)}) of the repository at base (an https address ending in /)."""
    try:
        root = ET.fromstring(_get(base + "repodata/repomd.xml", MAX_REPOMD))
    except ET.ParseError as e:
        raise Error(_("This address is not an RPM repository.")) from e
    href = None
    for d in root.iter(NS_REPO + "data"):
        if d.get("type") == "primary":
            loc = d.find(NS_REPO + "location")
            href = loc.get("href") if loc is not None else None
    if not href or ".." in href or href.startswith("/"):
        raise Error(_("This address is not an RPM repository."))
    data = _get(base + href, MAX_PRIMARY)
    packages, stack, n, held, top = {}, [], 0, 0, None
    arch = _arch()
    try:
        for ev, el in ET.iterparse(_primary_stream(data, href, stack), events=("start", "end")):
            if ev == "start":
                top = el if top is None else top
                held += 1  # the elements in memory: those since the last package
                if held > MAX_ELEMENTS:
                    raise Error(_("The package list is not like that of a repository."))
            elif el.tag == NS_COMMON + "package":
                _add_package(packages, el, arch)
                top.clear()
                held = 0
                n += 1
                if not n % 2000:
                    _check_cancel()
    except (ET.ParseError, OSError, EOFError, lzma.LZMAError, zlib.error) as e:
        raise Error(_("The package list cannot be uncompressed.")) from e
    finally:
        for x in reversed(stack):
            if isinstance(x, subprocess.Popen):
                x.kill()
                x.wait()
            else:
                x.close()
    return {"signed_metadata": _exists(base + "repodata/repomd.xml.asc"), "packages": packages}


def _add_package(packages, el, arch_here=None):
    """One <package> of the list, kept when it is for the computer the window looks after (arch_here: its processor,
    _arch()) and newer than one of the same name."""
    name = el.findtext(NS_COMMON + "name") or ""
    arch = el.findtext(NS_COMMON + "arch") or ""
    v = el.find(NS_COMMON + "version")
    loc = el.find(NS_COMMON + "location")
    size = el.find(NS_COMMON + "size")
    href = loc.get("href") if loc is not None else ""
    if (arch not in (arch_here or _arch(), "noarch") or v is None or not href
            or not online.RPM_NAME_RE.fullmatch(name) or not re.fullmatch(r"[A-Za-z0-9_.+~%/-]+\.rpm", href)
            or ".." in href or href.startswith("/")):
        return
    evr = f"{v.get('ver')}-{v.get('rel')}"
    old = packages.get(name)
    if old and vercmp(evr, old["version"]) <= 0:
        return

    def number(attr):
        try:
            return int(size.get(attr) or 0) if size is not None else 0
        except ValueError:
            return 0
    packages[name] = {"name": name, "version": evr, "arch": arch,
                      "summary": _clean(el.findtext(NS_COMMON + "summary") or "", 200),
                      "description": online.plain_description(el.findtext(NS_COMMON + "description") or ""),
                      "url": el.findtext(NS_COMMON + "url") or "", "location": href,
                      "size": number("package"), "installed_size": number("installed")}


_SIG_TAGS = {267, 268, 1002, 1005}  # DSAHEADER, RSAHEADER, PGP, GPG: OpenPGP signatures in the signature header


def _packet_issuers(data):
    """Issuer key IDs (16 hex digits) or fingerprints of the OpenPGP signature packets in data."""
    out, i = set(), 0
    while i < len(data):
        b = data[i]
        if not b & 0x80:
            break
        if b & 0x40:  # new format
            tag, n = b & 0x3F, data[i + 1]
            if n < 192:
                size, i = n, i + 2
            elif n < 224:
                size, i = ((n - 192) << 8) + data[i + 2] + 192, i + 3
            elif n == 255:
                size, i = int.from_bytes(data[i + 2:i + 6], "big"), i + 6
            else:
                break
        else:  # old format
            tag, lt = (b >> 2) & 0x0F, b & 3
            if lt == 3:
                break
            w = (1, 2, 4)[lt]
            size, i = int.from_bytes(data[i + 1:i + 1 + w], "big"), i + 1 + w
        body, i = data[i:i + size], i + size
        if tag != 2 or not body:
            continue
        if body[0] == 3 and len(body) >= 15:
            out.add(body[7:15].hex().upper())
            continue
        if body[0] not in (4, 5, 6):
            continue
        w = 2 if body[0] == 4 else 4
        j = 4
        for _part in range(2):  # hashed, then unhashed subpackets
            n = int.from_bytes(body[j:j + w], "big")
            sub, j = body[j + w:j + w + n], j + w + n
            k = 0
            while k < len(sub):
                c = sub[k]
                if c < 192:
                    ln, k = c, k + 1
                elif c < 255:
                    ln, k = ((c - 192) << 8) + sub[k + 1] + 192, k + 2
                else:
                    ln, k = int.from_bytes(sub[k + 1:k + 5], "big"), k + 5
                kind, val = sub[k] & 0x7F if ln else 0, sub[k + 1:k + ln]
                if kind == 16 and len(val) == 8:
                    out.add(val.hex().upper())
                elif kind == 33 and len(val) > 20:
                    out.add(val[1:].hex().upper())
                k += ln
    return out


def rpm_signers(head):
    """Key IDs that signed an RPM, read from its first bytes (the lead and the signature header) without rpm,
    so a package with a header too big to download in part can still be checked. A header that is cut or damaged
    gives set() (no signer known)."""
    try:
        return _rpm_signers(head)
    except (IndexError, ValueError):
        return set()


def _rpm_signers(head):
    if len(head) < 112 or head[:4] != b"\xed\xab\xee\xdb" or head[96:99] != b"\x8e\xad\xe8":
        return set()
    nindex = int.from_bytes(head[104:108], "big")
    hsize = int.from_bytes(head[108:112], "big")
    store = 112 + nindex * 16
    if nindex > 1000 or store + hsize > len(head):
        return set()
    out = set()
    for e in range(nindex):
        at = 112 + e * 16
        tag, typ, off, cnt = (int.from_bytes(head[at + k:at + k + 4], "big") for k in (0, 4, 8, 12))
        if tag in _SIG_TAGS and typ == 7 and off + cnt <= hsize:
            out |= _packet_issuers(head[store + off:store + off + cnt])
    return out


_RPM_FIELDS = {1000: "name", 1001: "version", 1002: "release", 1004: "summary", 1022: "arch"}
_RPM_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,99}")


def rpm_info(head):
    """name, version, release, arch and summary of an RPM, read from its first bytes (the main header follows
    the signature header) without rpm; {} when they are not all there or it is not an RPM."""
    try:
        return _rpm_info(head)
    except (IndexError, ValueError):
        return {}


def _rpm_info(head):
    if len(head) < 112 or head[:4] != b"\xed\xab\xee\xdb" or head[96:99] != b"\x8e\xad\xe8":
        return {}
    at = 112 + int.from_bytes(head[104:108], "big") * 16 + int.from_bytes(head[108:112], "big")
    at += -at % 8  # the main header starts on 8 bytes
    if head[at:at + 3] != b"\x8e\xad\xe8":
        return {}
    nindex = int.from_bytes(head[at + 8:at + 12], "big")
    hsize = int.from_bytes(head[at + 12:at + 16], "big")
    store = at + 16 + nindex * 16
    if nindex > 100000 or store > len(head):
        return {}
    out = {}
    for e in range(nindex):
        p = at + 16 + e * 16
        tag, typ, off, _cnt = (int.from_bytes(head[p + k:p + k + 4], "big") for k in (0, 4, 8, 12))
        key = _RPM_FIELDS.get(tag)
        if key and typ in (6, 9) and off < hsize:  # a string, or the first of the translations
            end = head.find(b"\0", store + off, min(len(head), store + hsize))
            if end >= 0:
                out[key] = _clean(head[store + off:end].decode("utf-8", "replace"), 200)
    if not all(out.get(k) for k in ("name", "version", "release", "arch")) or not _RPM_NAME.fullmatch(out["name"]):
        return {}
    return out


def rpm_file(url):
    """What the RPM file at url is, from its first bytes only: dict(name, version, release, arch, summary,
    signers, size, url, final, file, chain), or None when it is not an RPM."""
    meta = {}
    body, final = _open(url, RPM_HEAD, headers={"Range": f"bytes=0-{RPM_HEAD - 1}"}, meta=meta)
    head = body[:RPM_HEAD]
    info = rpm_info(head)
    if not info:
        return None
    hdrs = meta.get("headers") or {}
    m = re.search(r"/(\d+)\s*$", hdrs.get("Content-Range") or "")
    size = int(m.group(1)) if m else (int(hdrs.get("Content-Length") or 0) if meta.get("status") == 200 else 0)
    return dict(info, signers=rpm_signers(head), size=size or None, url=url, final=final,
                file=_file_name(final, hdrs), chain=meta.get("chain") or [])


_ARCH_WORDS = {"x86_64": {"x86_64", "x86-64", "amd64", "x64"}, "aarch64": {"aarch64", "arm64"}}
_ARCH_IN_NAME = re.compile(r"(?<![a-z0-9])(x86[_-]64|amd64|x64|aarch64|arm64|armv7\w*|armhf|i[3-6]86|ppc64le|"
                           r"s390x|riscv64|noarch)(?![a-z0-9])", re.I)


def _rpm_name_ok(name, arch):
    """A file name that may be an RPM for this processor: .rpm, not a source package, and no other processor in
    its name (no processor at all is fine: the file itself says it)."""
    low = (name or "").lower()
    if not low.endswith(".rpm") or low.endswith((".src.rpm", ".nosrc.rpm")):
        return False
    found = {m.lower() for m in _ARCH_IN_NAME.findall(low)}
    return not found or bool(found & (_ARCH_WORDS.get(arch, {arch}) | {"noarch"}))


def _rpm_link(url, arch):
    """True for an https link whose file is an RPM for this processor (_rpm_name_ok)."""
    if not url.startswith("https://") or len(url) > 2000:
        return False
    return _rpm_name_ok(urllib.parse.unquote(urllib.parse.urlsplit(url).path).rsplit("/", 1)[-1], arch)


_GH_ASSET = re.compile(r"^https://github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/releases/download/([^/?#]+)/([^/?#]+)$")


def _esc(text):
    """re.escape without the backslash before -, which only means something inside [ ]: a pattern easier to read."""
    return re.escape(text).replace("\\-", "-")


def _file_pattern(file, version, whole_address=False, release=""):
    """A pattern for the newer files like this one: its name with the version (and the release after it, when the
    name has both: app-1.4.0-1.x86_64.rpm) as “anything”. whole_address: it is compared with a whole link of a
    download page (the name follows a /), else with a file name."""
    i = -1
    if version and release:
        both = f"{version}-{release}"
        j = file.find(both)
        if j >= 0 and not file[j + len(both):j + len(both) + 1].isdigit():
            i, version = j, both
    if i < 0:
        i = file.find(version) if version else -1
    if i < 0:
        m = re.search(r"\d+(?:[._]\d+)+", file)
        i, version = (m.start(), m.group(0)) if m else (-1, "")
    if whole_address:
        if i < 0:
            return "/" + _esc(file) + "$"
        return "/" + _esc(file[:i]) + "[^/]*" + _esc(file[i + len(version):]) + "$"
    if i < 0:
        return "^" + _esc(file) + "$"
    return "^" + _esc(file[:i]) + ".*" + _esc(file[i + len(version):]) + "$"


def follow_plan(rpm):
    """How “Programs from the web” can follow this file and its newer versions: the arguments of
    websources.new_source (type and its fields; the folder is chosen there). A GitHub release (the link, or
    where it sends) is followed on GitHub, with its tag prefix when the project publishes several programs (a
    prefix that websources.clean_tag_prefix would not keep is not followed there); an address without a version in
    it is a fixed address that always gives the latest file; else the page the link is on, with a pattern for the
    newer links, but only when the link is written in the page as an href (listed: what websources.page_links reads
    there) and on the same site. Otherwise a fixed address: this version can be installed, the newer ones are not
    seen. Every pattern passes websources.safe_pattern, as one of an imported .zdesk file must."""
    from .websources import _same_site as same_site, clean_tag_prefix, safe_pattern, version_in_url
    release = rpm.get("release") or ""
    for u in [rpm["url"], *rpm.get("chain", []), rpm.get("final") or ""]:
        m = _GH_ASSET.match((u or "").split("?", 1)[0])
        if m:
            tag = urllib.parse.unquote(m.group(2))
            file = urllib.parse.unquote(m.group(3))
            d = re.search(r"\d", tag)
            prefix = tag[:d.start()] if d else ""
            if prefix in ("v", "V"):
                prefix = ""
            if prefix and clean_tag_prefix(prefix) != prefix:
                continue  # a prefix that cannot be used ("release candidate ", "a/b;$(x)-"): not followed on GitHub
            pattern = _file_pattern(file, rpm.get("version"), release=release)
            if safe_pattern(pattern):
                return {"type": "github", "repo": m.group(1), "pattern": pattern, "tag_prefix": prefix}
    if not version_in_url(rpm["url"]):
        return {"type": "url", "url": rpm["url"]}
    pattern = _file_pattern(urllib.parse.unquote(urllib.parse.urlsplit(rpm["url"]).path).rsplit("/", 1)[-1],
                            rpm.get("version"), whole_address=True, release=release)
    host_of = lambda u: urllib.parse.urlsplit(u or "").hostname or ""  # noqa: E731
    # a download page is read for links on its own site only, and only for the ones written as href="…"
    # (websources._check_page): a link that is only in a script or in the text would never be found there
    if (rpm.get("page") and rpm.get("listed") and same_site(host_of(rpm["url"]), host_of(rpm["page"]))
            and safe_pattern(pattern)):
        return {"type": "page", "page": rpm["page"], "pattern": pattern}
    # the file's address has its version: this version can be installed, but the newer ones are not seen (fixed)
    return {"type": "url", "url": rpm["url"], "fixed": True}


def _github_project(url):
    """'owner/repo' (lower case) of an address of a GitHub project or of its files (raw.githubusercontent.com), or
    None."""
    parts = urllib.parse.urlsplit(url or "")
    host = (parts.hostname or "").lower()
    bits = [b for b in parts.path.split("/") if b]
    if host in ("github.com", "www.github.com", "raw.githubusercontent.com") and len(bits) >= 2:
        return f"{bits[0]}/{bits[1]}".lower()
    return None


def file_elsewhere(url, page):
    """The server of a file found on a page (an .rpm, a .flatpakref), when it is not the page's own site: ''
    when it is (also a file of the same GitHub project as the page, a README of it)."""
    file_host, page_host = _host_of(url), _host_of(page)
    if not file_host or _base_domain(file_host) == _base_domain(page_host):
        return ""
    gh = _github_project(url)
    if gh and gh == _github_project(page):
        return ""
    return file_host


def package_signers(url):
    """Key IDs that sign the package at url (only its first bytes are downloaded), or set()."""
    body, _final = _open(url, RPM_HEAD, headers={"Range": f"bytes=0-{RPM_HEAD - 1}"})
    return rpm_signers(body[:RPM_HEAD])


_BLOCK = re.compile(rb"-----BEGIN PGP PUBLIC KEY BLOCK-----.*?-----END PGP PUBLIC KEY BLOCK-----", re.S)


def vendor_key(url, signers):
    """The vendor's key that signs the packages, read like online.fetch_key: dict(path, fingerprint, uids, name,
    expired, revoked, signs, of). A file with several keys (Brave publishes its old and new keys together) is cut
    into its blocks, and only the block whose key signs the packages is kept; each block is checked on its own."""
    data = _get(url, keys.MAX_KEY)
    blocks = _BLOCK.findall(data) or [data]
    chosen = None
    for b in blocks:
        try:
            found = keys.inspect_key(b + b"\n")
        except ValueError:
            continue
        if len(found) != 1:
            continue
        k = found[0]
        signs = any(keys.matches_id(k, s) for s in signers)
        if chosen is None or (signs and not chosen[2]):
            chosen = (b + b"\n", k, signs)
    if chosen is None:
        raise Error(_("The site does not publish a readable signing key."))
    data, k, signs = chosen
    path = keys.save_for_import(data, k["fpr"])
    return {"path": path, "fingerprint": k["fpr"], "uids": k["uids"], "name": k["name"] or k["email"],
            "expired": k["expired"], "revoked": k["revoked"], "signs": signs, "of": len(blocks),
            "created": k.get("created"), "expires": k.get("expires")}


def file_key(url, signers):
    """The key at this address (vendor_key) when it signs a file with these signers and can still be used; else None."""
    try:
        k = vendor_key(url, signers)
    except (Error, ValueError, OSError, subprocess.SubprocessError):
        return None
    return k if k["signs"] and not k["revoked"] and not k["expired"] else None


# ------------------------------------------------------------------ the whole search

def _matching(packages, term):
    t = term.lower()
    hit = [p for n, p in packages.items() if t in n.lower() and not re.search(r"-(debug\w*|devel|doc)$", n)]
    if hit:
        return hit
    return list(packages.values()) if len(packages) <= 12 else []


def alias(result):
    """A short alias for a repository found on the web: its section in the .repo file, or the name of the site."""
    raw = result.get("section") or _base_domain(urllib.parse.urlsplit(result["base"]).hostname or "").split(".")[0]
    return re.sub(r"[^a-z0-9_.-]+", "-", raw.lower()).strip("-.") or "vendor"


def _host_of(url):
    return (urllib.parse.urlsplit(url or "").hostname or "").lower()


def _check_repo(d, base, term, first=""):
    """One repository found on a site, checked: the result for the window, or None when it has no package with
    this name (first: the package that goes before the others). Raises Error (or anything a damaged answer gives)
    when it cannot be read."""
    repo = read_repo(base)
    pkgs = _matching(repo["packages"], term)
    if not pkgs:
        return None
    newest = max(pkgs, key=lambda p: (p["name"] == first, p["name"].lower() == term.lower(), p["installed_size"]))
    try:
        signers = package_signers(base + newest["location"])
    except Error:
        if _out_of_time():
            raise
        signers = set()
    from .repoprio import url_problem
    key, key_error = None, None
    key_url = _https((d.get("gpgkey") or "").replace("\\$", "$"))
    if key_url and "$" not in key_url and not url_problem(key_url):
        try:
            key = vendor_key(key_url, signers)
        except (Error, ValueError, OSError, subprocess.SubprocessError) as e:
            if _out_of_time():
                raise Error(_("there was no time left to check it")) from e
            key_error = str(e)
    else:
        key_url, key_error = "", _("The site does not say which key signs it.")
    host = urllib.parse.urlsplit(base).hostname or ""
    page_site = _base_domain(_host_of(d["page"]))
    return {"base": base, "name": _clean(d.get("name") or d.get("section") or host) or host,
            "section": _clean(d.get("section") or "", 40), "repo_file": d.get("repo_file", ""),
            "page": d["page"], "how": d["how"], "distro": distro_of(base),
            "origin": d.get("origin") or "", "origin_name": _clean(d.get("origin_name") or "", 120),
            "trusted": d.get("origin") in TRUSTED_ORIGINS,
            # the servers of the repository and of its key, when they are not the site of the page
            "elsewhere": {"repo": host.lower() if _base_domain(host.lower()) != page_site else "",
                          "key": (_host_of(key_url) if key_url and _base_domain(_host_of(key_url)) != page_site
                                  else ""),
                          "page": _host_of(d["page"])},
            "signed_metadata": repo["signed_metadata"], "key": key, "key_error": key_error,
            "key_url": key_url, "signers": sorted(signers),
            "signed_by_key": (key["signs"] if key and signers else None),
            "packages": sorted(pkgs, key=lambda p: (p["name"] != first, p["name"])), "all_packages": len(repo["packages"]),
            "trust": VENDOR}


def search(term, progress=None, site=None, cancelled=None):
    """Repositories that the authors of term publish, checked: dict(results, sites, pages, skipped); the best
    results first. site: a web address typed by the user, looked at instead of finding one. progress(text) is
    called from this thread with what is being looked at. cancelled(): True when the search must stop (a newer
    search, the window closed); it is looked at between pages, repositories and pieces of a download, and the
    search then raises Cancelled."""
    _tls.cancelled = cancelled
    # past DEADLINE no new page, file or repository is started; one being read stops TIMEOUT seconds later at most
    _tls.deadline = time.monotonic() + DEADLINE + TIMEOUT
    try:
        return _search(term, progress, site)
    finally:
        _tls.cancelled = _tls.deadline = None


def _search(term, progress, site):
    say = progress or (lambda _t: None)
    end = time.monotonic() + DEADLINE
    term = (term or "").strip()
    if not online.valid_term(term):
        raise Error(_("Type a package name: letters, digits and . _ + - only."))
    arch = _arch()
    program = known.find(term, arch)
    if program and not site and (got := _known_search(program, arch, end, say)):
        return got
    if site:
        site = _https(site if "://" in site else "https://" + site)
        if not site.startswith("https://") or not urllib.parse.urlsplit(site).hostname:
            raise Error(_("Only https addresses are allowed."))
        places = [(site, _("the address you wrote"), TYPED, "")]
    else:
        say(_("Looking for the web site of {name}…").format(name=term))
        places = sites(term)
    found, pages_read, rpm_links, ref_links = [], [], {}, {}

    def rpm_found(url, page, where, final="", chain=(), listed=False):
        if url not in rpm_links:
            rpm_links[url] = dict(url=url, page=page, final=final, chain=list(chain), how=where[0],
                                  origin=where[1], origin_name=where[2], listed=listed)

    def ref_found(url, page, where):
        if url not in ref_links:
            ref_links[url] = dict(url=url, page=page, how=where[0], origin=where[1], origin_name=where[2])

    for place, how, origin, origin_name in places[:SITES * 2]:
        _check_cancel()
        say(_("Reading {site}…").format(site=urllib.parse.urlsplit(place).hostname))
        todo, seen, n, files = [(place, 99, place, False)], set(), 0, 0
        while todo and n < PAGES_PER_SITE and files < FILES_PER_SITE and time.monotonic() < end:
            _check_cancel()
            todo.sort(key=lambda x: -x[1])
            url, _score, came_from, listed = todo.pop(0)
            if url in seen:
                continue
            seen.add(url)
            try:
                final, text, links = _read_page(url)
            except NotAPage as e:  # a download button: an RPM for this computer or a .flatpakref is kept,
                files += 1           # anything else left out
                if _rpm_name_ok(e.filename, arch):
                    rpm_found(url, came_from, (how, origin, origin_name), e.final, e.chain, listed)
                elif e.filename.lower().endswith(".flatpakref"):
                    ref_found(url, came_from, (how, origin, origin_name))
                continue
            except Error:
                continue
            n += 1
            pages_read.append(final)
            for c in candidates(text, links, final):
                c.update(how=how, origin=origin, origin_name=origin_name)
                found.append(c)
            hrefs = getattr(links, "hrefs", frozenset())
            for h, _t in links:
                h = h.split("#", 1)[0]
                if _rpm_link(h, arch):  # an .rpm written in the page: on any https site (often a CDN or GitHub)
                    rpm_found(h, final, (how, origin, origin_name), listed=h in hrefs)
                elif h.startswith("https://") and urllib.parse.urlsplit(h).path.lower().endswith(".flatpakref"):
                    ref_found(h, final, (how, origin, origin_name))
            if "raw.githubusercontent.com" in final:
                continue
            for h, t in links:
                h = h.split("#", 1)[0]
                if h.startswith("https://") and _same_site(h, place) and h not in seen:
                    score = _link_score(h, t)
                    if score:
                        todo.append((h, score, final, h in hrefs))
    # .repo files → the repositories they define
    defs, files = [], set()
    for c in found:
        if c["kind"] != "repofile":
            defs.append(dict(c, repo_file=""))
            continue
        url = _https(c["url"])
        if url in files or time.monotonic() > end:
            continue
        files.add(url)
        _check_cancel()
        try:
            for r in _repo_file(url):
                if r.get("enabled", "1").strip() != "0":
                    defs.append(dict(r, page=c["page"], how=c["how"], origin=c["origin"],
                                     origin_name=c["origin_name"], repo_file=url, gpgkey=r["gpgkey"] or c["gpgkey"]))
        except Error:
            continue
    from .repoprio import url_problem
    results, done, skipped = [], set(), []
    for d in defs:
        base, why = _expand(d["url"])
        if base and url_problem(base):
            base, why = None, url_problem(base)
        if not base:
            skipped.append((d["url"], why))
            continue
        if base in done:
            continue
        if len(done) >= REPOS_MAX or time.monotonic() > end:
            skipped.append((base, _("there was no time left to check it")))
            continue
        done.add(base)
        _check_cancel()
        say(_("Checking the repository {url}…").format(url=base))
        try:
            result = _check_repo(d, base, term)
        except Cancelled:
            raise
        except Error as e:
            skipped.append((base, str(e)))
            continue
        except Exception:  # a damaged answer of one repository must not stop the others
            skipped.append((base, _("its answer could not be read")))
            continue
        if result is None:
            skipped.append((base, _("it has no package with this name")))
            continue
        results.append(result)
    results.sort(key=lambda r: (not r["trusted"], {"suse": 0, "any": 1, "rhel": 2}[r["distro"]],
                                not r["signed_by_key"]))
    rpms = _rpm_files(term, list(rpm_links.values()), arch, end, say)
    flatpaks = _author_flatpaks(term, list(ref_links.values()), end)
    theirs = {_base_domain(_host_of(u)) for u in (program.page, program.url, program.repo) if u} if program else ()
    if (site and not (results or rpms) and _base_domain(_host_of(site)) in theirs
            and (got := _known_search(program, arch, end, say))):
        return dict(got, pages=pages_read, flatpaks=flatpaks)  # the page typed does not say it, but it is theirs
    return {"results": results, "sites": [(u, h) for u, h, _o, _n in places], "pages": pages_read,
            "skipped": skipped, "out_of_time": time.monotonic() > end, "rpms": rpms, "flatpaks": flatpaks}


def _known_search(program, arch, end, say):
    """What the address of a program of known.py gives now, checked like anything found on a page: what search()
    returns, or None when it does not answer, or when its authors' key does not sign it (the search then goes on)."""
    how = _("an address that Zypp Desk knows: its authors always publish the newest version there")
    say(_("Reading {site}…").format(site=_host_of(program.repo or program.url)))
    results, rpms = [], []
    try:
        if program.repo:
            d = dict(url=program.repo, gpgkey=program.key, name=program.title, section=program.match, page=program.page,
                     how=how, origin=KNOWN, origin_name="")
            r = _check_repo(d, program.repo, program.match, first=program.package)
            if r and r["signed_by_key"]:
                results.append(r)
        else:
            link = dict(url=program.url, page=program.page, final="", chain=[], how=how, origin=KNOWN, origin_name="",
                        key_url=program.key)
            rpms = [r for r in _rpm_files(program.package, [link], arch, end, say) if r["name"] == program.package]
    except Cancelled:
        raise
    except Exception:  # not there today, or a damaged answer: the search goes on as for any other program
        return None
    if not results and not rpms:
        return None
    return {"results": results, "sites": [(program.page, how)], "pages": [], "skipped": [], "out_of_time": False,
            "rpms": rpms, "flatpaks": [], "known": True}


def on_flathub(url):
    """True for an address of Flathub (its remote dl.flathub.org, its pages)."""
    host = (urllib.parse.urlsplit(url or "").hostname or "").lower()
    return host == "flathub.org" or host.endswith(".flathub.org")


# the only RuntimeRepo kept in the file flatpak gets: Flathub's own, where the runtimes of most apps come from
FLATHUB_RUNTIME_REPO = "https://dl.flathub.org/repo/flathub.flatpakrepo"
_BRANCH = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,59}")
_BASE64 = re.compile(r"[A-Za-z0-9+/]+={0,2}")
_SPACE = " \t\n\r\f\v"  # g_ascii_isspace


def _key_file(text):
    """{group: {key: value}} of a key file, read as GLib reads it (flatpak's g_key_file_load_from_data): capitals
    count, only '=' separates a key from its value, no [DEFAULT], no lines that go on, the spaces around '=' are not
    part of the key or the value. None for a file GLib would refuse (a line that is not a group, a key or a comment,
    a key before any group) and for one that could be read in two ways: a group or a key written twice, also
    with other capitals (GLib keeps the last one, or merges the groups)."""
    groups, cur = {}, None
    for line in text.split("\n"):
        if line.endswith("\r"):
            line = line[:-1]
        s = line.lstrip(_SPACE)
        if not s or s.startswith("#"):
            continue
        if s.startswith("["):
            end = s.find("]")
            if end < 0 or s[end + 1:].strip(" \t"):
                return None
            name = s[1:end]
            if not name or name in groups:
                return None
            cur = groups[name] = {}
            continue
        if cur is None or "=" not in s:
            return None
        key, value = s.split("=", 1)
        key, value = key.rstrip(_SPACE), value.lstrip(_SPACE)
        if not key or key.lower() in {k.lower() for k in cur}:
            return None
        cur[key] = value
    return groups


def _glib_string(value):
    """A value as g_key_file_get_string gives it (\\s, \\n, \\t, \\r and \\\\ unescaped), or None when GLib would
    refuse it (another escape)."""
    out, i = [], 0
    while i < len(value):
        if value[i] != "\\":
            out.append(value[i])
            i += 1
            continue
        c = {"s": " ", "n": "\n", "t": "\t", "r": "\r", "\\": "\\"}.get(value[i + 1:i + 2])
        if c is None:
            return None
        out.append(c)
        i += 2
    return "".join(out)


def flatpak_ref(text):
    """What a .flatpakref file installs, read as flatpak reads it (_key_file): dict(app_id, title, remote_url,
    branch, runtime, runtime_repo, gpg_key, signed), or {} when it is not one or could be read in two ways. The
    remote must be an https address that migrate.check_url accepts (one line, no spaces); without Branch, the
    branch is master, as flatpak takes it. runtime: IsRuntime is true or 1 (what GLib reads as true). runtime_repo
    is kept only when it is Flathub's own (FLATHUB_RUNTIME_REPO); SuggestRemoteName is never kept. gpg_key is the
    base64 of GPGKey without spaces, checked by ref_key; signed only says that there is one yet. title is '' when
    the file has none."""
    from .migrate import check_url
    groups = _key_file(text) if isinstance(text, str) else None
    s = (groups or {}).get("Flatpak Ref")
    if s is None:
        return {}
    app, url = s.get("Name", ""), s.get("Url", "")
    if not online.APP_ID_RE.fullmatch(app) or not check_url(url, ("https",)):
        return {}
    branch = s.get("Branch", "master")
    if not _BRANCH.fullmatch(branch):
        return {}
    key = "".join(s.get("GPGKey", "").split())
    if key and not _BASE64.fullmatch(key):
        key = "!"  # something that is not base64: there is a key, and it cannot be read (ref_key)
    title = _clean(_glib_string(s.get("Title", "")) or "", 80)
    return {"app_id": app, "title": title, "remote_url": url, "branch": branch,
            "runtime": s.get("IsRuntime", "").strip(_SPACE) in ("true", "1"),
            "runtime_repo": FLATHUB_RUNTIME_REPO if s.get("RuntimeRepo") == FLATHUB_RUNTIME_REPO else "",
            "gpg_key": key, "signed": bool(key)}


def _dearmor(data):
    """The bytes of an armored OpenPGP block (what gpg --export writes without --armor)."""
    lines = data.decode("ascii").splitlines()
    i = lines.index("-----BEGIN PGP PUBLIC KEY BLOCK-----") + 1
    while lines[i].strip():  # armor headers, up to the empty line
        i += 1
    body = []
    for line in lines[i + 1:]:
        if line.startswith(("=", "-----END")):
            break
        body.append(line.strip())
    return base64.b64decode("".join(body), validate=True)


def ref_key(ref):
    """The .flatpakref's key, checked as the Signing keys page reads one (keys.inspect_key): exactly one public key,
    neither revoked nor expired. What flatpak gets is that key written out again from a throwaway keyring (only it,
    keys.armored), never the bytes of the file. A copy of ref with signed, key (fingerprint, name, uids, created,
    expires) and gpg_key (base64 of that copy), or with signed False, key None and key_error (why it cannot be
    used)."""
    out = dict(ref, key=None, key_error="")
    raw = ref.get("gpg_key") or ""
    if not raw:
        out.update(signed=False, gpg_key="")
        return out
    try:
        data = base64.b64decode(raw + "=" * (-len(raw) % 4), validate=True)
        found = keys.inspect_key(data)
        if len(found) != 1:
            raise ValueError(_("The key could not be read."))
        k = found[0]
        if k["revoked"]:
            raise ValueError(_("Its owner revoked this key: it must not be used."))
        if k["expired"]:
            raise ValueError(_("This key has expired."))
        clean = _dearmor(keys.armored(data, k["fpr"]))
    except (ValueError, IndexError, UnicodeDecodeError, OSError, subprocess.SubprocessError) as e:
        out.update(signed=False, gpg_key="", key_error=str(e) or _("The key could not be read."))
        return out
    out.update(signed=True, gpg_key=base64.b64encode(clean).decode("ascii"),
               key={"fingerprint": k["fpr"], "name": k["name"] or k["email"] or "", "uids": k["uids"],
                    "created": k.get("created"), "expires": k.get("expires")})
    return out


def ref_file_text(ref):
    """The .flatpakref that flatpak gets: only Name, Branch, Url, GPGKey, Title and IsRuntime=false, with the values
    that were checked and shown, and RuntimeRepo only when it is Flathub's own. Raises ValueError when a value is not
    one that was checked (nothing else can come in through it)."""
    from .migrate import check_url
    app, branch, url, key = ref.get("app_id", ""), ref.get("branch", ""), ref.get("remote_url", ""), \
        ref.get("gpg_key", "")
    if (not online.APP_ID_RE.fullmatch(app) or not _BRANCH.fullmatch(branch) or not check_url(url, ("https",))
            or not ref.get("signed") or not _BASE64.fullmatch(key)):
        raise ValueError(_("This .flatpakref file cannot be used."))
    lines = ["[Flatpak Ref]", "Name=" + app, "Branch=" + branch, "Url=" + url, "GPGKey=" + key]
    title = _clean(ref.get("title") or "", 80)
    if title:
        lines.append("Title=" + title.replace("\\", "\\\\"))
    lines.append("IsRuntime=false")
    if ref.get("runtime_repo") == FLATHUB_RUNTIME_REPO:
        lines.append("RuntimeRepo=" + FLATHUB_RUNTIME_REPO)
    return "\n".join(lines) + "\n"


def ref_dir():
    """~/.cache/zypp-desk/flatpakref (write_ref_file makes it, 0700: only you can read it or write in it)."""
    return Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "zypp-desk" / "flatpakref"


def ref_path(ref):
    """Where write_ref_file puts the .flatpakref of ref: one file for each content (its SHA-256 in the name)."""
    import hashlib
    digest = hashlib.sha256(ref_file_text(ref).encode("utf-8")).hexdigest()[:16]
    return str(ref_dir() / f"{ref['app_id']}-{ref['branch']}-{digest}.flatpakref")


def write_ref_file(ref):
    """Write the .flatpakref flatpak gets (ref_file_text) to ref_path(ref): the folder 0700, the file 0600, written
    beside it and moved into place (a link there is replaced, never followed). Returns its path."""
    text = ref_file_text(ref)
    path = Path(ref_path(ref))
    d = path.parent
    d.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(d, 0o700)  # also when an earlier run or another program made it with other permissions
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".", suffix=".part")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return str(path)


def _author_flatpaks(term, links, end):
    """The Flatpak apps the authors offer from their own server: the .flatpakref files found, read (small), without
    runtimes and without the ones whose remote is Flathub (that app is in the Flathub tab already). The ones named
    like the program first; one per app. Each one's key is checked (ref_key); elsewhere is the server of the file
    when it is not the page's site."""
    t = _plain(term)
    links.sort(key=lambda x: t not in _plain(urllib.parse.unquote(x["url"])))
    out, apps = [], set()
    for x in links[:FLATPAKS_MAX * 2]:
        if len(out) >= FLATPAKS_MAX or time.monotonic() > end:
            break
        _check_cancel()
        try:
            ref = flatpak_ref(_get(x["url"], MAX_FLATPAKREF).decode("utf-8"))  # GLib wants UTF-8 too
        except (Error, UnicodeDecodeError):
            continue
        if not ref or ref["runtime"] or on_flathub(ref["remote_url"]) or ref["app_id"] in apps:
            continue
        apps.add(ref["app_id"])
        out.append(dict(ref_key(ref), ref_url=x["url"], page=x["page"], how=x["how"], origin=x["origin"],
                        origin_name=x["origin_name"], trusted=x["origin"] in TRUSTED_ORIGINS,
                        elsewhere=file_elsewhere(x["url"], x["page"])))
    return out


def _rpm_files(term, links, arch, end, say):
    """The RPM files for this computer among the links found: what each is, read from its first bytes, and how
    it would be followed (follow_plan). The ones named like the program first; at most RPMS_MAX are read, and one
    per package name."""
    t = _plain(term)
    links.sort(key=lambda x: t not in _plain(urllib.parse.unquote(x["final"] or x["url"]).rsplit("/", 1)[-1])
               and t not in _plain(urllib.parse.unquote(x["url"])))
    out, names = [], set()
    for x in links[:RPMS_MAX * 2]:
        if len(out) >= RPMS_MAX or time.monotonic() > end:
            break
        _check_cancel()
        say(_("Reading an RPM file on {site}…").format(site=urllib.parse.urlsplit(x["url"]).hostname))
        try:
            info = rpm_file(x["url"])
        except Error:
            continue
        if not info or info["arch"] not in (arch, "noarch") or info["name"] in names:
            continue
        names.add(info["name"])
        info.update(page=x["page"], how=x["how"], origin=x["origin"], origin_name=x["origin_name"],
                    trusted=x["origin"] in TRUSTED_ORIGINS, chain=x["chain"] + info["chain"],
                    distro=distro_of(info["file"] + " " + info["release"]), listed=x.get("listed", False),
                    elsewhere=file_elsewhere(x["url"], x["page"]))
        info["follow"] = follow_plan(info)
        info["key_url"], info["key"] = x.get("key_url") or "", None
        if info["key_url"] and info["signers"]:
            info["key"] = file_key(info["key_url"], info["signers"])
        out.append(info)
    out.sort(key=lambda r: (_plain(r["name"]) != t, not r["trusted"]))
    return out
