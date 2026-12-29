# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Jordi Relats and contributors
"""What the prepared changes will do to the packages, before "Do it now…" does them and without a password.

A change says its own name ("Install zoom"), and zypper also brings what that needs: the question says how many packages
in all. The figures are the ones of the windows of Programs and Updates (forecast.py). Here is what is particular to the
prepared changes: files downloaded from the web or opened by you, repositories that these same changes add or enable
(their list is read from where it is, repocontents.py), and locks that they put or take away.

ask() reads the changes (in the window's thread); figures() works them out (in a thread of its own).
"""
import re

from . import backend, forecast, host, repocontents
from .txqueue import install_alias, is_file_target, pkg_ident

PLAIN = re.compile(r"((pattern|product|patch|application):)?[A-Za-z0-9][A-Za-z0-9._+:-]*")


def ask(queue, settings):
    """What figures() needs of these changes, or None when none of them installs or updates a package. A dict:
      jobs       what zypper is asked for: [dict(do "install" | "update", name, evr, repo, file)]
      repos      the repositories they add, for the jobs that name them: [dict(alias, url, priority)]
      enabled    the aliases of the ones they enable, also only for those jobs
      without    the aliases of the ones they remove or disable
      unlock     the locks they take away, lock: the ones they put before (as backend.locks() gives them)
      flatpaks   how many Flatpak apps they install, which zypper does not count
      removals   they also remove something: "Do it now…" has simulated it already, and nothing is worked out here
      clean      at the end, what nothing needs any more is removed"""
    installs = queue.of("install")
    if not installs:
        return None
    ups = {id(a) for a in queue.updates()}
    jobs = []
    for a in installs:
        if is_file_target(a.target, a.opts):
            jobs.append(dict(do="install", name=pkg_ident(a), file=a.target))
            continue
        name, eq, evr = a.target.partition("=")
        jobs.append(dict(do="update" if id(a) in ups else "install", name=pkg_ident(a),
                         evr=evr.strip() if eq else a.opts.get("edition") or "" if install_alias(a) else "",
                         repo=install_alias(a) or "", odd=not PLAIN.fullmatch(name.strip())))
    wanted = {j["repo"] for j in jobs if j.get("repo")}
    repos = [dict(alias=a.target, url=a.opts.get("url") or "", priority=a.opts.get("priority") or 99, type="")
             for a in queue.of("repo-add") if a.target in wanted]
    enabled = {a.target for a in queue.of("repo-modify", "repo-url") if a.opts.get("enabled") is True}
    later = set(map(id, queue._later_locks()))
    return dict(jobs=jobs, repos=repos, enabled=sorted(enabled & wanted),
                without=[a.target for a in queue.of("repo-remove")] +
                [a.target for a in queue.of("repo-modify") if a.opts.get("enabled") is False],
                unlock=[a.target for a in queue.of("unlock")],
                lock=[dict(name=a.target, type=a.opts.get("type", "package"), spec=a.target,
                           repo=a.opts.get("repo", "")) for a in queue.of("lock") if id(a) not in later],
                flatpaks=len(queue.of("flatpak-install")), removals=bool(queue.of("remove")),
                clean=bool(ups) and bool(settings.get("clean_unneeded", True)))


def figures(what, settings):
    """forecast.figures() of what ask() gives, with asked (the names of the packages asked for, as they are inside the
    files) and missing (what was asked for and no list has: it is not counted). None when it cannot be told."""
    if what["removals"] or host.is_remote() and any(j.get("file") for j in what["jobs"]):
        return None  # (the files go to the other computer when the changes are made)
    extra = list(what["repos"])
    if what["enabled"]:  # (asked of zypper: here, in the thread, and not when the question opens)
        try:
            extra += [r for r in backend.repos() if r["alias"] in what["enabled"]]
        except Exception:  # noqa: BLE001 - not known: their packages are then said not to be counted
            pass
    repos, away = [], host.is_remote()
    for r in extra:
        try:
            # (a list that is only downloaded here cannot be read there, where the packages are)
            src = repocontents.source_of(r) or (not away and repocontents.download(r) and repocontents.source_of(r))
        except (OSError, ValueError):
            src = None
        if src and not (away and src[2] == "own"):
            repos.append(dict(alias=r["alias"], priority=int(r.get("priority") or 99), path=src[0], where=src[2]))
    try:
        locks = [lk for lk in backend.locks() if not {lk.get("name"), lk.get("spec")} & set(what["unlock"])]
    except Exception:  # noqa: BLE001 - as forecast.figures(): without them the figures may be a little off
        locks = []
    args = ["--no-recommends"] if settings.get("apply_no_recommends") else []
    return forecast.figures("queue", [], args, dict(settings), locks + what["lock"], what["clean"],
                            more=dict(jobs=what["jobs"], repos=repos, without=what["without"]))

