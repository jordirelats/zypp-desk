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
  removed     [[name, version]] replaced by others or in the way
  clean       [[name, version]] what nothing needs any more afterwards (unneeded.py removes it at the end)
  stuck       the names asked for that cannot be updated on their own (only with the whole update)
  download    bytes to download (what is already in zypper's cache is not counted), disk: bytes more on the disk
  kernel      the version of the new kernel, or ""; restart: whether the computer has to be restarted afterwards
  lists       when the lists of the repositories were last refreshed (seconds since 1970), or 0
  needed      (a removal) of those removed, the ones that need what is removed: they go with it, whatever the options;
              the others were only there for it. auto: the ones that came as dependencies; sizes: name -> bytes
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
    from zypp_desk import backend, host, protect, unneeded
else:
    from . import backend, host, protect, unneeded

KERNEL = re.compile(r"kernel-(default|longterm|pae|vanilla|rt|azure|kvmsmall|64kb|preempt|slowroll)")
PACKAGES_CACHE = "/var/cache/zypp/packages"
TIMEOUT_S = 90
THERE = "/usr/share/zypp-desk/zypp_desk/forecast.py"  # where the package puts this file


def figures(kind, names=(), args=(), settings=None, locks=None, clean=True):
    """kind: "dup" (the whole system), "update-all" (the same on Leap, with 'zypper update'), "update" (only names), "install" (names) or "remove" (names; args with
    "--clean-deps": also what only they needed). args: the options of the zypper command that change what it does.
    clean: whether what nothing needs any more is removed at the end. To be called in a thread."""
    settings = settings or {}
    if locks is None:
        try:
            locks = backend.locks()
        except Exception:  # noqa: BLE001 - without them the figures may be a little off, not wrong in kind
            locks = []
    ask = dict(kind=kind, names=list(names), args=list(args), clean=bool(clean),
               locks=[dict(name=lk.get("name") or "", type=lk.get("type") or "package", spec=lk.get("spec") or "")
                      for lk in locks or []],
               auto_deps=list(settings.get("auto_deps") or []), promised=unneeded.promised(settings))
    now = []  # what zypper itself does not need now: asked at the same time (a thread)
    look = threading.Thread(target=lambda: now.append(_unneeded_now()), daemon=True)
    if ask["clean"] and kind in CLEANS:
        look.start()
    try:
        cmd = ["python3", "-I", THERE] if host.is_remote() else [sys.executable, "-I", os.path.abspath(__file__)]
        r = host.run(cmd, input=json.dumps(ask), text=True, capture_output=True, timeout=TIMEOUT_S)
        out = json.loads(r.stdout) if r.returncode == 0 and r.stdout.strip() else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    if out and out.get("clean"):
        look.join(TIMEOUT_S)
        out["clean"] = believable(out["clean"], out.get("clean_now") or [], now[0] if now else None)
    if out and out.get("clean"):  # protected apps: only the window's settings know them
        keep = set(protect.protected_rpms(settings, [n for n, _v in out["clean"]]))
        out["clean"] = [x for x in out["clean"] if x[0] not in keep]
    return out


CLEANS = ("dup", "update-all", "update")  # what ends by removing what nothing needs any more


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
    solver.set_flag(S.SOLVER_FLAG_ALLOW_DOWNGRADE, int(on("allow-downgrade", dup)))
    solver.set_flag(S.SOLVER_FLAG_ALLOW_ARCHCHANGE, int(on("allow-arch-change", dup)))
    solver.set_flag(S.SOLVER_FLAG_ALLOW_NAMECHANGE, int(on("allow-name-change", True)))
    vendor = on("allow-vendor-change", _vendor_change(dup))
    solver.set_flag(S.SOLVER_FLAG_ALLOW_VENDORCHANGE, int(vendor))
    solver.set_flag(S.SOLVER_FLAG_DUP_ALLOW_VENDORCHANGE, int(vendor))
    solver.set_flag(S.SOLVER_FLAG_IGNORE_RECOMMENDED, int("--no-recommends" in args))
    solver.set_flag(S.SOLVER_FLAG_ALLOW_UNINSTALL, int(kind == "remove"))


def _vendor_change(dup):
    """zypp.conf's own answer (solver.dupAllowVendorChange, solver.allowVendorChange)."""
    try:
        from zypp_desk import zyppconf
        key = "solver.dupAllowVendorChange" if dup else "solver.allowVendorChange"
        value = None
        for _path, values in zyppconf.Snapshot().files():
            value = values.get(key, value)
        return str(value).strip().lower() in ("true", "yes", "1", "on")
    except Exception:  # noqa: BLE001 - an unreadable file: libzypp's own default
        return False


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


def child(ask, solv, pool=None):
    """The answer of figures(), from libsolv (solv) and a pool (the tests give theirs)."""
    pool, system = pool or unneeded.update_pool(solv)
    locks = [lk for lk in ask["locks"] if lk.get("spec") not in set(ask["promised"])]
    solver = pool.Solver()
    _flags(solv, solver, ask["kind"], ask["args"])
    problems = solver.solve(_jobs(solv, pool, ask, locks))
    if problems:
        return dict(ok=False, problems=[str(p) for p in problems][:20])
    tr = solver.transaction()
    several = {s.id for s in pool.whatprovides(pool.Dep("multiversion(kernel)"))}
    package = lambda s: ":" not in s.name  # noqa: E731 - products and patterns are not files
    incoming = [s for s in tr.newsolvables() if package(s)]
    kept = [s for s in tr.keptsolvables()]
    kept_ids = {s.id for s in kept}
    gone = {}
    for s in system.solvables:
        if s.id in kept_ids or not package(s):
            continue
        if s.id in several and ask["kind"] != "remove":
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
    if ask["kind"] == "update":
        have = {s.name for s in system.solvables}
        stuck = [n for n in ask["names"] if n not in moved and n in have]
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
        auto = unneeded.autoinstalled() | set(ask["auto_deps"]) | set(ask["promised"]) | {x[0] for x in new}
        seen = {}
        clean = [[s.name, s.evr] for s in unneeded.left_over(solv, pool, after, auto, locks, seen)]
        if clean:  # the same, of the computer as it is now, without the old libraries zypper never counts: believable()
            there = [s for s in system.solvables if package(s)]
            old = {s.name for s in unneeded.orphan_libraries(solv, there, unneeded.libraries_in_repos(pool, there))}
            clean_now = sorted({s.name for s in unneeded.left_over(solv, pool, there, auto, locks, seen)} - old)
    return dict(ok=True, problems=[], new=sorted(new), changed=sorted(changed), removed=sorted(removed),
                clean=sorted(clean), clean_now=clean_now, stuck=stuck, download=sum(_to_download(solv, s) for s in incoming),
                disk=1024 * int(tr.calc_installsizechange()), kernel=kernel, restart=bool(restart or kernel),
                lists=backend.repos_refreshed_at() or 0, **more)


def _to_download(solv, s):
    """Its size, or 0 when zypper has it already (downloaded by an earlier step)."""
    size = s.lookup_num(solv.SOLVABLE_DOWNLOADSIZE) or 0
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
