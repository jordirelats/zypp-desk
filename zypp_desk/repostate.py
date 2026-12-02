# SPDX-License-Identifier: GPL-3.0-or-later
"""When each repository last published something new, read from zypper's raw cache (readable by everyone).

Two questions answered here: is a repository being updated right now, and is a repository behind
Tumbleweed? After a new Tumbleweed version comes out:
- the mirrors take a few hours to copy it, and until then some packages give "File not found" (404);
- repositories built on top of Tumbleweed (VideoLAN, Packman, OBS projects) rebuild a day or two later, and
  until then their packages may not fit, so an upgrade shows many problems that go away by themselves.

Every repository's repodata/repomd.xml has a <revision> (a Unix time, set when it was published) and the
<timestamp> of each part. Nothing here runs zypper or needs root. The cache is that of the computer this window
looks after (host.py).

Only the repositories that are rebuilt for each Tumbleweed version (rebuilt_for_tumbleweed: OBS projects built for
Tumbleweed or Factory, Packman, VideoLAN) can be "behind": a company's repository (Brave, Google Chrome,
Visual Studio Code…) publishes when the company releases something, so a problem it causes does not go
away by waiting a day or two.

Slowroll (distro.py) is Tumbleweed published about once a month: everything here applies to it, with its own
addresses (…/slowroll/repo/oss). Leap has no "Tumbleweed version": its fixes come as patches, every day, and its
new versions years apart (distro.check_new_leap). On Leap tumbleweed_published() is None, so nothing is "behind"
and the mirrors are never "settling".
"""

import os
import re
import time

from . import backend, distro, host

RAW = "/var/cache/zypp/raw"
HOUR = 3600
# after a new Tumbleweed version, the mirrors may still be copying it for about this long
MIRROR_SETTLE_HOURS = 6
# a repository rebuilt for Tumbleweed is "behind" only while the Tumbleweed it has not caught up with is this new…
BEHIND_MAX_HOURS = 7 * 24
# …and only if it published something in the days before that Tumbleweed (it is kept up to date, not abandoned)
ACTIVE_DAYS = 30
DAY = 24 * HOUR
# Tumbleweed's own repositories: the ones that say which version of Tumbleweed is out
_TW_URL = re.compile(r"download\.opensuse\.org/(tumbleweed/repo/(oss|non-oss)|update/tumbleweed)|"
                     r"/tumbleweed/repo/oss|openSUSE[:_-]?Tumbleweed/?$", re.I)
_TW_ALIAS = re.compile(r"^(openSUSE:)?repo-(oss|non-oss)$|^repo-oss$|tumbleweed-oss$", re.I)


HEAD = 256 * 1024  # what is read of a repomd.xml: the revision and the timestamps are near its start


def _repomd(alias, raw=RAW):
    return os.path.join(raw, alias, "repodata", "repomd.xml")


def published_at(alias, raw=RAW):
    """When the repository with this alias last published new metadata (Unix time), or None."""
    try:
        data = backend.read_head(_repomd(alias, raw), HEAD)
    except OSError:
        return None
    return _published_in(data)


def published_many(aliases, raw=RAW):
    """{alias: published_at(alias)} for many repositories in one go (on another computer, one call)."""
    paths = {a: _repomd(a, raw) for a in aliases}
    try:
        got = host.read_many(list(paths.values()))
    except OSError:
        got = {}
    return {a: _published_in(got.get(p)[:HEAD]) if got.get(p) is not None else None for a, p in paths.items()}


def _published_in(data):
    """The Unix time a repomd.xml (its first bytes) says it was published, or None."""
    data = data.decode("utf-8", "replace")
    m = re.search(r"<revision>\s*(\d{9,11})\s*</revision>", data)
    if m:
        return int(m.group(1))
    stamps = [int(x) for x in re.findall(r"<timestamp>\s*(\d{9,11})\s*</timestamp>", data)]
    return max(stamps) if stamps else None


def _slowroll():
    return distro.kind() == distro.SLOWROLL


def is_tumbleweed(repo):
    """repo: a dict from backend.repos() (alias, url…). True for Tumbleweed's main repository (oss); on Slowroll,
    for Slowroll's."""
    url = repo.get("url") or ""
    alias = repo.get("alias") or ""
    if "non-oss" in url or "non-oss" in alias:
        return False
    return bool(re.search(r"tumbleweed/repo/oss", url, re.I) or _TW_ALIAS.match(alias)
                or (_slowroll() and re.search(r"slowroll/repo/oss", url, re.I)))


def tumbleweed_family(repo):
    """True for any repository of Tumbleweed itself (oss, non-oss, update, openh264…): they are never 'behind'.
    On Slowroll, Slowroll's own."""
    url = repo.get("url") or ""
    return bool(re.search(r"download\.opensuse\.org/(tumbleweed|update/tumbleweed)|codecs\.opensuse\.org", url, re.I)
                or (repo.get("alias") or "").startswith("openSUSE:") or is_tumbleweed(repo)
                or (_slowroll() and re.search(r"(download|cdn)\.opensuse\.org/(update/)?slowroll", url, re.I)))


# OBS projects built for Tumbleweed or Factory ('…/repositories/home:/x/openSUSE_Tumbleweed/', also on a mirror);
# on Slowroll also the ones built for it (openSUSE_Slowroll)
_OBS_TW = re.compile(r"/repositories/.+(tumbleweed|factory)", re.I)
_OBS_SR = re.compile(r"/repositories/.+slowroll", re.I)


def rebuilt_for_tumbleweed(repo):
    """True for a repository that is rebuilt for each new Tumbleweed version: an OBS project built for Tumbleweed
    or Factory, Packman or VideoLAN. A company's repository (Brave, Google Chrome…) is not, even when
    its address says openSUSE_Tumbleweed: it publishes when the company releases something."""
    url = (repo.get("url") or "").lower()
    alias = (repo.get("alias") or "").lower()
    name = (repo.get("name") or "").lower()
    if tumbleweed_family(repo):
        return False
    if _OBS_TW.search(url) or (_slowroll() and _OBS_SR.search(url)):
        return True
    return any(word in text for word in ("packman", "videolan") for text in (url, alias, name))


_URL = re.compile(r"(?:https?|ftp)://[^\s'\"<>]+", re.I)
# the path of Tumbleweed's own repositories on any mirror; not '…/openSUSE_Tumbleweed/' (OBS) nor
# '…/SuSE/Tumbleweed/' (VideoLAN)
_TW_PATH = re.compile(r"/tumbleweed/repo/(oss|non-oss)(/|$)|/update/tumbleweed(/|$)", re.I)
_SR_PATH = re.compile(r"/slowroll/repo/(oss|non-oss)(/|$)|/update/slowroll(/|$)", re.I)


def names_tumbleweed(text):
    """True when a line of zypper's output names a file or a repository of Tumbleweed itself (its address on any
    mirror, or the alias of its repositories in quotes), not an OBS project or VideoLAN built for Tumbleweed."""
    text = text or ""
    if any(_TW_PATH.search(url) or (_slowroll() and _SR_PATH.search(url)) for url in _URL.findall(text)):
        return True
    return any(_TW_ALIAS.match(a) or re.fullmatch(r"(openSUSE:)?update-tumbleweed", a, re.I)
               for a in re.findall(r"'([^'\s]+)'", text))


def tumbleweed_published(repos=None, raw=RAW):
    """When the Tumbleweed version you get now was published (Unix time), or None. repos: backend.repos(), or
    None to look at the cache folder names only. On Slowroll, the Slowroll version; on Leap always None: its main
    repository (also 'repo-oss') is the version it came out with, and its updates come as patches."""
    if distro.kind() == distro.LEAP:
        return None
    aliases = [r["alias"] for r in (repos or []) if r.get("enabled", True) and is_tumbleweed(r)]
    if not aliases:
        try:
            aliases = [n for n in host.listdir(raw) if _TW_ALIAS.match(n)]
        except OSError:
            aliases = []
    times = [t for t in published_many(aliases, raw).values() if t]
    return max(times) if times else None


def hours_since(t, now=None):
    if not t:
        return None
    return max(0.0, ((now or time.time()) - t) / HOUR)


def mirrors_settling(repos=None, raw=RAW, now=None, hours=MIRROR_SETTLE_HOURS):
    """True when a new Tumbleweed came out less than `hours` ago: the mirrors may still be copying it."""
    h = hours_since(tumbleweed_published(repos, raw), now)
    return h is not None and h < hours


def behind_tumbleweed(alias, repos=None, raw=RAW, now=None):
    """True when this repository is rebuilt for Tumbleweed and has not caught up with the current Tumbleweed yet
    (see state()). None when it cannot be told."""
    st = state(repos, raw, now)
    if st["tw_published"] is None or alias not in st["published"]:
        return None
    return alias in st["behind"]


def is_behind(repo, published, tw, tw_hours):
    """The rule of state(): rebuilt for Tumbleweed, last published before the current Tumbleweed, that Tumbleweed
    is at most BEHIND_MAX_HOURS old, and the repository published within ACTIVE_DAYS before it."""
    return bool(published and tw and tw_hours is not None and rebuilt_for_tumbleweed(repo)
                and published < tw and tw_hours < BEHIND_MAX_HOURS and tw - published <= ACTIVE_DAYS * DAY)


def state(repos=None, raw=RAW, now=None):
    """dict(tw_published, tw_hours, settling, published={alias: Unix time} of every enabled repository that is
    not Tumbleweed's own, behind=[aliases of the repositories rebuilt for Tumbleweed that have not caught up yet:
    see is_behind()]) for the windows that explain problems and the 'is it worth waiting?' question."""
    tw = tumbleweed_published(repos, raw)
    out = dict(tw_published=tw, tw_hours=hours_since(tw, now), settling=False, behind=[], published={})
    mine = [r["alias"] for r in repos or [] if r.get("enabled", True) and not tumbleweed_family(r)]
    times = published_many(mine, raw)
    for alias in mine:
        t = times.get(alias)
        if t:
            out["published"][alias] = t
    if tw is None:
        return out
    out["settling"] = out["tw_hours"] < MIRROR_SETTLE_HOURS
    for r in repos or []:
        t = out["published"].get(r["alias"])
        if t and is_behind(r, t, tw, out["tw_hours"]):
            out["behind"].append(r["alias"])
    return out
