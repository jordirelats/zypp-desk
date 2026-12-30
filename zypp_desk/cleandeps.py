# SPDX-License-Identifier: GPL-3.0-or-later
"""What only one package needed: a first look at what 'zypper remove --clean-deps' would take away too.

It reads the rpm database as the user (one level: the packages this one requires or recommends that nothing
else installed requires or recommends). --clean-deps only removes packages that were installed as dependencies
(zypper lists them in /var/lib/zypp/AutoInstalled), never the ones you installed yourself, so only those count.
zypper's simulation gives the exact list.

Packages that leave together count as one: a program and its bridge package (bridge.py) do not keep each
other's dependencies.

rpm and AutoInstalled are those of the computer this window looks after (host.py).
"""

import io
import os

from . import host

ENV = dict(os.environ, LC_ALL="C")
AUTO_INSTALLED = "/var/lib/zypp/AutoInstalled"


def _rpm(*args):
    p = host.run(["rpm", *args], capture_output=True, text=True, errors="replace", env=ENV, timeout=120)
    return [line.strip() for line in p.stdout.splitlines() if line.strip()]


def _caps(*args):
    return [c.split(" ")[0] for c in _rpm(*args) if not c.startswith(("rpmlib(", "/"))]


def size_of(name):
    out = _rpm("-q", "--qf", "%{SIZE}\\n", name)
    return int(out[0]) if out and out[0].isdigit() else 0


def auto_installed(path=AUTO_INSTALLED):
    """The packages that zypper installed as dependencies (not asked for by you). Missing file: none."""
    try:
        text = host.read_text(path, errors="replace")
    except OSError:
        return set()
    return {x.strip() for x in io.StringIO(text) if x.strip() and not x.lstrip().startswith("#")}


def only_needed_by(name, auto=None, also=()):
    """[(package, installed size)] of the packages that only `name` (and the packages in `also`, which leave
    with it) requires or recommends and that were installed as dependencies (auto: those names; default: read
    AutoInstalled)."""
    leaving = {name, *also}
    caps = []
    for pkg in sorted(leaving):
        caps += _caps("-q", "--requires", pkg) + _caps("-q", "--recommends", pkg)
    if not caps:
        return []
    auto = auto_installed() if auto is None else auto
    providers = set()
    for line in _rpm("-q", "--whatprovides", "--qf", "%{NAME}\\n", *caps):
        if " " not in line and line in auto:  # "no package provides …"; installed by you: zypper keeps it
            providers.add(line)
    providers -= leaving
    out = []
    for dep in sorted(providers):
        provides = _caps("-q", "--provides", dep)
        if not provides:
            continue
        users = set()
        for flag in ("--whatrequires", "--whatrecommends"):
            users.update(x for x in _rpm("-q", flag, "--qf", "%{NAME}\\n", *provides) if " " not in x)
        users -= leaving | {dep}
        if not users:
            out.append((dep, size_of(dep)))
    return out


def _with_launcher(names):
    """Those of these packages that put an entry in the menu of programs."""
    if not names:
        return set()
    lines = _rpm("-q", "--qf", "[%{=NAME} %{FILENAMES}\\n]", *names)
    return {line.split(" ", 1)[0] for line in lines if line.endswith(".desktop") and "/usr/share/applications/" in line}


def goes_with(names, settings=None):
    """Everything that removing these packages takes away, worked out by zypper's solver (forecast.py): a dict with
    parts (what needs them and is nothing without them: translations, plugins), others (what needs them and is
    something of its own: another program, or a package you installed yourself) and only (what only they needed, which
    goes when you want), each [(package, installed size)]. None when the solver cannot tell (another computer, no
    python3-solv): then only_needed_by() gives a first look."""
    from . import forecast
    f = forecast.figures("remove", list(names), ["--clean-deps"], settings or {}, None, False)
    if not f or not f.get("ok") or "needed" not in f:
        return None
    gone = sorted({n for n, _v in f["removed"]} - set(names))
    sizes, auto, needed = f["sizes"], set(f["auto"]), set(f["needed"])
    need = [n for n in gone if n in needed]
    programs = _with_launcher(need)
    heads = tuple(f"{n}-" for n in names)

    def own(n):  # something of its own, which you may use
        if n.startswith(heads):
            return False  # kate-plugins, for kate
        return n in programs or n not in auto and not n.endswith("-lang")
    return dict(parts=[(n, sizes.get(n, 0)) for n in need if not own(n)],
                others=[(n, sizes.get(n, 0)) for n in need if own(n)],
                only=[(n, sizes.get(n, 0)) for n in gone if n not in needed])
