# SPDX-License-Identifier: GPL-3.0-or-later
"""What each change made by Zypp Desk did to the installed packages, and how to undo it.

Before a run that may install, remove or update packages, the window takes the list of installed packages (one
'rpm -qa', about half a second); after it, it takes it again. The difference is kept as an "operation" in
~/.local/share/zypp-desk/operations/<time>.json: what was removed, what was installed, and what changed version.
It is the same whether the run ended well, failed half way or was stopped.

Some packages have several versions installed at once (the kernel and its modules: zypp.conf's "multiversion").
So the lists keep every installed version, and a version that came or went is "installed" or "removed"; only a
package with exactly one version before and after is "changed" (an update), also when its architecture changed too. A new kernel next to the others is
"installed", and a kernel taken away by purge-kernels is "removed".

Undoing an operation is the opposite, through the queue (and so through its simulation): put back what it
removed (the version the repositories have now), remove what it installed, and put back the version a package
had before when a repository still has it. For a package with several versions, the exact version: the new
kernel is removed (the others stay) and a removed one is installed again. What cannot be undone (an older
version no repository has any more, often on Tumbleweed) is said before. Only packages are undone: not
repositories, keys, locks, Flatpak apps or firmware. On a computer with Btrfs and snapper, the History page can
also go back to the snapshot taken before, which undoes everything. No Qt; nothing here needs root.

The packages are those of the computer this window looks after (host.py), and the operations stay with this window,
in this user's folder: for another computer (--remote), in a folder of its own (folder()), so that an operation
done there is never offered to be undone here, nor the other way round.
"""

import json
import os
import re
import subprocess
import time
from pathlib import Path

from . import backend, host, webkeep

KEEP = 50  # operations kept; the oldest go
# zypper subcommands that install, remove or update packages: a run with one of them is recorded. "verify" may
# install or remove packages to fix dependencies, and adding or removing a language installs or removes its
# translations.
CHANGING = {"install", "in", "remove", "rm", "update", "up", "dist-upgrade", "dup", "patch", "inr",
            "install-new-recommends", "purge-kernels", "source-install", "si", "removeptf", "rmptf",
            "verify", "ve", "addlocale", "aloc", "removelocale", "rloc"}


def folder():
    """Where the operations are kept: ~/.local/share/zypp-desk/operations, and for another computer a folder of its
    own inside it, named after its SSH destination (hosts/user@laptop.local)."""
    base = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    out = Path(base) / "zypp-desk" / "operations"
    t = host.target()
    if t:
        dest = t["dest"] + (f"-{t['port']}" if t.get("port") else "")
        out = out / "hosts" / (re.sub(r"[^A-Za-z0-9_.@+-]", "_", dest).lstrip(".") or "_")
    return out


def after_subcommand(args):
    """(subcommand, the arguments after it) of a zypper command line; ("", []) when there is none. The global
    options before it (and their values) are left out: '-D' there is --reposd-dir, after it --dry-run."""
    from .runner import zypper_subcommand
    args = list(args)
    sub = zypper_subcommand(args)
    if not sub:
        return "", []
    # where it is: the first word that is neither an option nor a global option's value (as zypper_subcommand)
    i = next(k for k, a in enumerate(args) if a == sub and zypper_subcommand(args[:k + 1]) == sub)
    return sub, args[i + 1:]


def _short_flags(rest, letter):
    """A short option among these arguments has this letter: '-d', '-dl', '-lD'."""
    return any(a.startswith("-") and not a.startswith("--") and len(a) > 1 and letter in a[1:]
               for a in rest if a != "--")


def is_dry_run(args):
    """'zypper … --dry-run' (or -D after the subcommand): nothing changes."""
    _sub, rest = after_subcommand(args)
    rest = rest[:rest.index("--")] if "--" in rest else rest
    return "--dry-run" in rest or _short_flags(rest, "D")


def is_download_only(args):
    """'zypper dup -d' and the like (-dl, --download-only, --download=only, --download only): the packages are
    downloaded and nothing is installed."""
    _sub, rest = after_subcommand(args)
    rest = rest[:rest.index("--")] if "--" in rest else rest
    for i, x in enumerate(rest):
        if x in ("--download-only", "--download=only") or (x == "--download" and rest[i + 1:i + 2] == ["only"]):
            return True
    return _short_flags(rest, "d")


def changes_packages(steps):
    """True when one of these steps may install, remove or update packages for real (not a dry run, not a
    download only)."""
    from .runner import zypper_subcommand
    for st in steps:
        if getattr(st, "program", "") != "zypper" or not getattr(st, "root", False):
            continue
        args = list(st.args)
        if zypper_subcommand(args) not in CHANGING or is_dry_run(args) or is_download_only(args):
            continue
        return True
    return False


def snapshot():
    """{"name-epoch:version-release.arch": [name, "epoch:version-release", arch]} of every installed package
    (gpg-pubkey left out): one entry per installed version, so that the kernels and their modules, of which
    several versions are installed at once, are all there. Only the values count (see versions())."""
    try:
        p = host.run(["rpm", "-qa", "--qf", "%{NAME}\\t%{EPOCHNUM}:%{VERSION}-%{RELEASE}\\t%{ARCH}\\n"],
                     capture_output=True, text=True, errors="replace", env=backend.ENV_C, timeout=120)
    except (OSError, subprocess.SubprocessError):
        return None
    if backend.unanswered(p):
        return None  # the other computer does not answer: not "nothing is installed"
    out = {}
    for line in p.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) != 3 or parts[0] == "gpg-pubkey":
            continue
        name, evr, arch = parts
        out[f"{name}-{evr}.{arch}"] = [name, evr, arch]
    return out


def versions(snap):
    """{(name, arch): {"epoch:version-release", ...}}: every installed version of each package."""
    out = {}
    for name, evr, arch in (snap or {}).values():
        out.setdefault((name, arch), set()).add(evr)
    return out


RPMDB_FILES = ("/usr/lib/sysimage/rpm/rpmdb.sqlite", "/usr/lib/sysimage/rpm/Packages.db",
               "/var/lib/rpm/rpmdb.sqlite", "/var/lib/rpm/Packages.db")


def rpmdb_stamp():
    """When the rpm database last changed (its file's time), or None: a snapshot taken after it is still true.
    On another computer, its database (one call for the four places it may be)."""
    try:
        stats = backend.stat_many(RPMDB_FILES)
    except OSError:
        return None
    for f in RPMDB_FILES:
        if stats.get(f) is not None:
            return stats[f].st_mtime_ns
    return None


def plain_evr(evr):
    """'0:1.2-3.1' → '1.2-3.1' (an epoch of 0 is not shown, as zypper does)."""
    return evr[2:] if evr.startswith("0:") else evr


def diff(before, after):
    """dict(removed=[[name, evr, arch]], installed=[...], changed=[[name, old evr, new evr, arch]]).

    Version by version: a version that went is removed and one that came is installed. Only a package with
    exactly one version before and one after, a different one, is changed (an update or a downgrade). So a new
    kernel next to the ones that were there is installed, and purge-kernels removes the old ones."""
    removed, installed, changed = [], [], []
    old_v, new_v = versions(before), versions(after)
    for name, arch in set(old_v) | set(new_v):
        was, now = old_v.get((name, arch), set()), new_v.get((name, arch), set())
        gone, came = was - now, now - was
        if len(was) == 1 and len(now) == 1 and gone and came:
            changed.append([name, next(iter(gone)), next(iter(came)), arch])
            continue
        removed += [[name, evr, arch] for evr in gone]
        installed += [[name, evr, arch] for evr in came]
    several = {name for name in {n for n, _a in [*old_v, *new_v]}
               if any(sum(len(v) for (n, _a), v in lst.items() if n == name) > 1 for lst in (old_v, new_v))} \
        if removed and installed else set()
    removed, installed, moved = _other_architecture(removed, installed, several)
    changed += moved
    for lst in (removed, installed, changed):
        lst.sort(key=lambda x: (x[0], x[-1], x[1:-1]))
    return dict(removed=removed, installed=installed, changed=changed)


def _other_architecture(removed, installed, but=()):
    """(removed, installed, changed) once a package that went in one architecture and came in another one (x86_64 → noarch,
    when a new version has nothing compiled any more) is what it is: the same package, changed. but: the names of which
    several were installed at once, that are left as they are."""
    gone, came = {}, {}
    for lst, where in ((removed, gone), (installed, came)):
        for name, evr, arch in lst:
            where.setdefault(name, []).append((evr, arch))
    same = {n for n in gone.keys() & came.keys() if n not in but and len(gone[n]) == len(came[n]) == 1
            and gone[n][0][1] != came[n][0][1]}
    return ([x for x in removed if x[0] not in same], [x for x in installed if x[0] not in same],
            [[n, gone[n][0][0], came[n][0][0], came[n][0][1]] for n in sorted(same)])


def empty(d):
    return not (d["removed"] or d["installed"] or d["changed"])


def save(title, commands, outcome, d, when=None):
    """Keep an operation; returns it (a dict with its id). outcome: "done", "stopped" or "failed"."""
    when = when or time.time()
    op = dict(id=str(int(when * 1000)), time=when, title=title, commands=list(commands), outcome=outcome, **d)
    f = folder()
    try:
        f.mkdir(parents=True, exist_ok=True)
        tmp = f / f".{op['id']}.tmp"
        tmp.write_text(json.dumps(op, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(f / f"{op['id']}.json")
        for old in sorted(f.glob("*.json"))[:-KEEP]:
            old.unlink(missing_ok=True)
    except OSError:
        pass
    return op


def load_all():
    """Every kept operation, the newest first."""
    out = []
    try:
        files = sorted(folder().glob("*.json"), reverse=True)
    except OSError:
        return out
    for f in files:
        try:
            op = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        # (a file of another shape, written by hand or cut short, is left out: the pages count on these fields)
        if isinstance(op, dict) and "id" in op and isinstance(op.get("time"), (int, float)) \
                and not isinstance(op.get("time"), bool) and 0 <= op["time"] < 1e11:
            out.append(op)
    return out


def mark_undone(op_id, undo_id):
    f = folder() / f"{op_id}.json"
    try:
        op = json.loads(f.read_text(encoding="utf-8"))
        if not isinstance(op, dict):
            return
        op["undone_by"] = undo_id
        tmp = f.with_name(f".{op_id}.tmp")
        tmp.write_text(json.dumps(op, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(f)
    except (OSError, ValueError):
        pass


MANY = 10  # above this many names, zypper is asked for its whole list: 1.7 s, where 300 names one by one take 50


def available_versions(names):
    """{name: {"epoch:version-release" or "version-release", ...}} the enabled repositories have (one zypper
    search, as the user). Not what our own folder of the programs from the web has (webkeep.py): it is only what is
    installed, so what has just been removed is still in zypper's list, and not there any more."""
    names = set(names)
    if not names:
        return {}
    one_by_one = ["--match-exact"] if len(names) <= MANY else []
    root, _code = backend.xml(["search", "--details", *one_by_one, "-t", "package",
                               *(["--", *sorted(names)] if one_by_one else [])])
    out = {}
    if root is None:
        return out
    ours = webkeep.repo_names()
    for s in root.iter("solvable"):
        if s.get("name") not in names or s.get("repository") in ("@System", "(System Packages)", *ours):
            continue
        out.setdefault(s.get("name", ""), set()).add(s.get("edition", ""))
    return out


def _same(evr, editions):
    """True when this "epoch:version-release" is among zypper's editions ("version-release" or "e:v-r")."""
    return evr in editions or plain_evr(evr) in editions


def multiversion_names():
    """The installed packages of which several versions may be installed at once: what provides
    'multiversion(kernel)' (the kernels, their -devel and the kernel modules, as zypp.conf's "multiversion" says by
    default). Installing an older version of one of them adds it next to the others instead of replacing one."""
    try:
        p = host.run(["rpm", "-q", "--whatprovides", "multiversion(kernel)", "--qf", "%{NAME}\\n"],
                     capture_output=True, text=True, errors="replace", env=backend.ENV_C, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return set()
    return {ln.strip() for ln in p.stdout.splitlines() if ln.strip() and " " not in ln.strip()}


def undo_plan(op):
    """What undoing an operation means now, as dict(reinstall=[names], remove=[names], downgrade=[[name, evr]],
    reinstall_exact=[[name, evr]], remove_exact=[[name, evr, arch]], cannot=[[name, why]], nothing_to_do=[names])
    — from the installed packages as they are now, so that what was already put back or taken away again is not
    done twice. reinstall_exact and remove_exact are for packages with several versions installed at once (the
    kernel and its modules): that exact version is installed again or removed, and the other versions stay. Runs
    zypper and rpm: call it in a thread."""
    now = versions(snapshot() or {})
    have = {name for name, _arch in now}  # the names installed now, in any version and architecture
    removed, installed, changed = op.get("removed", []), op.get("installed", []), op.get("changed", [])
    removed, installed, moved = _other_architecture(removed, installed)  # (an operation kept by an older version)
    changed = [*changed, *moved]
    there = {}  # {name: its versions installed now, in any architecture}
    for (name, _arch), evrs in now.items():
        there.setdefault(name, set()).update(evrs)
    names = [r[0] for r in removed] + [c[0] for c in changed]
    avail = available_versions(names)
    multi = multiversion_names() | {name for (name, _arch), evrs in now.items() if len(evrs) > 1}
    plan = dict(reinstall=[], remove=[], downgrade=[], reinstall_exact=[], remove_exact=[], cannot=[],
                nothing_to_do=[])
    for name, evr, arch in removed:
        cur = now.get((name, arch), set())
        if name in multi and cur:
            # another version stays (purge-kernels took an older kernel): that exact version comes back
            if evr in cur:
                plan["nothing_to_do"].append(name)
            elif _same(evr, avail.get(name, ())):
                plan["reinstall_exact"].append([name, plain_evr(evr)])
            else:
                plan["cannot"].append([name, "gone"])
        elif name in have:
            plan["nothing_to_do"].append(name)
        elif name in avail:
            plan["reinstall"].append(name)
        else:
            plan["cannot"].append([name, "gone"])  # no repository has it: a file it came from may still
    before = {r[0] for r in removed}  # what you had already is never taken away, whatever came in its place
    for name, evr, arch in installed:
        cur = now.get((name, arch), set())
        if name in multi and cur:
            # a new kernel next to the others: only that version goes, and never the last one there is
            if evr not in cur:
                plan["nothing_to_do"].append(name)
            elif len(cur) > 1:
                plan["remove_exact"].append([name, evr, arch])
            else:
                plan["cannot"].append([name, "last version"])
        elif name in have and name not in before:
            plan["remove"].append(name)
        else:
            plan["nothing_to_do"].append(name)
    for name, old, new, arch in changed:
        cur = now.get((name, arch), set()) if name in multi else there.get(name, set())
        if name not in have:
            plan["cannot"].append([name, "removed since"])
        elif name in multi and new in cur:
            # installing the old version of a kernel adds it next to the new one: the new one is removed too,
            # but never the last version there is
            back = old in cur or _same(old, avail.get(name, ()))
            if old not in cur:
                if back:
                    plan["reinstall_exact"].append([name, plain_evr(old)])
                else:
                    plan["cannot"].append([name, "old version gone"])
            if back or len(cur) > 1:
                plan["remove_exact"].append([name, new, arch])
        elif old in cur:
            plan["nothing_to_do"].append(name)
        elif name in multi:
            if _same(old, avail.get(name, ())):
                plan["reinstall_exact"].append([name, plain_evr(old)])
            else:
                plan["cannot"].append([name, "old version gone"])
        elif _same(old, avail.get(name, ())):
            plan["downgrade"].append([name, plain_evr(old)])
        else:
            plan["cannot"].append([name, "old version gone"])
    _keep_what_is_needed(plan)
    return plan


def _keep_what_is_needed(plan):
    """What the change installed is not removed when something that stays needs it: a library that came with the new version
    of a program that cannot go back (an update of Tumbleweed: the repositories have the new versions only). Removing it
    would take that program away too."""
    if not plan["remove"]:
        return
    who = backend.needed_by(plan["remove"])
    going, back = set(plan["remove"]), {d[0] for d in plan["downgrade"]}
    stays = set()
    while True:  # (what stays keeps what it needs in its turn)
        more = {n for n in going - stays if set(who.get(n, ())) - (going - stays) - back}
        if not more:
            break
        stays |= more
    plan["remove"] = [n for n in plan["remove"] if n not in stays]
    plan["cannot"] += [[n, "needed"] for n in sorted(stays)]


def short_names(names, n=3):
    """'konsole, dolphin, kate and 33 more' made of the first names; the caller translates "and {n} more"."""
    return list(names[:n]), max(0, len(names) - n)


_SAFE = re.compile(r"^[A-Za-z0-9_.+:-]+$")


def safe_name(name):
    """Package names from a file in the user's folder go to zypper as plain arguments (after '--'): still, only
    names that look like package names are used."""
    return bool(_SAFE.match(name or ""))


_SAFE_EVR = re.compile(r"^[A-Za-z0-9_.+:~^-]+$")


def safe_evr(evr):
    """The same for a version ('1:2.0~rc1-3.1': versions may also have '~' and '^')."""
    return bool(_SAFE_EVR.match(evr or ""))


def exact_target(name, evr, arch=""):
    """The argument that names one installed version for zypper: 'kernel-default.x86_64=7.3.6-1.1' (zypper's
    NAME[.ARCH][OP EDITION]). With the architecture it is about that package only, and the queue keeps it apart
    from an install of another version of the same name (the queue knows a change by what it names)."""
    return f"{name}.{arch}={plain_evr(evr)}" if arch else f"{name}={plain_evr(evr)}"
