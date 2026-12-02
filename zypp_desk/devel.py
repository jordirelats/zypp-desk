# SPDX-License-Identifier: GPL-3.0-or-later
"""The -devel and -debuginfo packages of the packages you have (Packages › More).

A -devel package holds the files to build programs that use a library (glibc-devel for glibc); a -debuginfo one
lets a debugger (gdb) or a crash report show where a program failed. find() looks, in the enabled repositories, for
the package '<name>-devel' (or '<name>-debuginfo') of every installed package '<name>' and says which of them you do
not have. It only reads (zypper search and rpm, as the normal user): what the user accepts goes to the queue
(pages/packages.py), and nothing is installed until the queue is applied.

A -debuginfo package only helps with exactly the same build: only one of the same version as the installed package
counts, and it is asked for by its version ('foo-debuginfo=1.2-3.1'). They are usually in a repository of their own
(for openSUSE, repo-debug), which is disabled: then there are none, and find() names it.
"""

import subprocess
from functools import cmp_to_key

from . import backend, host

KINDS = ("devel", "debuginfo")


def norm(edition):
    """An edition as 'epoch:version-release', with the epoch 0 written out: zypper writes '1.2-3' (and '1:1.2-3'
    only when the epoch is not 0), rpm's %{EPOCHNUM} always has it."""
    head, sep, rest = (edition or "").partition(":")
    if sep and head.isdigit():
        return f"{int(head)}:{rest}"
    return f"0:{edition or ''}"


def installed():
    """{name: {normalised edition, …}} of every installed package (one rpm call; the kernel has several)."""
    p = host.run(["rpm", "-qa", "--qf", "%{NAME}\t%{EPOCHNUM}:%{VERSION}-%{RELEASE}\n"], capture_output=True,
                 text=True, errors="replace", env=backend.ENV_C, timeout=180)
    backend.check_answered(p)
    if p.returncode != 0 and not p.stdout.strip():
        raise backend.ZypperError((p.stderr or "").strip()[-500:] or "rpm -qa")
    out = {}
    for line in p.stdout.splitlines():
        name, sep, evr = line.strip().partition("\t")
        if sep and name and name != "gpg-pubkey":
            out.setdefault(name, set()).add(norm(evr))
    return out


def available(kind):
    """{name: {normalised edition: the edition as zypper writes it}} of the packages '…-<kind>' that zypper knows:
    those of the enabled repositories, and the installed ones."""
    root, code = backend.xml(["search", "-t", "package", "--details", "--", f"*-{kind}"])
    out = {}
    if code == backend.EXIT_NO_MATCH:
        return out
    suffix = "-" + kind
    for s in root.iter("solvable"):
        name, edition = s.get("name") or "", s.get("edition") or ""
        if name.endswith(suffix) and s.get("kind", "package") == "package":
            out.setdefault(name, {})[norm(edition)] = edition
    return out


def find(kind):
    """What "Put the -<kind> packages of what you have in the queue…" would put in the queue.

    Returns dict(kind, available, matching, missing, targets, other, off):
      available  how many '…-<kind>' packages zypper knows;
      matching   how many installed packages have their '<name>-<kind>' (installed or not);
      missing    the names of those you do not have, sorted;
      targets    what goes to the queue for each of missing, in the same order (for -debuginfo, with the version
                 of the installed package);
      other      -debuginfo only: the names there only for another version than yours (update first);
      off        the disabled repositories that look like the ones with these packages (repo-debug), when there
                 are none to put in the queue.
    Runs zypper and rpm: call it in a thread."""
    if kind not in KINDS:
        raise ValueError(kind)
    have = installed()
    known = available(kind)
    suffix = "-" + kind
    matching = 0
    missing, targets, other = [], [], []
    for name in sorted(known):
        base = name[:-len(suffix)]
        if not base or base not in have:
            continue
        matching += 1
        if name in have:
            continue
        if kind == "debuginfo":
            same = [known[name][e] for e in have[base] if e in known[name]]
            if not same:
                other.append(name)
                continue
            edition = max(same, key=cmp_to_key(backend.vercmp))
            targets.append(f"{name}={edition}")
        else:
            targets.append(name)
        missing.append(name)
    off = []
    if not missing:
        try:
            off = backend.disabled_repos_like("debug") if kind == "debuginfo" else []
        except (OSError, subprocess.SubprocessError):
            off = []
    return dict(kind=kind, available=len(known), matching=matching, missing=missing, targets=targets, other=other,
                off=off)
