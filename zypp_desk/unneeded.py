# SPDX-License-Identifier: GPL-3.0-or-later
"""What is no longer needed, removed at the end of an update ("At the end, remove what is no longer needed").

On Tumbleweed an update leaves things behind: a library whose programs moved to a newer version of it
(libfoo9_1_0 after libfoo9_2_0), a tool that a package needed once. zypper calls them unneeded ('zypper packages
--unneeded'): they came in as a dependency of another package (/var/lib/zypp/AutoInstalled) and nothing you
installed needs them any more. Nothing removes them: they pile up, and one that is not in any repository any more
can stop the next update ("the installed X does not belong to a distupgrade repository and must be replaced").

plan() says what can go, steps() the commands. What you installed yourself never goes on its own, nor what is
locked, a protected app (protect.py), a kernel (zypper purge-kernels looks after them) or Zypp Desk itself.

It must never remove more than it says, as 'zypper remove' did on 26/11/2026 (it took 341 packages that needed
the 13 asked for). So, with libsolv (python3-solv), the same solver as zypper, and the rpm database as it is now:
- each candidate is removed alone, allowing removals, to see what would go with it: a package that needs it and
  only came in as a dependency too goes along (pesign-systemd with pesign: zypper lists pesign, not
  pesign-systemd, which pesign's presence keeps); one you installed, or a locked or protected one, keeps it;
- then all of them together, without allowing removals: libsolv must remove exactly those and nothing else;
- then what only they needed, as 'zypper remove --clean-deps' finds it (libsolv's cleandeps, with what you
  installed marked so): a library that only a removed program used would show up as unneeded only after the
  removal, one layer at each update (libcogl-pango20 and libcogl20 after libclutter-1_0-0); each of them came in as
  a dependency too, none is locked or protected, and together with the others libsolv must again remove exactly
  them and nothing else.
The command names each package with '!' ('zypper install -- !a !b'): zypper refuses, and removes nothing, if
something installed still needs one of them, instead of removing that too. Without libsolv (not installed, or
another computer), each candidate gets its own command, so that one that is still needed only stops itself.

When an update stops because a package is in no repository any more and must be replaced, and nothing will need
it after the update (unused_after_update: the update simulated with libsolv, once with the package kept and once
with it removed), it does not need a question: it is kept as it is during the update (a lock with a comment,
remembered in settings["temp_locks"] with remove_after) and removed at the end, here (plan() unlocks it first).

An old library that is in no repository any more (an orphan: libfoo0_14 once every program uses libfoo0_15) and that
nothing needs goes too, also when zypper counts it as chosen by you, as it does with every package that a command
named once (orphan_libraries): it can never be updated again. Only plain libraries: a program from a web or from a file
is in no repository either, and it always stays.

A package whose vendor or version a chosen solution changed ('zypper install X=version') counts for zypper as
installed by you from then on, though it came in as a dependency: remember_solution_deps() keeps its name in
settings["auto_deps"], so that it can go too when nothing needs it any more.
"""

import configparser
import fnmatch
import glob
import os
import re
import time

from . import backend, host, protect
from .i18n import _, ngettext, pgettext
from .settings import temp_locks_here

AUTO_FILE = "/var/lib/zypp/AutoInstalled"
REPOS_DIR = "/etc/zypp/repos.d"
SOLV_CACHE = "/var/cache/zypp/solv"
# never removed on their own: the kernels and their modules (zypper purge-kernels looks after them), Zypp Desk
NEVER = ("kernel-*", "*-kmp-*", "zypp-desk")
_REPLACED = re.compile(r"the installed (\S+) does not belong to a distupgrade repository and must be replaced")


# ------------------------------------------------------------------ texts
def box_title():
    return _("At the end, remove what is no longer needed")


def phase():
    """The phase of the "working" band (workstrip.phase_name reads it from the steps)."""
    return pgettext("phase", "Remove unneeded")


def lock_comment(now=None):
    """The comment of the lock that keeps a package until the update ends (zypper addlock -m)."""
    return _("Zypp Desk, {date}: removed when the update ends").format(
        date=time.strftime("%d/%m/%Y", time.localtime(int(now or time.time()))))


# ------------------------------------------------------------------ what zypper knows
def autoinstalled():
    """The names of the packages that came in as a dependency of another one (libzypp's own list)."""
    try:
        text = host.read_text(AUTO_FILE)
    except (OSError, UnicodeDecodeError):
        return set()
    return {ln.strip() for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith("#")}


def zypper_unneeded(repos=True):
    """The installed names of 'zypper packages --unneeded'. repos: False, without reading the repositories."""
    return [d["name"] for d in backend.special_list("unneeded", repos=repos) if d.get("installed")]


def _solv():
    """The libsolv module, or None (not installed, or another computer: its files are not here)."""
    if host.is_remote():
        return None
    try:
        import solv
    except ImportError:
        return None
    return solv


def promised(settings):
    """The packages kept during an update to be removed when it ends (settings["temp_locks"], remove_after)."""
    return [r["spec"] for r in temp_locks_here(settings) if r.get("remove_after") and r.get("spec")]


def held(settings):
    """What is locked only so that the dup does not take it away (retired.py): it is unlocked afterwards, and stays."""
    return [r["spec"] for r in temp_locks_here(settings) if r.get("held") and r.get("spec")]


def to_unlock(settings):
    """The locks of Zypp Desk that must not outlive the update they were put for."""
    return list(dict.fromkeys(promised(settings) + held(settings)))


def _never(name):
    return any(fnmatch.fnmatchcase(name, p) for p in NEVER)


def _user_locked(name, locks, settings):
    """Locked, and not by the lock that keeps it until the update ends."""
    mine = set(promised(settings))
    for lk in locks or []:
        if lk.get("type", "package") != "package" or lk.get("spec") in mine and lk.get("name") == name:
            continue
        if fnmatch.fnmatchcase(name, lk.get("name") or ""):
            return True
    return False


def whole_lock(lk):
    """A lock on the package whatever its version and repository. One on some versions, or on one repository, does not
    keep what is installed: zypper may still remove it."""
    return lk.get("type", "package") == "package" and not lk.get("range") and not lk.get("repo")


def locked_solvables(pool, locks):
    """The solvables of the pool that the package locks hold: for a lock on some versions or on one repository, only
    those."""
    locks = [lk for lk in locks or [] if lk.get("type", "package") == "package" and lk.get("name")]
    pats = [lk["name"] for lk in locks if whole_lock(lk)]
    exact = {p for p in pats if not any(c in p for c in "*?[")}
    globs = [p for p in pats if p not in exact]
    out = [s for s in pool.solvables_iter()
           if s.name in exact or any(fnmatch.fnmatchcase(s.name, p) for p in globs)] if pats else []
    for lk in [lk for lk in locks if not whole_lock(lk)]:
        out += [s for s in pool.solvables_iter() if fnmatch.fnmatchcase(s.name, lk["name"])
                and (not lk.get("repo") or s.repo.name == lk["repo"]) and in_range(pool, s, lk.get("range") or "")]
    return out


def in_range(pool, s, rng):
    """Whether a package is in a lock's range ('> 1', as backend.locks() gives it); '': any version is."""
    import solv
    op, _sep, limit = rng.partition(" ")
    if not limit:
        return True
    rel = {"=": solv.REL_EQ, "==": solv.REL_EQ, "!=": solv.REL_LT | solv.REL_GT, "<": solv.REL_LT, ">": solv.REL_GT,
           "<=": solv.REL_LT | solv.REL_EQ, ">=": solv.REL_GT | solv.REL_EQ}.get(op)
    return rel is None or s.matchesdep(solv.SOLVABLE_PROVIDES, pool.Dep(s.name).Rel(rel, pool.Dep(limit)))


# ------------------------------------------------------------------ an old library in no repository
_LIBRARY = re.compile(r"lib[A-Za-z0-9._+-]*[0-9][A-Za-z0-9._+-]*")
_SONAME = re.compile(r"lib[^()/ ]+\.so(\.[^()/ ]+)?\([^)]*\)(\([^)]*\))?")
# where the files of a plain library are; anything else in it (a program, a service, a menu entry) and it is not one
_LIBRARY_FILES = ("/usr/lib64/", "/usr/lib/", "/lib64/", "/lib/", "/usr/share/licenses/", "/usr/share/doc/",
                  "/usr/share/locale/", "/usr/share/man/", "/usr/share/qlogging-categories")
_FASTER = re.compile(r"-x86-64-v[234]$")  # the same library built for newer processors, in a package next to it
_NOT_LIBRARY = ("/usr/lib/systemd/", "/usr/lib/udev/", "/usr/lib/tmpfiles.d/", "/usr/lib/sysusers.d/",
                "/usr/lib/modules/", "/usr/lib/firmware/")


def is_plain_library(solv, s):
    """An installed package that is only a shared library: its name says the version (libfoo0_14), it provides a file
    .so, and it has no file outside the folders of the libraries (a program, a service, a menu entry)."""
    if not _LIBRARY.fullmatch(s.name):
        return False
    if not _FASTER.search(s.name) and not any(_SONAME.fullmatch(str(d).split(" = ")[0]) for d in s.lookup_deparray(solv.SOLVABLE_PROVIDES)):
        return False
    files = [f.str for f in s.Dataiterator(solv.SOLVABLE_FILELIST, None, solv.Dataiterator.SEARCH_FILES)]
    return bool(files) and all(f.startswith(_LIBRARY_FILES) and not f.startswith(_NOT_LIBRARY) for f in files)


def needed(solv, pool, there, auto, seen=None):
    """The ids of the solvables in there (what is installed, or will be) that something needs: what did not come in as
    a dependency, and from it, what each one requires, recommends, or is a supplement of. seen: a dict to give again
    when the same pool is asked twice (who provides what does not change)."""
    ids = {s.id: s for s in there}
    seen = {} if seen is None else seen  # {dependency (its id): the ids of all that provide it}
    by_dep = {}

    def providers(dep):  # (numbers all the way: a computer has some hundred thousand of these)
        got = by_dep.get(dep)
        if got is None:
            every = seen.get(dep)
            if every is None:
                every = seen[dep] = [p.id for p in pool.whatprovides(dep)]
            got = by_dep[dep] = [i for i in every if i in ids]
        return got

    reached, todo = set(), [i for i, s in ids.items() if s.name not in auto]
    extra = [(i, s.lookup_idarray(solv.SOLVABLE_SUPPLEMENTS)) for i, s in ids.items() if s.name in auto]
    extra = [(i, deps) for i, deps in extra if deps]
    while todo:
        while todo:
            i = todo.pop()
            if i in reached:
                continue
            reached.add(i)
            for what in (solv.SOLVABLE_REQUIRES, solv.SOLVABLE_RECOMMENDS):
                # 0: also what it requires for its scripts (Requires(post): nss-mdns and nsswitch-config), which
                # libsolv keeps apart and does not give without asking
                for dep in ids[i].lookup_idarray(what, 0):
                    todo += [p for p in providers(dep) if p not in reached]
        todo = [i for i, deps in extra if i not in reached and any(p in reached for d in deps for p in providers(d))]
    return reached


def orphan_libraries(solv, there, in_repos):
    """Of these solvables, the plain libraries whose name is in no repository (in_repos: the names that are)."""
    return [s for s in there if s.name not in in_repos and is_plain_library(solv, s)]


def libraries_in_repos(pool, there):
    """The names of the libraries in there that some repository has. Every package provides its own name: asking for
    the few that matter is much faster than going through all that the repositories have."""
    return {n for n in {s.name for s in there if _LIBRARY.fullmatch(s.name)}
            if any(p.name == n and p.repo is not None and p.repo.name != "@System"
                   for p in pool.whatprovides(pool.str2id(n)))}


def left_over(solv, pool, there, auto, locks=(), seen=None):
    """What nothing needs any more among the solvables in there, after an update (forecast.py): what came in as a
    dependency, and the old libraries in no repository. The pool has the repositories too. seen: see needed()."""
    auto = set(auto) | {s.name for s in orphan_libraries(solv, there, libraries_in_repos(pool, there))}
    held = {s.id for s in locked_solvables(pool, locks)}
    ok = needed(solv, pool, there, auto, seen)
    return [s for s in there if s.id not in ok and s.name in auto and s.id not in held and not _never(s.name)
            and ":" not in s.name]


# ------------------------------------------------------------------ libsolv
def installed_pool(solv):
    """A libsolv pool with the packages installed now, from the rpm database (zypper's own cache of them may be
    from before the update that just ended)."""
    pool = solv.Pool()
    pool.setarch()
    system = pool.add_repo("@System")
    if not system.add_rpmdb():
        raise OSError(_("The rpm database could not be read."))
    pool.installed = system
    pool.createwhatprovides()
    return pool, system


def _by_name(system):
    out = {}
    for s in system.solvables:
        out.setdefault(s.name, []).append(s)
    return out


def _erase(solv, pool, sols, allow_uninstall):
    """((erased solvables, other changes), problems) of removing these installed solvables."""
    jobs = [pool.Job(solv.Job.SOLVER_SOLVABLE | solv.Job.SOLVER_ERASE, s.id) for s in sols]
    solver = pool.Solver()
    solver.set_flag(solv.Solver.SOLVER_FLAG_ALLOW_UNINSTALL, 1 if allow_uninstall else 0)
    problems = solver.solve(jobs)
    if problems:
        return None, [str(p) for p in problems]
    erased, other = [], []
    tr = solver.transaction()  # kept: its classes read from it
    for c in tr.classify():
        for s in c.solvables():
            (erased if c.type == solv.Transaction.SOLVER_TRANSACTION_ERASE else other).append(s)
    return (erased, other), []


def _closure(solv, pool, system, final, auto, blocked):
    """What only the packages in final needed and nothing else needs (libsolv's cleandeps, as 'zypper remove
    --clean-deps'; what did not come in as a dependency is marked as installed by you). The names to add: each one
    came in as a dependency and none is blocked (a blocked one is kept, and so is what it needs); [] when it does
    not work out."""
    have = _by_name(system)
    user = [s for s in system.solvables if s.name not in auto]
    held = set()
    for _round in range(5):
        jobs = [pool.Job(solv.Job.SOLVER_SOLVABLE | solv.Job.SOLVER_USERINSTALLED, s.id) for s in user]
        jobs += [pool.Job(solv.Job.SOLVER_SOLVABLE | solv.Job.SOLVER_LOCK, s.id)
                 for x in sorted(held) for s in have.get(x, [])]
        jobs += [pool.Job(solv.Job.SOLVER_SOLVABLE | solv.Job.SOLVER_ERASE | solv.Job.SOLVER_CLEANDEPS, s.id)
                 for x in sorted(final) for s in have.get(x, [])]
        solver = pool.Solver()
        solver.set_flag(solv.Solver.SOLVER_FLAG_ALLOW_UNINSTALL, 0)
        if solver.solve(jobs):
            return []
        erased, other = [], []
        tr = solver.transaction()  # kept: its classes read from it
        for c in tr.classify():
            for s in c.solvables():
                (erased if c.type == solv.Transaction.SOLVER_TRANSACTION_ERASE else other).append(s)
        extra = {s.name for s in erased} - set(final)
        if other or any(x not in auto for x in extra):
            return []
        bad = {x for x in extra if blocked(x)}
        if not bad:
            return sorted(extra)
        held |= bad
    return []


def _size(sols, solv):
    return sum(s.lookup_num(solv.SOLVABLE_INSTALLSIZE) or 0 for s in sols)


def _orphans(solv, pool, system, auto, names=None):
    """The old libraries that no repository has and nothing needs (nor recommends), among what is installed now.
    names: the orphans (zypper packages --orphaned); None asks zypper."""
    if names is None:
        try:
            names = [d["name"] for d in backend.special_list("orphaned") if d.get("installed")]
        except Exception:  # noqa: BLE001 - zypper is busy: the next update looks again
            return []
    libs = [s for s in system.solvables if s.name in set(names) and is_plain_library(solv, s)]
    if not libs:
        return []
    ok = needed(solv, pool, list(system.solvables), set(auto) | {s.name for s in libs})
    return list(dict.fromkeys(s.name for s in libs if s.id not in ok))


def plan(settings, only_promised=False, unneeded=None, auto=None, locks=None, solv=None, pool=None, orphans=None):
    """What can go now: dict(remove=[dict(name, edition, size)], kept=[dict(name, why)], unlock=[names],
    how="together"|"each"). only_promised: only the packages kept during an update to be removed now (when "At
    the end, remove what is no longer needed" is off). The other arguments are for the tests: unneeded (names),
    auto (names), locks (backend.locks()), solv and pool ((pool, system)), orphans (names in no repository)."""
    settings = settings or {}
    unlock, mine = to_unlock(settings), list(dict.fromkeys(promised(settings)))
    if solv is None:
        solv = _solv()
    if only_promised:
        cands = list(mine)
    else:
        if unneeded is None:
            unneeded = zypper_unneeded()
        cands = list(dict.fromkeys(list(unneeded) + list(settings.get("auto_deps") or []) + mine))
    if auto is None:
        auto = autoinstalled()
    old = []
    if solv is not None:
        if pool is None:
            pool = installed_pool(solv)
        if not only_promised:
            old = _orphans(solv, *pool, set(auto) | set(settings.get("auto_deps") or []), orphans)
            cands = list(dict.fromkeys(cands + old))
    if locks is None:
        try:
            locks = backend.locks()
        except Exception:
            locks = []
    shielded = set(protect.protected_rpms(settings, cands)) if cands else set()
    kept = []

    def blocked(name):
        if _never(name):
            return _("Zypp Desk does not remove it on its own")
        if name in shielded or protect.protected_rpms(settings, [name]):
            return _("protected")
        if _user_locked(name, locks, settings):
            return _("locked")
        return ""

    ok = []
    for n in cands:
        why = blocked(n)
        if why:
            kept.append(dict(name=n, why=why))
        else:
            ok.append(n)
    if solv is None:  # each in its own command: one that is still needed only stops itself
        return dict(remove=[dict(name=n, edition="", size=0) for n in ok], kept=kept, unlock=unlock, how="each")
    pool, system = pool
    have = _by_name(system)
    allowed = set(auto) | set(ok)
    groups = []
    for n in ok:
        if n not in have:
            continue  # not installed (any more)
        res, problems = _erase(solv, pool, have[n], allow_uninstall=True)
        if res is None:
            kept.append(dict(name=n, why=problems[0] if problems else _("zypper would not remove it")))
            continue
        erased, other = res
        names = {s.name for s in erased}
        bad = sorted(x for x in names - {n} if x not in allowed or blocked(x))
        if other or n not in names:
            kept.append(dict(name=n, why=_("removing it would change other packages")))
        elif bad:
            kept.append(dict(name=n, why=_("still needed by {names}").format(names=", ".join(bad[:3]))))
        else:
            groups.append((n, names))
    final = set()
    for n, names in groups:  # together, without allowing removals: exactly these must go
        trial = final | names
        res, _p = _erase(solv, pool, [s for x in sorted(trial) for s in have[x]], allow_uninstall=False)
        if res is not None and not res[1] and {s.name for s in res[0]} == trial:
            final = trial
        else:
            kept.append(dict(name=n, why=_("it cannot go together with the others")))
    if final and not only_promised:  # and what only they needed, all the layers at once
        deps = set(auto) | set(settings.get("auto_deps") or []) | set(mine) | set(old)
        extra = _closure(solv, pool, system, final, deps, blocked)
        if extra:
            trial = final | set(extra)
            res, _p = _erase(solv, pool, [s for x in sorted(trial) for s in have[x]], allow_uninstall=False)
            if res is not None and not res[1] and {s.name for s in res[0]} == trial:
                final = trial
    remove = [dict(name=x, edition=have[x][0].evr, size=_size(have[x], solv)) for x in sorted(final)]
    return dict(remove=remove, kept=kept, unlock=unlock, how="together")


def steps(p):
    """The commands of a plan(): unlock what was kept until the update ended, then remove. Each runs even if
    the one before failed."""
    from .runner import Step
    out = []
    if p.get("unlock"):
        out.append(Step("zypper", ["-n", "removelock", "--", *p["unlock"]]))
    names = [r["name"] for r in p.get("remove") or []]
    if names and p.get("how") == "together":
        out.append(Step("zypper", ["-n", "install", "--", *("!" + n for n in names)]))
    else:
        out += [Step("zypper", ["-n", "install", "--", "!" + n]) for n in names]
    for st in out:
        st.cond = "always"
        st.phase = phase()
    return out


def removed_by(step):
    """The names a step of steps() removes."""
    if "install" not in step.args or "--" not in step.args:
        return []
    return [a[1:] for a in step.args[step.args.index("--") + 1:] if a.startswith("!")]


# ------------------------------------------------------------------ a package that must be replaced
def replaceable(items):
    """The names of the packages that stop an update because they are in no repository any more and must be
    replaced, when every problem is of that kind (simulation.problem_items); [] otherwise."""
    from .simulation import split_solvable
    names = []
    for it in items or []:
        m = _REPLACED.search(re.sub(r"\s+", " ", it.get("raw") or it.get("text") or ""))
        if not m:
            return []
        names.append(split_solvable(m[1])["name"])
    return list(dict.fromkeys(names))


def _enabled_repos():
    """[(alias, priority)] of the enabled repositories, from their files."""
    out = []
    for f in sorted(glob.glob(os.path.join(REPOS_DIR, "*.repo"))):
        cp = configparser.RawConfigParser(strict=False)
        try:
            cp.read(f, encoding="utf-8")
        except (OSError, configparser.Error, UnicodeDecodeError):
            continue
        for alias in cp.sections():
            if cp.get(alias, "enabled", fallback="1").strip() not in ("1", "yes", "true"):
                continue
            try:
                prio = int(cp.get(alias, "priority", fallback="99") or 99)
            except ValueError:
                prio = 99
            out.append((alias, prio))
    return out


def one_vendor(pool, groups=None):
    """libzypp takes some vendors for one (SUSE and openSUSE, and the groups of vendors.d: a package of one may be updated
    with the other's without a "vendor change"); libsolv, asked from here, knows no such groups. So the packages of a
    group all get the vendor of the first one seen, in this pool only."""
    if groups is None:
        try:
            from . import health
            groups = health.vendor_groups()
        except Exception:  # noqa: BLE001 - an unreadable folder: the two that always go together
            groups = [["suse", "opensuse"]]
    seen, first = {}, {}
    for s in pool.solvables_iter():
        v = s.vendorid
        if v not in seen:
            name = (pool.id2str(v) or "").strip().lower()
            g = next((i for i, group in enumerate(groups) if any(name.startswith(x) for x in group if x)), None)
            seen[v] = v if g is None else first.setdefault(g, v)
        if seen[v] != v:
            s.vendorid = seen[v]


def update_pool(solv, without=()):
    """The pool of an update: what is installed now and the enabled repositories (but the ones of these aliases), from
    zypper's own cache."""
    from . import webkeep
    pool, system = installed_pool(solv)
    ours = webkeep.files_of()  # (as its folder is now: zypper reads it again before it does anything)
    for alias, prio in _enabled_repos():
        if alias in without:
            continue
        path = os.path.join(SOLV_CACHE, alias, "solv")
        files = ours.get(alias)
        if files is None and not os.path.exists(path):
            continue
        r = pool.add_repo(alias)
        if files is not None:
            for f in files:
                r.add_rpm(f, solv.Repo.REPO_NO_INTERNALIZE)
            r.internalize()
        elif not r.add_solv(path):
            continue
        r.priority = -prio  # zypper: a lower number wins; libsolv: a higher one
    one_vendor(pool)
    pool.addfileprovides()
    pool.createwhatprovides()
    return pool, system


def _dup(solv, pool, extra_jobs, locks, vendor_change, no_recommends):
    jobs = list(extra_jobs)
    for s in pool.whatprovides(pool.Dep("multiversion(kernel)")):  # zypp.conf: multiversion = ...(kernel)
        jobs.append(pool.Job(solv.Job.SOLVER_SOLVABLE | solv.Job.SOLVER_MULTIVERSION, s.id))
    jobs += [pool.Job(solv.Job.SOLVER_SOLVABLE | solv.Job.SOLVER_LOCK, s.id) for s in locked_solvables(pool, locks)]
    jobs.append(pool.Job(solv.Job.SOLVER_DISTUPGRADE | solv.Job.SOLVER_SOLVABLE_ALL, 0))
    solver = pool.Solver()
    for flag in (solv.Solver.SOLVER_FLAG_ALLOW_DOWNGRADE, solv.Solver.SOLVER_FLAG_ALLOW_ARCHCHANGE,
                 solv.Solver.SOLVER_FLAG_ALLOW_NAMECHANGE):
        solver.set_flag(flag, 1)
    solver.set_flag(solv.Solver.SOLVER_FLAG_ALLOW_VENDORCHANGE, 1 if vendor_change else 0)
    solver.set_flag(solv.Solver.SOLVER_FLAG_DUP_ALLOW_VENDORCHANGE, 1 if vendor_change else 0)
    solver.set_flag(solv.Solver.SOLVER_FLAG_IGNORE_RECOMMENDED, 1 if no_recommends else 0)
    solver.set_flag(solv.Solver.SOLVER_FLAG_ALLOW_UNINSTALL, 0)
    problems = solver.solve(jobs)
    if problems:
        return None
    tr = solver.transaction()  # kept: its classes read from it
    return {s.name for c in tr.classify() for s in c.solvables() if c.type == solv.Transaction.SOLVER_TRANSACTION_ERASE}


def unused_after_update(names, settings=None, args=(), vendor_change=False, auto=None, locks=None, solv=None,
                        pool=None):
    """Whether these installed packages, which stop the update, can be kept during it and removed when it ends:
    dict(ok, why). Each must have come in as a dependency (or be in settings["auto_deps"]), not be protected or
    a kernel, and nothing may need it after the update: libsolv simulates the update once keeping them (it must
    have no problem) and once removing them (it must remove exactly the same, and them). args: the update's
    zypper arguments (--no-recommends, --allow-vendor-change)."""
    settings = settings or {}
    args = list(args or ())
    if solv is None:
        solv = _solv()
    if solv is None:
        return dict(ok=False, why=_("python3-solv is not installed, or it is another computer"))
    if auto is None:
        auto = autoinstalled()
    auto = set(auto) | set(settings.get("auto_deps") or [])
    shielded = set(protect.protected_rpms(settings, names))
    for n in names:
        if _never(n) or n in shielded:
            return dict(ok=False, why=_("{name} is protected").format(name=n))
        if n not in auto:
            return dict(ok=False, why=_("{name} was installed by you").format(name=n))
    if locks is None:
        try:
            locks = backend.locks()
        except Exception:
            locks = []
    if "--allow-vendor-change" in args:
        vendor_change = True
    elif "--no-allow-vendor-change" in args:
        vendor_change = False
    from .forecast import no_recommends  # (it imports this module)
    no_rec = no_recommends(args)
    if pool is None:
        pool = update_pool(solv)
    pool, system = pool
    mine = [s for s in system.solvables if s.name in set(names)]
    if {s.name for s in mine} != set(names):
        return dict(ok=False, why=_("it is not installed"))
    keep = [pool.Job(solv.Job.SOLVER_SOLVABLE | solv.Job.SOLVER_LOCK, s.id) for s in mine]
    gone = [pool.Job(solv.Job.SOLVER_SOLVABLE | solv.Job.SOLVER_ERASE, s.id) for s in mine]
    kept = _dup(solv, pool, keep, locks, vendor_change, no_rec)
    if kept is None:
        return dict(ok=False, why=_("the update does not work out even keeping it"))
    removed = _dup(solv, pool, gone, locks, vendor_change, no_rec)
    if removed is None or removed != kept | set(names):
        return dict(ok=False, why=_("something will still need it after the update"))
    return dict(ok=True, why="")


def solution_targets(solutions):
    """The names that chosen solutions install at another version or from another vendor ('zypper install
    X=version', which marks X as installed by you)."""
    names = []
    for sol in solutions or []:
        for a in sol.get("actions") or []:
            if isinstance(a, dict) or a.kind != "install" or not (a.opts.get("vendor") or a.opts.get("oldpackage")):
                continue
            names.append(a.target.split("=", 1)[0])
    return list(dict.fromkeys(names))


def remember_solution_deps(settings, solutions, auto=None):
    """After chosen solutions ran: a package they installed at another version or from another vendor that had
    come in as a dependency is remembered in settings["auto_deps"] (saved). auto: autoinstalled() as it was
    BEFORE the solutions ran (they take the package out of it); None reads it now. Returns the names added."""
    names = solution_targets(solutions)
    if not names:
        return []
    if auto is None:
        auto = autoinstalled()
    old = list(settings.get("auto_deps") or [])
    new = [n for n in dict.fromkeys(names) if n in auto and n not in old]
    if new:
        settings["auto_deps"] = old + new
        if hasattr(settings, "save"):
            settings.save()
    return new


def forget(settings, removed=(), unlocked=()):
    """After the removal: the names it removed leave settings["auto_deps"], and the unlocked ones the
    remembered locks (saved)."""
    removed, unlocked = set(removed), set(unlocked)
    deps = [n for n in settings.get("auto_deps") or [] if n not in removed]
    gone = [r for r in temp_locks_here(settings) if r.get("spec") in unlocked]
    locks = [r for r in settings.get("temp_locks") or [] if r not in gone]
    changed = False
    if deps != list(settings.get("auto_deps") or []):
        settings["auto_deps"] = deps
        changed = True
    if len(locks) != len(settings.get("temp_locks") or []):
        settings["temp_locks"] = locks
        changed = True
    if changed and hasattr(settings, "save"):
        settings.save()


def summary(p, size_text=str):
    """The box's line before the update: how many there are now."""
    n = len(p.get("remove") or [])
    if not n:
        return _("none now; looked at again when the update ends")
    size = sum(r.get("size") or 0 for r in p["remove"])
    if size:
        return ngettext("{n} now ({size}); looked at again when the update ends",
                        "{n} now ({size}); looked at again when the update ends", n).format(n=n, size=size_text(size))
    return ngettext("{n} now; looked at again when the update ends", "{n} now; looked at again when the update ends",
                    n).format(n=n)
