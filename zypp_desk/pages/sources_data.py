# SPDX-License-Identifier: GPL-3.0-or-later
"""Sources (2.0), what is shown about each source: its kind (the groups of the list), the name and the server it
shows, what its kind means, the packages installed from each repository and the signing keys that belong to no
source you have. Only reading: nothing here changes anything.

The installed packages of every repository come from one 'zypper search --installed-only --details' (a few seconds,
in a thread): each installed package with the repository it was found in. A disabled repository is not read by
zypper, so it has none. The keys come from keys.list_keys (who signs each repository's data)."""

import re
import time
import urllib.parse
from pathlib import Path

from .. import backend, repoprio, webkeep
from ..i18n import _, ngettext
from ..style import BLUE, GREEN, GREY, ORANGE, PURPLE

GROUPS = ("opensuse", "companies", "obs", "folders")
# how many rows each group shows in "All" before "and N more ›" (the ones that do not answer always show)
CAPS = {"opensuse": 4, "companies": 3, "obs": 3, "folders": 2}
SYSTEM_PACKAGES = ("(System Packages)", "@System")


def group_titles():
    return {"opensuse": "openSUSE", "companies": _("Companies and projects"), "obs": _("OBS projects"),
            "folders": _("Folders of this computer")}


def is_folder(r):
    url = (r.get("url") or "").lower()
    return url.startswith(("dir:", "file:", "/")) or r.get("type") == "plaindir"


def who_writes(r):
    """Who can put a package in a repository that is a folder of this computer: "desk" (the protected repository of the
    programs from the web: only the helper, file by file), "root" (nobody but the administrator) or "anybody" (a
    folder that others can write: any program of the user's). None when it is not a folder, when the folder is not there, or
    on another computer."""
    import os
    import urllib.parse

    from .. import host, trust, webkeep
    url = r.get("url") or ""
    if not is_folder(r) or host.is_remote() or not url.lower().startswith(("dir:", "file:", "/")):
        return None
    path = url if url.startswith("/") else "/" + urllib.parse.unquote(url.split(":", 1)[1]).lstrip("/")
    real = os.path.realpath(path)
    if real == os.path.realpath(webkeep.folder()):
        return "desk"
    if not os.path.isdir(real):
        return None  # it is not there (a disk that is not plugged in): nothing to say of it
    return "root" if trust.root_safe(real) else "anybody"


def group_of(r):
    """openSUSE's own, a company's or a project's (VideoLAN, Brave, Fedora COPR…), an OBS project, or a folder of
    this computer: the kinds of repoprio.proposal, in four groups."""
    if is_folder(r):
        return "folders"
    prio = repoprio.proposal(r)
    if prio == 99:
        return "opensuse"
    if prio == 105 or (prio == 110 and "/repositories/" in (r.get("url") or "")):
        return "obs"
    return "companies"


_OPENSUSE_PARTS = {"oss": "oss", "non-oss": "non-oss", "openh264": "OpenH264"}


# The colour of the pill that says where a program or a package comes from: the same on every page (Programs, Apps,
# Updates, Keys), so that a repository has one colour everywhere
ORIGIN_COLORS = {"opensuse": GREEN, "repo": PURPLE, "folder": GREY, "none": ORANGE, "web": ORANGE,
                 "flatpak": BLUE}


def origin_kind(r):
    """"opensuse" (openSUSE's own repositories), "folder" (a folder of this computer) or "repo" (any other), for a
    repository's dict (with at least its alias, name and url)."""
    if is_folder(r):
        return "folder"
    return "opensuse" if repoprio.proposal(r) == 99 else "repo"


def origin_color(kind, repo=None):
    """The colour of an origin pill (ORIGIN_COLORS). kind: "repo" with repo, the repository's dict (None when it is
    not known: purple), or one of "opensuse", "folder", "none" (no repository), "web", "flatpak"."""
    if kind == "repo" and repo is not None:
        kind = origin_kind(repo)
    return ORIGIN_COLORS.get(kind, PURPLE)


def title_of(r):
    """The name a source shows: openSUSE's own as "openSUSE (oss)", an OBS project by its project (KDE:Extra, not
    the name its .repo file gives it), a folder by its last two folders, the rest by its name. The name zypper
    knows it by is on its card."""
    name = r.get("name") or r.get("alias") or ""
    group = group_of(r)
    if group == "opensuse":
        m = re.fullmatch(r"(?:repo-)?(.+?)", name)
        part = m.group(1) if m else name
        if name.startswith(("update", "repo-update")) or part.startswith("update"):
            return _("openSUSE (updates)")
        if part.endswith("-debug") or part == "debug":
            return _("openSUSE (debug)")
        if part.endswith("-source") or part == "source":
            return _("openSUSE (source code)")
        if name.startswith("repo-") or (r.get("alias") or "").startswith("openSUSE:"):
            return f"openSUSE ({_OPENSUSE_PARTS.get(part, part)})"
        return name
    if group == "obs":
        parts = repoprio.obs_parts(r.get("url") or "")
        if parts:
            return parts[0].replace(":/", ":")
        return name
    if is_protected(r):
        from .. import webkeep
        return webkeep.name()
    if group == "folders":
        path = folder_path(r)
        tail = "/".join(Path(path).parts[-2:]) if path else name
        return _("Folder: {folder}").format(folder=tail)
    return name


def is_protected(r):
    """Whether it is Zypp Desk's own repository of the programs from the web, the folder that only root can write."""
    import os

    from .. import webkeep
    path = folder_path(r)
    return bool(path) and os.path.normpath(path) == os.path.normpath(webkeep.folder())


def folder_path(r):
    url = r.get("url") or ""
    for prefix in ("dir://", "dir:", "file://", "file:"):
        if url.startswith(prefix):
            return urllib.parse.unquote(url[len(prefix):]).rstrip("/") or "/"
    return url.rstrip("/") if url.startswith("/") else ""


def host_of(url, home=None):
    """The server of an address (cdn.opensuse.org), or a folder with ~ for the home folder."""
    url = url or ""
    if url.startswith(("dir:", "file:", "/")):
        path = folder_path({"url": url})
        home = home if home is not None else str(Path.home())
        return "~" + path[len(home):] if path == home or path.startswith(home + "/") else path
    try:
        return urllib.parse.urlsplit(url).hostname or url
    except ValueError:
        return url


def kind_text(r):
    """What kind of source it is, in a few words, for the card under its name."""
    if is_protected(r):
        return _("Zypp Desk's protected repository · the programs from the web that you have installed")
    if is_folder(r):
        return _("Folder of this computer · files you downloaded yourself")
    prio = repoprio.proposal(r)
    url = (r.get("url") or "").lower()
    if prio == 99:
        return _("openSUSE · the base of the system")
    if prio == 90:
        return _("Codecs · VLC and the codecs come from here")
    if prio == 105:
        return _("OBS project · newer versions made by an openSUSE group")
    if prio == 110 and "copr" in url:
        return _("Fedora COPR · made by one person, for Fedora")
    if prio == 110:
        return _("Personal OBS project · made by one person")
    return _("A company or a project · its own programs")


def signed(r):
    """Whether zypper checks the signatures of this repository (its data, its packages or both)."""
    return bool(r.get("gpgcheck") or r.get("repo_gpgcheck") or r.get("pkg_gpgcheck"))


def proposed(r):
    """(the suggested priority, the name of its kind) of repoprio."""
    prio = repoprio.proposal(r)
    tier = repoprio.tier_of(prio)
    return prio, (tier[0] if tier else "")


# ------------------------------------------------------------------ installed packages by repository

def installed_by_repo():
    """{repository name: [(package, edition, arch)]} of the installed packages, by the repository zypper finds each
    one in ('(System Packages)' for those in none). One zypper call (read only)."""
    root, _code = backend.xml(["--no-refresh", "search", "--installed-only", "--details", "-t", "package"])
    out = {}
    for s in root.iter("solvable"):
        if s.get("status") != "installed":
            continue
        out.setdefault(s.get("repository") or "", []).append((s.get("name") or "", s.get("edition") or "",
                                                               s.get("arch") or ""))
    for rows in out.values():
        rows.sort(key=lambda x: x[0].lower())
    return out


def packages_of(r, installed):
    """The installed packages that came from this repository (zypper names it by its name in a search), or None
    while they are not known."""
    if installed is None:
        return None
    return installed.get(r.get("name") or "", installed.get(r.get("alias") or "", []))


def local_packages(repos, installed):
    """{package: folder} of the packages installed from a folder of this computer (plaindir): the programs
    downloaded from the web, as Programs from the web lists them."""
    out = {}
    if not installed:
        return out
    for r in repos:
        if r.get("type") != "plaindir" or not (r.get("url") or "").startswith("dir:") or webkeep.is_ours(r["url"]):
            continue
        for name, _ed, _arch in packages_of(r, installed) or []:
            out.setdefault(name, folder_path(r))
    return out


# ------------------------------------------------------------------ Flatpak remotes

def merge_remotes(remotes):
    """Remotes with the same name and address in the system and the user's installation are one source:
    [{name, title, url, installations: [remote…]}], system first."""
    out = {}
    for rm in remotes:
        key = (rm.get("name") or "", (rm.get("url") or "").rstrip("/"))
        m = out.setdefault(key, {"name": key[0], "title": rm.get("title") or key[0], "url": rm.get("url") or "",
                                 "installations": []})
        m["installations"].append(rm)
    for m in out.values():
        m["installations"].sort(key=lambda x: x.get("installation") != "system")
    return sorted(out.values(), key=lambda m: (not any(x.get("enabled") for x in m["installations"]),
                                                m["title"].lower()))


def remote_key(m):
    return f"flatpak:{m['name']}|{m['url'].rstrip('/')}"


def remote_check_key(rm):
    """The key of a remote's check, as Repositories keeps it."""
    return f"flatpak:{rm['installation']}:{rm['name']}"


def installations_text(m):
    kinds = {x.get("installation") for x in m["installations"]}
    if kinds == {"system", "user"}:
        return _("system and user")
    return _("system") if "system" in kinds else _("user")


# ------------------------------------------------------------------ signing keys

_GENERIC = {"linux", "package", "packages", "signing", "key", "keys", "repo", "repository", "project", "software",
            "release", "releases", "client", "builder", "composer", "https", "http", "www", "obs", "inc", "gmbh",
            "ltd", "llc", "corp", "team", "build", "service", "stable", "rpm", "gpg", "pre", "nightly", "core",
            "official", "automatic", "for", "the", "and", "com", "org", "net", "io", "de", "dev", "info"}


def _words(text):
    return {w for w in re.findall(r"[a-z0-9][a-z0-9_-]{3,}", (text or "").lower())
            if w not in _GENERIC and not w.isdigit()}


def _domain(host):
    parts = (host or "").lower().split(".")
    return ".".join(parts[-2:]) if len(parts) >= 2 else ""


def key_belongs(k, repos):
    """Whether a signing key belongs to one of these repositories (enabled or not), by its owner: an OBS
    project's key ("KDE:Extra OBS Project") by the project in the address; another key by a word of its name or of
    its e-mail in the repository's alias, name or address (brave, google, firefoxpwa…), or, when its name has no
    such word, by its e-mail's domain. Not by the domain alone: a big company signs several products (the key of
    Skype is microsoft.com's, and Microsoft's repositories for Edge are not Skype's)."""
    name = k.get("name") or ""
    m = re.fullmatch(r"(\S+) OBS Project", name.strip())
    if m:
        path = "/repositories/" + m.group(1).replace(":", ":/")
        return any(path + "/" in (r.get("url") or "") or path + ":/" in (r.get("url") or "") for r in repos)
    email = (k.get("email") or "").lower()
    local, _at, dom = email.partition("@")
    words = _words(name) | _words(local)
    dom = _domain(dom) if not _words(name) else ""
    for r in repos:
        text = " ".join((r.get("alias") or "", r.get("name") or "", r.get("url") or "")).lower()
        if any(w in text for w in words):
            return True
        if dom and not is_folder(r) and _domain(host_of(r.get("url") or "")) == dom:
            return True
    return False


def orphan_keys(keys, repos):
    """The keys nothing uses (keys.list_keys: no repository signs with them, they signed none of your packages,
    openSUSE does not ship them, no vendor keeps them) that belong to no source you have, enabled or not."""
    return [k for k in keys or [] if k.get("group") == "unused" and not k.get("shipped") and k.get("fpr")
            and not key_belongs(k, repos)]


def short_key_name(k):
    """A key's owner in a few words, for a list of names: "KDE:Extra" for "KDE:Extra OBS Project"."""
    name = k.get("name") or k.get("email") or k.get("keyid") or "?"
    name = re.sub(r" OBS Project$| Linux Client Repository$| Repo$", "", name)
    name = re.sub(r",? (GmbH|Inc\.?|Ltd\.?)\b.*$", "", name)
    return re.sub(r"\s*\(.*\)$", "", name).strip() or name


def keys_by_repo(keys):
    """{alias: key} of the key that signs each repository's data (the newest when there are several)."""
    out = {}
    for k in keys or []:
        for alias, _name, _enabled in k.get("repos") or []:
            if alias not in out or (k.get("created") or 0) > (out[alias].get("created") or 0):
                out[alias] = k
    return out


def key_addresses():
    """{alias: where its .repo file says its signing key is (gpgkey=)}, for the repositories that give an address
    that can be asked from here over https: not a file of the computer, not an address with variables."""
    import configparser
    from .. import host
    out = {}
    files = backend.repo_files()
    try:
        texts = host.read_many(files)
    except OSError:
        return out
    for f in files:
        if texts.get(f) is None:
            continue
        cp = configparser.ConfigParser(interpolation=None, strict=False)
        try:
            cp.read_string(backend.decoded(texts[f], errors="replace"), source=f)
        except (configparser.Error, OSError):
            continue
        for alias in cp.sections():
            for url in (cp[alias].get("gpgkey") or "").split():
                if url.lower().startswith("http://"):
                    url = "https://" + url[7:]
                if url.lower().startswith("https://") and "$" not in url:
                    out.setdefault(alias, url)
    return out


# ------------------------------------------------------------------ dates

def day_text(t, now=None):
    """"today", "yesterday", "3 days ago" or the date, for when a repository published its data."""
    if not t:
        return ""
    now = now or time.time()
    days = int((time.mktime(time.localtime(now)[:3] + (0, 0, 0, 0, 0, -1))
                - time.mktime(time.localtime(t)[:3] + (0, 0, 0, 0, 0, -1))) // 86400)
    if days <= 0:
        return _("today")
    if days == 1:
        return _("yesterday")
    if days < 7:
        return ngettext("{n} day ago", "{n} days ago", days).format(n=days)
    return time.strftime("%x", time.localtime(t))
