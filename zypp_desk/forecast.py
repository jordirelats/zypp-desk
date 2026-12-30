# SPDX-License-Identifier: GPL-3.0-or-later
"""What an update, an installation or a removal will do, before it runs and without a password.

zypper only simulates as root. Its solver (libsolv, python3-solv) can be asked as the user, with the lists of the
repositories that zypper keeps in its cache and the rpm database: that is enough for the window that says what will
happen ("2 are added, 38 are updated, 2 are removed"). zypper has the last word when it runs, after it has looked for
what is new; "Simulate" asks zypper itself.

It runs in a process of its own (child(), this file as a program): the pool of every repository takes more than
100 MiB, which go back to the computer when it ends, and the window never waits for the solver.

figures() gives a dict:
  ok          the solver found a way; else problems (its sentences) and nothing more
  new         [[name, version]] packages that are added (a new kernel goes next to the one in use: it is added)
  changed     [[name, old, new]]
  removed     [[name, version]] replaced by others, in the way, or retired by openSUSE
  retired     (dup) of those removed, the names that go because openSUSE has retired them (retired.py); orphaned: the
              ones that the routine's --remove-orphaned takes; broken: the ones of yours that do not work with what is
              new (what they need is no longer there, or they are in the way)
  keep        (dup) [[name, version, "foreign" | "known" | "protected"]] what openSUSE's list could take away though it
              is yours (retired.installed_risk): it is locked while the dup runs, so it is not in removed. goes: the
              names of those that this dup would take; without: dict(removed, clean, disk, retired, orphaned, broken)
              as they would be without keeping them (only with goes)
  clean       [[name, version]] what nothing needs any more afterwards (unneeded.py removes it at the end)
  stuck       the names asked for that cannot be updated on their own (only with the whole update)
  download    bytes to download (what is already in zypper's cache is not counted), disk: bytes more on the disk
  kernel      the version of the new kernel, or ""; restart: whether the computer has to be restarted afterwards
  lists       when the lists of the repositories were last refreshed (seconds since 1970), or 0
  needed      (a removal) of those removed, the ones that need what is removed: they go with it, whatever the options;
              the others were only there for it. auto: the ones that came as dependencies; sizes: name -> bytes
  asked       (the prepared changes, queueforecast.py) the names of the packages asked for; missing: what was asked for
              and no list has: it is not in the figures
or None when it cannot tell: no python3-solv, a cache that cannot be read.

For another computer (host.py) it runs there, as the user, with the copy of this file of the Zypp Desk installed there
(THERE): its repositories, its packages and its python3-solv. None when that Zypp Desk is from before 2.1.0.
"""

import json
import os
import re
import subprocess
import sys
import threading

if __name__ == "__main__":  # the child: python3 -I forecast.py
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from zypp_desk import backend, host, protect, retired, unneeded
else:
    from . import backend, host, protect, retired, unneeded

KERNEL = re.compile(r"kernel-(default|longterm|pae|vanilla|rt|azure|kvmsmall|64kb|preempt|slowroll)")
PACKAGES_CACHE = "/var/cache/zypp/packages"
TIMEOUT_S = 90
THERE = "/usr/share/zypp-desk/zypp_desk/forecast.py"  # where the package puts this file


def figures(kind, names=(), args=(), settings=None, locks=None, clean=True, more=None):
    """kind: "dup" (the whole system), "update-all" (the same on Leap, with 'zypper update'), "update" (only names),
    "install" (names), "remove" (names; args with "--clean-deps": also what only they needed) or "queue" (the prepared
    changes: more, from queueforecast.py). args: the options of the zypper command that change what it does.
    clean: whether what nothing needs any more is removed at the end. To be called in a thread."""
    settings = settings or {}
    if kind == "dup" and any(a.split("=", 1)[0] in ("-r", "--repo") for a in args):
        return None  # zypper then reads only that repository: what comes from the others counts as in none
    if locks is None:
        try:
            locks = backend.locks()
        except Exception:  # noqa: BLE001 - without them the figures may be a little off, not wrong in kind
            locks = []
    ask = dict(kind=kind, names=list(names), args=list(args), clean=bool(clean),
               locks=[{k: lk.get(k) or d for k, d in LOCK.items()}
                      for lk in locks or []],
               auto_deps=list(settings.get("auto_deps") or []), promised=unneeded.promised(settings),
               held=unneeded.held(settings), known=list(settings.get("kept_retired") or []),
               protected=[k.split(":", 1)[1] for k in sorted(protect.protected(settings)) if k.startswith("rpm:")],
               more=more or {})
    now = []  # what zypper itself does not need now: asked at the same time (a thread)
    look = threading.Thread(target=lambda: now.append(_unneeded_now()), daemon=True)
    if ask["clean"] and kind in CLEANS:
        look.start()
    try:
        cmd = ["python3", "-I", THERE] if host.is_remote() else [sys.executable, "-I", os.path.abspath(__file__)]
        r = host.run(cmd, input=json.dumps(ask), text=True, errors="replace", capture_output=True, timeout=TIMEOUT_S)
        out = json.loads(r.stdout) if r.returncode == 0 and r.stdout.strip() else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    for part in [x for x in (out, (out or {}).get("without")) if x and x.get("clean")]:
        look.join(TIMEOUT_S)
        part["clean"] = believable(part["clean"], part.get("clean_now") or [], now[0] if now else None)
        # protected apps: only the window's settings know them
        keep = set(protect.protected_rpms(settings, [n for n, _v in part["clean"]]))
        part["clean"] = [x for x in part["clean"] if x[0] not in keep]
    return out


LOCK = dict(name="", type="package", spec="", range="", repo="")  # what the child needs of a lock (backend.locks())
CLEANS = ("dup", "update-all", "update", "queue")  # what ends by removing what nothing needs any more


def _unneeded_now():
    try:  # (without the repositories it gives the same names, twice as fast: what is needed is among what is installed)
        return unneeded.zypper_unneeded(repos=False)
    except Exception:  # noqa: BLE001 - not known: believable() is then more careful
        return None


def believable(clean, ours, zyppers):
    """Of what this computation says that will be left over (clean: [[name, version]]), what the removal at the end can
    really take: it asks zypper, which knows reasons to keep a package that are not in the packages themselves. What
    the same computation says of the computer as it is now (ours: names), and zypper does not (zyppers: its names, or
    None when they are not known), would be announced at every update and never removed (23/12/2026: rpm-plugin-ima)."""
    wrong = set(ours) - set(zyppers or [])
    return [x for x in clean if x[0] not in wrong]


# ------------------------------------------------------------------ the child
def _flags(solv, solver, kind, args):
    S = solv.Solver
    dup = kind == "dup"
    on = lambda name, default: (True if f"--{name}" in args else False if f"--no-{name}" in args else default)  # noqa: E731
    # (a dup looks at flags of its own, which allow everything unless they are told not to)
    for name, default, flag, dup_flag in (
            ("allow-downgrade", dup, S.SOLVER_FLAG_ALLOW_DOWNGRADE, S.SOLVER_FLAG_DUP_ALLOW_DOWNGRADE),
            ("allow-arch-change", dup, S.SOLVER_FLAG_ALLOW_ARCHCHANGE, S.SOLVER_FLAG_DUP_ALLOW_ARCHCHANGE),
            ("allow-name-change", True, S.SOLVER_FLAG_ALLOW_NAMECHANGE, S.SOLVER_FLAG_DUP_ALLOW_NAMECHANGE)):
        solver.set_flag(flag, int(on(name, default)))
        if dup:
            solver.set_flag(dup_flag, int(on(name, default)))
    vendor = on("allow-vendor-change", _vendor_change(dup))
    solver.set_flag(S.SOLVER_FLAG_ALLOW_VENDORCHANGE, int(vendor))
    solver.set_flag(S.SOLVER_FLAG_DUP_ALLOW_VENDORCHANGE, int(vendor))
    solver.set_flag(S.SOLVER_FLAG_IGNORE_RECOMMENDED, int(no_recommends(args)))
    solver.set_flag(S.SOLVER_FLAG_ALLOW_UNINSTALL, int(kind == "remove"))


def no_recommends(args):
    """Whether zypper leaves the recommended packages out: the option of the command, or zypp.conf's own word
    (solver.onlyRequires) when the command says neither."""
    if "--no-recommends" in args:
        return True
    return "--recommends" not in args and yes_or_no("solver.onlyRequires", False)


def yes_or_no(key, default):
    """zypp.conf's own answer to a yes or no, read as libzypp does: a word it does not know is its default."""
    try:
        from zypp_desk import zyppconf
        value = None
        for _path, values in zyppconf.Snapshot().files():
            value = values.get(key, value)
        value = str(value if value is not None else "").strip().lower()
        return value not in ("0", "no", "off", "false", "never", "-") if default else \
            value in ("1", "yes", "on", "true", "always", "+")
    except Exception:  # noqa: BLE001 - an unreadable file: libzypp's own default
        return default


def _vendor_change(dup):
    return yes_or_no("solver.dupAllowVendorChange" if dup else "solver.allowVendorChange", False)


def _listed(pool, solv, products, system):
    """Of what is installed, the names that these products say openSUSE has retired (retired.py)."""
    have = {}
    for s in system.solvables:
        have.setdefault(s.name, []).append(s)
    out = set()
    for d in {str(d) for p in products for d in p.lookup_deparray(solv.SOLVABLE_PROVIDES)}:
        name, limit = retired.entry(d)
        if name in have and (not limit or any(unneeded.in_range(pool, s, limit) for s in have[name])):
            out.add(name)
    return out


def _alone(pool, name):
    """Whether no repository has a package with this name (a disabled one is not read, as zypper does)."""
    return not any(p.name == name and p.repo is not None and p.repo.name != "@System"
                   for p in pool.whatprovides(pool.str2id(name)))


def _yours(solv, pool, system, ask, locks):
    """{name: why} of the installed packages that no repository has and that are yours: they did not come from openSUSE
    (nor as a dependency, nor are they an old library), or they are protected apps. The ones you have locked are not
    here: nothing takes them away. why: see retired.installed_risk()."""
    held = {s.id for s in unneeded.locked_solvables(pool, [lk for lk in locks if unneeded.whole_lock(lk)])}
    auto = unneeded.autoinstalled() | set(ask["auto_deps"])
    shielded, known = set(ask.get("protected") or []), set(ask.get("known") or [])
    out = {}
    for s in system.solvables:
        if s.id in held or ":" in s.name or not (s.name in shielded or not retired.from_opensuse(s.vendor)):
            continue
        if s.name in shielded or s.name not in auto and not unneeded.is_plain_library(solv, s):
            if _alone(pool, s.name):
                out[s.name] = "protected" if s.name in shielded else "known" if s.name in known else "foreign"
    return out


FILES = "@files"  # the repository of the pool with the files that the prepared changes install


def _more_repos(solv, pool, more):
    """What the prepared changes bring to the pool: the repositories they add or enable, and their files."""
    for r in more.get("repos") or []:
        f = solv.xfopen(r["path"])
        if f:
            repo = pool.add_repo(r["alias"])
            repo.add_solv(f) if r["where"] == "zypper" else repo.add_rpmmd(f, None)
            repo.priority = -r["priority"]
            f.close()
    files = {}
    paths = [j["file"] for j in more.get("jobs") or [] if j.get("file")]
    if paths:
        repo = pool.add_repo(FILES)
        for path in paths:
            files[path] = repo.add_rpm(path, solv.Repo.REPO_NO_INTERNALIZE)
        repo.internalize()
    pool.addfileprovides()
    pool.createwhatprovides()
    return files


def _asked(solv, pool, more, files):
    """(the jobs of the prepared changes, the names of the packages they ask for, what no list has)."""
    J, jobs, asked, missing = solv.Job, [], [], []
    by_name = {}
    for s in pool.solvables_iter():
        by_name.setdefault(s.name, []).append(s)
    for j in more.get("jobs") or []:
        name, evr, alias = j["name"], j.get("evr") or "", j.get("repo") or ""
        if j.get("file"):
            s = files.get(j["file"])
            if s:
                jobs.append(pool.Job(J.SOLVER_SOLVABLE | J.SOLVER_INSTALL, s.id))
                asked.append(s.name)
            else:
                missing.append(name)
        elif j["do"] == "update":
            jobs.append(pool.Job(J.SOLVER_SOLVABLE_NAME | J.SOLVER_UPDATE, pool.str2id(name)))
            asked.append(name)
        elif evr or alias:
            some = [s for s in by_name.get(name, []) if s.repo is not pool.installed and s.installable()
                    and (not alias or s.repo.name == alias)
                    and (not evr or evr in (s.evr, s.evr.split(":", 1)[-1], s.evr.rsplit("-", 1)[0]))]
            best = None
            for s in some:
                best = s if best is None or s.evrcmp(best) > 0 else best
            if best is None:
                missing.append(name)
            else:
                jobs.append(pool.Job(J.SOLVER_SOLVABLE | J.SOLVER_INSTALL, best.id))
                asked.append(name)
        elif name in by_name:
            jobs.append(pool.Job(J.SOLVER_SOLVABLE_NAME | J.SOLVER_INSTALL, pool.str2id(name)))
            asked.append(name)
        elif not j.get("odd") and pool.whatprovides(pool.str2id(name)):  # as zypper: what gives something of that name
            jobs.append(pool.Job(J.SOLVER_SOLVABLE_PROVIDES | J.SOLVER_INSTALL, pool.str2id(name)))
        else:
            missing.append(name)
    return jobs, asked, missing


def _jobs(solv, pool, ask, locks):
    J = solv.Job
    jobs = []
    for s in pool.whatprovides(pool.Dep("multiversion(kernel)")):  # zypp.conf: multiversion = ...(kernel)
        jobs.append(pool.Job(J.SOLVER_SOLVABLE | J.SOLVER_MULTIVERSION, s.id))
    for s in unneeded.locked_solvables(pool, locks):
        jobs.append(pool.Job(J.SOLVER_SOLVABLE | J.SOLVER_LOCK, s.id))
    kind = ask["kind"]
    if kind in ("dup", "update-all"):
        jobs.append(pool.Job((J.SOLVER_DISTUPGRADE if kind == "dup" else J.SOLVER_UPDATE) | J.SOLVER_SOLVABLE_ALL, 0))
        return jobs
    if kind == "queue":
        return jobs + ask["jobs"]
    what = {"update": J.SOLVER_UPDATE, "install": J.SOLVER_INSTALL, "remove": J.SOLVER_ERASE}[kind]
    if kind == "remove" and "--clean-deps" in ask["args"]:
        what |= J.SOLVER_CLEANDEPS
        auto = unneeded.autoinstalled() | set(ask["auto_deps"])
        for s in pool.installed.solvables:
            if s.name not in auto:
                jobs.append(pool.Job(J.SOLVER_SOLVABLE | J.SOLVER_USERINSTALLED, s.id))
    for n in ask["names"]:
        name, _eq, evr = n.partition("=")
        if evr:  # one version
            sel = [s for s in pool.solvables_iter() if s.name == name and s.evr in (evr, evr.split(":", 1)[-1])
                   and s.repo is not pool.installed]
            jobs += [pool.Job(J.SOLVER_SOLVABLE | what, s.id) for s in sel[:1]]
        else:
            jobs.append(pool.Job(J.SOLVER_SOLVABLE_NAME | what, pool.str2id(name)))
    return jobs


REQUESTED = "/var/lib/zypp/RequestedLocales"


def _languages(solv, pool, path=None):
    """The languages asked of zypper ('zypper addlocale'): the translations of a program (ibus-lang) come with it, because
    of them. As libzypp: with none, English. After createwhatprovides(), which forgets them."""
    try:
        with open(path or REQUESTED, encoding="utf-8") as f:
            codes = [x.strip() for x in f if x.strip() and not x.startswith("#")]
    except (OSError, UnicodeDecodeError):
        codes = []
    for code in {y for x in codes or ["en"] for y in (x, x.split("_", 1)[0])}:  # (ca_ES: ca too)
        pool.set_namespaceproviders(solv.NAMESPACE_LANGUAGE, pool.str2id(code), True)


def child(ask, solv, pool=None):
    """The answer of figures(), from libsolv (solv) and a pool (the tests give theirs)."""
    more = ask.get("more") or {}
    pool, system = pool or unneeded.update_pool(solv, more.get("without") or ())
    asked = missing = ()
    if ask["kind"] == "queue":
        ask["jobs"], asked, missing = _asked(solv, pool, more, _more_repos(solv, pool, more))
        ask["asked"] = list(asked)
        ask["updates"] = [j["name"] for j in more.get("jobs") or [] if j["do"] == "update" and not j.get("file")]
    if ask["kind"] != "remove":  # (it is about what a program brings with it)
        _languages(solv, pool)
    own = set(ask["promised"]) | set(ask.get("held") or [])  # locks of Zypp Desk, only for an update that did not end
    locks = [lk for lk in ask["locks"] if lk.get("spec") not in own]
    jobs = _jobs(solv, pool, ask, locks)
    tr, problems = _solve(solv, pool, ask, jobs)
    if ask["kind"] == "dup":
        return _with_retired(solv, pool, system, ask, locks, jobs, tr, problems)
    out = dict(ok=False, problems=problems) if problems else _read(solv, pool, system, ask, locks, tr, {})
    if ask["kind"] == "queue":
        out.update(asked=sorted(set(asked)), missing=sorted(set(missing)))
    return out


def _with_retired(solv, pool, system, ask, locks, jobs, first, problems):
    """The dup, and what openSUSE has retired (retired.py). As libzypp does: after a first calculation (first), a second
    one lets go the packages of the list that no repository has. The list is the one of the openSUSE-release there will
    be, a new one or the one that stays. Yours are kept with a lock."""
    J, seen = solv.Job, {}
    option = "--remove-orphaned" in ask["args"]  # the routine asks for it: then every package that no repository has
    # 'dup --from' looks at one repository, and libzypp does not look at the list then
    on = not any(a.split("=", 1)[0] == "--from" for a in ask["args"]) \
        and yes_or_no("solver.upgradeRemoveDroppedPackages", True)
    have = {s.name for s in system.solvables}
    release = [s for s in pool.whatprovides(pool.Dep("product()")) if s.repo is not None]
    if first is not None:
        there = {s.id for s in [*first.newsolvables(), *first.keptsolvables()]}
        release = [s for s in release if s.id in there]
    listed = _listed(pool, solv, release, system) if on or option else set()
    names = have if option else listed
    yours = _yours(solv, pool, system, ask, locks)
    keep = {n: why for n, why in yours.items() if n in listed and (why == "protected" or not option)}
    version = {s.name: s.evr for s in system.solvables if s.name in yours}

    def problem(texts, lock=False):  # lock: only because a protected app stays
        return dict(ok=False, problems=texts, lock=lock, keep=[[n, version[n], why] for n, why in sorted(keep.items())])

    if problems:  # to be solved first; afterwards the same dup runs, and it must not take them either
        return problem(problems)
    # What the first calculation does not keep goes for another reason: it does not work with what is new. A lock would
    # only stop the whole update, so of yours only a protected app has it (and you are asked).
    several = {s.id for s in pool.whatprovides(pool.Dep("multiversion(kernel)"))}
    stay, coming = {s.id for s in first.keptsolvables()}, {s.name for s in first.newsolvables()}
    before = {s.name for s in system.solvables if s.id not in stay and s.id not in several} - coming
    keep = {n: why for n, why in keep.items() if why == "protected" or n not in before}
    tr, loose = first, None
    if names:
        drop = [pool.Job(J.SOLVER_SOLVABLE_ALL | J.SOLVER_DROP_ORPHANED, 0)] if option else \
            [pool.Job(J.SOLVER_SOLVABLE_NAME | J.SOLVER_DROP_ORPHANED, pool.str2id(n)) for n in sorted(names)] + \
            [pool.Job(J.SOLVER_SOLVABLE | J.SOLVER_INSTALL, s.id) for s in release if s.repo is not pool.installed]
        tr = _solve(solv, pool, ask, jobs + drop)[0] or first
        jobs = jobs + drop
    stay = {s.id for s in tr.keptsolvables()}
    goes = sorted({s.name for s in system.solvables if s.name in keep and s.id not in stay}
                  - {s.name for s in tr.newsolvables()})
    if goes:
        loose = tr
        tr, texts = _solve(solv, pool, ask, jobs + [pool.Job(J.SOLVER_SOLVABLE | J.SOLVER_LOCK, s.id)
                                                    for s in system.solvables if s.name in keep])
        if tr is None:
            return problem(texts, lock=True)
    # a kernel or a module of it that zypper lets go is said too (_read keeps the others: purge-kernels looks after them)
    drops = {s.name for s in system.solvables if s.id in several and s.name in names and _alone(pool, s.name)}
    out = _read(solv, pool, system, ask, locks, tr, seen, drops)
    replaced = _replaced(solv, pool, system, first, before)

    def why(removed):
        gone = {n for n, _v in removed}
        return dict(retired=sorted((gone - before) & listed), orphaned=sorted(gone - before - listed),
                    broken=sorted((gone & before & set(yours)) - replaced))

    out.update(why(out["removed"]), keep=[[n, version[n], why_] for n, why_ in sorted(keep.items())], goes=goes)
    if loose is not None:
        other = _read(solv, pool, system, ask, locks, loose, seen, drops)
        out["without"] = dict({k: other[k] for k in ("removed", "clean", "clean_now", "disk")}, **why(other["removed"]))
    return out


def _replaced(solv, pool, system, tr, names):
    """Of these installed packages, the ones that a new package takes the place of (it obsoletes them)."""
    there = {s.id: s.name for s in system.solvables if s.name in names}
    return {there[s.id] for new in tr.newsolvables() for d in new.lookup_deparray(solv.SOLVABLE_OBSOLETES)
            for s in pool.whatprovides(d) if s.id in there}


def _solve(solv, pool, ask, jobs):
    """(the transaction, []) or (None, the problems). The transaction must be kept in a variable while it is read."""
    solver = pool.Solver()
    _flags(solv, solver, ask["kind"], ask["args"])
    problems = solver.solve(jobs)
    if problems:
        return None, [str(p) for p in problems][:20]
    return solver.transaction(), []


def _read(solv, pool, system, ask, locks, tr, seen, drops=()):
    """What a transaction changes, in the words of figures(). seen: see unneeded.needed(). drops: the kernels and their
    modules that go because no repository has them."""
    several = {s.id for s in pool.whatprovides(pool.Dep("multiversion(kernel)"))}
    package = lambda s: ":" not in s.name  # noqa: E731 - products and patterns are not files
    incoming = [s for s in tr.newsolvables() if package(s)]
    kept = [s for s in tr.keptsolvables()]
    kept_ids = {s.id for s in kept}
    gone = {}
    for s in system.solvables:
        if s.id in kept_ids or not package(s):
            continue
        if s.id in several and ask["kind"] != "remove" and s.name not in drops:
            kept.append(s)  # an update never removes the kernel in use: zypper purge-kernels looks after the old ones
            continue
        gone.setdefault(s.name, []).append(s)
    new, changed, kernel, restart = [], [], "", False
    for s in incoming:
        old = gone.get(s.name) if s.id not in several else None
        if old:
            changed.append([s.name, old[0].evr, s.evr])
        else:
            new.append([s.name, s.evr])
        if KERNEL.fullmatch(s.name):
            kernel = s.evr.split(":", 1)[-1].rsplit("-", 1)[0]
        restart = restart or any(str(d).startswith("installhint(reboot-needed)")
                                 for d in s.lookup_deparray(solv.SOLVABLE_PROVIDES))
    names = {s.name for s in incoming if s.id not in several}
    removed = [[n, x.evr] for n, olds in gone.items() if n not in names for x in olds]
    moved = {c[0] for c in changed} | {x[0] for x in new}
    stuck = []
    if ask["kind"] in ("update", "queue"):
        have = {s.name for s in system.solvables}
        wanted = ask["names"] if ask["kind"] == "update" else _newer(pool, system, ask.get("updates") or ())
        stuck = [n for n in wanted if n not in moved and n in have]
    more = {}
    if ask["kind"] == "remove":
        again = pool.Solver()
        _flags(solv, again, "remove", ask["args"])
        needed = set()
        if not again.solve(_jobs(solv, pool, dict(ask, args=[a for a in ask["args"] if a != "--clean-deps"]), locks)):
            tr2 = again.transaction()  # (kept in a variable: without it what it gives is empty)
            stay = {s.id for s in tr2.keptsolvables()}
            needed = {s.name for s in system.solvables if s.id not in stay and package(s)}
        auto = unneeded.autoinstalled() | set(ask["auto_deps"])
        more = dict(needed=sorted(needed & set(gone)), auto=sorted(auto & set(gone)),
                    sizes={n: sum(x.lookup_num(solv.SOLVABLE_INSTALLSIZE) or 0 for x in olds)
                           for n, olds in gone.items()})
    clean, clean_now = [], []
    if ask["clean"] and ask["kind"] in CLEANS:
        after = kept + incoming
        # (what comes in is a dependency, but not what you asked for by name: that is yours from then on)
        auto = unneeded.autoinstalled() | set(ask["auto_deps"]) | set(ask["promised"]) | \
            ({x[0] for x in new} - set(ask.get("asked") or ()))
        clean = [[s.name, s.evr] for s in unneeded.left_over(solv, pool, after, auto, locks, seen)]
        if clean:  # the same, of the computer as it is now, without the old libraries zypper never counts: believable()
            there = [s for s in system.solvables if package(s)]
            old = {s.name for s in unneeded.orphan_libraries(solv, there, unneeded.libraries_in_repos(pool, there))}
            clean_now = sorted({s.name for s in unneeded.left_over(solv, pool, there, auto, locks, seen)} - old)
    return dict(ok=True, problems=[], new=sorted(new), changed=sorted(changed), removed=sorted(removed),
                clean=sorted(clean), clean_now=clean_now, stuck=stuck, download=sum(_to_download(solv, s) for s in incoming),
                disk=1024 * int(tr.calc_installsizechange()), kernel=kernel, restart=bool(restart or kernel),
                lists=backend.repos_refreshed_at() or 0, **more)


def _newer(pool, system, names):
    """Of these names, the ones some list has a newer version of than the one installed."""
    mine = {}
    for s in system.solvables:
        if s.name in names:
            mine.setdefault(s.name, []).append(s)
    out = set()
    for s in pool.solvables_iter():
        if s.name in mine and s.repo is not pool.installed and all(s.evrcmp(x) > 0 for x in mine[s.name]):
            out.add(s.name)
    return [n for n in names if n in out]


def _to_download(solv, s):
    """Its size, or 0 when zypper has it already (downloaded by an earlier step)."""
    size = s.lookup_num(solv.SOLVABLE_DOWNLOADSIZE) or 0
    if s.repo.name == FILES:
        return 0
    try:
        where = s.lookup_location()[0]
        if where and os.path.exists(os.path.join(PACKAGES_CACHE, s.repo.name, where)):
            return 0
    except (OSError, TypeError, IndexError):
        pass
    return size


def main():
    ask = json.loads(sys.stdin.read())
    try:
        import solv
    except ImportError:
        return 3
    os.nice(5)
    print(json.dumps(child(ask, solv)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
