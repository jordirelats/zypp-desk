# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Jordi Relats and contributors
"""Why a package you have is not updated, though a repository has a newer version.

zypper does not say it: the program just is not among the updates. It is one of these (reason()):
  lock      a lock holds it
  vendor    the newer version is another vendor's (openSUSE's, when yours is VideoLAN's): zypper never changes that by itself
  priority  the repository with the newer version has a worse priority than another one that has the package too
  together  same vendor, same priority: it needs other packages to change at the same time (the whole update)

Nothing here changes anything. family(): the packages that have to go to the other vendor together, made from the same
source as the program (vlc, libvlc5, libvlccore9…): one alone conflicts with the rest.
"""

import re

from . import backend, health, repocontents

LEFT = "why_left"  # settings: the packages whose box you have closed ("Leave it as it is"): {name: the reason}


def vendor_name(vendor):
    """A vendor in few words: 'VideoLAN Project (http://www.videolan.org)' → 'VideoLAN Project'."""
    v = re.sub(r"\s*[(<]?https?://\S*", "", vendor or "").strip()
    return v.rpartition("/")[2] if v.startswith("obs://") else v


def short_version(edition, than=""):
    """'1:3.0.23-2.1' → '3.0.23'; whole when only its release is not that of the other one."""
    if than and health._version(edition) == health._version(than):
        return edition.split(":", 1)[-1]
    return health._version(edition).split(":", 1)[-1]


def newer(d):
    """The versions of a package you have that are newer than yours, the newest first (d: backend.search)."""
    have = d.get("installed")
    if not have or d.get("kind") != "package":
        return []
    out = [v for v in d.get("versions") or () if v["status"] in ("not-installed", "other-version", "")
           and v.get("arch") in (have.get("arch"), "noarch") and v.get("repo")
           and backend.vercmp(v["edition"], have["edition"]) > 0]
    best = []
    for v in out:
        at = next((i for i, b in enumerate(best) if backend.vercmp(v["edition"], b["edition"]) > 0), len(best))
        best.insert(at, v)
    return best


def reason(d, repos, locked=False):
    """dict(kind, version, repo (its name), alias, mine, theirs (the vendors)), or None: nothing newer, or not known.
    d: backend.search's; repos: {name: a repository} of the enabled ones. In a thread: it reads the repositories' lists."""
    found = [v for v in newer(d) if v["repo"] in repos]
    if not found:
        return None
    top = found[0]
    if locked:
        return dict(kind="lock", version=top["edition"], repo=top["repo"], alias=repos[top["repo"]]["alias"], mine="", theirs="")
    mine = health._norm_vendor((backend.rpm_query(["-q", "--qf", "%{VENDOR}\\n", "--", d["name"]]) or "").split("\n")[0])
    groups, other = health.vendor_groups(), None
    for v in found:
        r = repos[v["repo"]]
        theirs = repocontents.info(r, d["name"]).get("Vendor") or ""
        if not theirs:
            return None
        what = dict(version=v["edition"], repo=v["repo"], alias=r["alias"], mine=vendor_name(mine), theirs=vendor_name(theirs))
        if health.same_vendor(mine, theirs, groups):
            level = _priority(r)
            before = [x["repo"] for x in d["versions"] if x["repo"] in repos and _priority(repos[x["repo"]]) < level]
            return dict(what, kind="priority", first=before[0]) if before else dict(what, kind="together")
        # (the release says nothing between two vendors: each one counts its own)
        if other is None and backend.vercmp(health._version(v["edition"]), health._version(d["installed"]["edition"])) > 0:
            other = dict(what, kind="vendor")
    return other


def _priority(repo):
    try:
        return int(repo.get("priority") or 99)
    except (TypeError, ValueError):
        return 99


def family(name, alias):
    """[(name, its version in that repository, whether it is older than yours)] of the packages you have that are made
    from the same source as this one, itself first. Those that the repository does not have are left as they are: the
    window that asks says what happens to them. In a thread."""
    rows = [ln.split("|") for ln in (backend.rpm_query(
        ["-qa", "--qf", "%{NAME}|%{SOURCERPM}|%|EPOCH?{%{EPOCH}:}:{}|%{VERSION}-%{RELEASE}\\n"]) or "").splitlines()]
    rows = [r for r in rows if len(r) == 3]
    source = next((r[1] for r in rows if r[0] == name), "")
    have = {r[0]: r[2] for r in rows if r[1] == source and source not in ("", "(none)")} or \
        {r[0]: r[2] for r in rows if r[0] == name}
    root, _code = backend.xml(["search", "--details", "--match-exact", "-t", "package", "--repo", alias, "--", *sorted(have)])
    there = {}
    for s in root.iter("solvable"):
        n, ed = s.get("name"), s.get("edition", "")
        if n in have and s.get("repository") not in ("@System", "(System Packages)") and s.get("status") != "installed" \
                and (n not in there or backend.vercmp(ed, there[n]) > 0):
            there[n] = ed
    return sorted(((n, ed, backend.vercmp(ed, have[n]) < 0) for n, ed in there.items()), key=lambda x: (x[0] != name, x[0]))
