# SPDX-License-Identifier: GPL-3.0-or-later
"""The big notice at the end of a job: how an installation, an update or a removal went, in big, and what changed.

A job is everything that runs from the moment a change starts until the window is quiet again: one run of the queue,
or the routine with its steps, its parts, its problem window, the removal of what is no longer needed and the
programs from the web. The window notes each run in a Job; when nothing runs, no question is open and no page is
about to run something for a few seconds (quiet), the job ends, and the notice shows once if the job changed the
computer (packages, Flatpak apps, firmware): green when it went well, orange when you stopped it or when only a step
that is not the job itself failed (the removal of what is no longer needed, the extras of "Update everything"), red
when a step failed. A job of only simulations, refreshes or settings shows nothing, and neither does one that did not
start because the administrator password was not given.

What changed is what happened (the lists of installed packages before and after, operations.py), not what the
commands asked for: an install of a package that was installed already is an update.
"""

import configparser
import os
import re
import time

from PySide6.QtCore import QLocale, Qt, QTimer
from PySide6.QtGui import QColor, QGuiApplication
from PySide6.QtWidgets import QDialog, QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea, QVBoxLayout, QWidget

from . import host, operations, unanswered
from .i18n import _, ngettext
from .runner import STOPPED_CODES
from .style import GREEN, ORANGE, RED
from .ui import LinkButton, icon, stop_only_if_it_scrolls

QUIET_MS = 2500  # this long with nothing running nor about to run: the job has ended
REBOOT_EXIT = 102  # zypper: the computer must be restarted
PASSWORD_NOT_GIVEN = {126, 127}  # pkexec (and the runner, at a distance): the password was not given
FWUPD_NOTHING = 2  # fwupdmgr: there was nothing to update
_KERNEL = re.compile(r"^kernel-(default|longterm|rt|preempt|vanilla|kvmsmall|64kb|azure|zfcpdump)$")
_UPDATE = {"update", "up", "dist-upgrade", "dup", "patch"}
_INSTALL = {"install", "in", "install-new-recommends", "inr", "source-install", "si", "addlocale", "aloc"}
_REMOVE = {"remove", "rm", "purge-kernels", "removeptf", "rmptf", "removelocale", "rloc"}
# zypper subcommands that name no package you chose: what they work on is the whole system, old kernels,
# recommendations or languages (a language is not a program)
_NAMELESS = {"dist-upgrade", "dup", "patch", "purge-kernels", "install-new-recommends", "inr", "verify", "ve",
             "addlocale", "aloc", "removelocale", "rloc"}
# options of zypper's package subcommands that take a value: the value is never a package's name
_VALUE_OPTS = {"-t", "--type", "-r", "--repo", "--from", "--download", "--solver-focus", "-g", "--category", "-b",
               "--bugzilla", "--cve", "--date", "--severity", "--priority"}
_FLATPAK = {"update": "update", "install": "install", "uninstall": "remove", "remove": "remove"}
_FLATPAK_PROGRAMS = ("flatpak", "flatpak-system")
# what a non-interactive flatpak says for each change ("Installing app/org.example.App/x86_64/stable"); the words
# are translated, the ref is not
_FLATPAK_REF = re.compile(r"(?<![\w/.-])(app|runtime)/([A-Za-z_][\w.-]*)/([\w]+)/([\w.-]+)")


def _is_file(target):
    """A downloaded or opened .rpm file (a path or an address), not a package's name."""
    return target.startswith("/") or target.endswith(".rpm") or "://" in target


def step_kind(st):
    """'update', 'install' or 'remove' for a step that changes the computer for real; None for anything else
    (a simulation, a download only, a refresh, a repository, a lock, a setting)."""
    args = list(getattr(st, "args", []) or [])
    if getattr(st, "capture", False):
        return None
    prog = getattr(st, "program", "")
    if prog == "zypper":
        if not operations.changes_packages([st]):  # also: a dry run, a download only
            return None
        sub, _rest = operations.after_subcommand(args)
        return "update" if sub in _UPDATE else "install" if sub in _INSTALL else "remove" if sub in _REMOVE \
            else "update"  # verify and the like: they install what is missing
    if prog in _FLATPAK_PROGRAMS:
        if "--no-deploy" in args or "--appstream" in args:
            return None
        verb = next((a for a in args if not a.startswith("-")), "")
        return _FLATPAK.get(verb)
    if prog == "fwupdmgr" and args[:1] in (["update"], ["install"]):
        return "update"
    return None


def optional(st):
    """A step that is not the job itself: the removal of what is no longer needed after the routine, the extras of
    "Update everything" (pages/updates.py marks them, or the queue's changes they carry). Only it failing makes the
    notice orange, not red."""
    if getattr(st, "optional", False):
        return True
    acts = getattr(st, "actions", None) or []
    return bool(acts) and all(getattr(a, "optional", False) for a in acts)


def _at_the_end(st):
    """The step is only the removal, at the end, of what is no longer needed (it has a name for this notice): the update
    itself went well."""
    return getattr(st, "notice_name", None) is not None


def _asked(st):
    """[(name, removed)]: what a change step asks for by name (zypper install X, remove Y, install -- X !Y, flatpak
    install ID; removed: True for Y). The step's own list (st.names) when it has one. Never a subcommand, an option's
    value, a language or an address: a downloaded .rpm counts by the name of its package (the queue's change)."""
    names = getattr(st, "names", None)
    flat = st.program in _FLATPAK_PROGRAMS
    if names is not None:
        verb = next((a for a in st.args if not a.startswith("-")), "") if flat else ""
        out = (_FLATPAK.get(verb) == "remove") if flat else operations.after_subcommand(st.args)[0] in _REMOVE
        return [(n, out) for n in names if isinstance(n, str) and n and "://" not in n]
    args = list(st.args)
    if flat:
        verb = next((a for a in args if not a.startswith("-")), "")
        tail = args[args.index(verb) + 1:] if verb else []
        out = _FLATPAK.get(verb) == "remove"
        # app IDs or refs; not a remote's name, an address (--from), nor a file
        return [(a, out) for a in tail if not a.startswith(("-", "/")) and "://" not in a
                and a.split("//", 1)[0].count(".") >= 2]
    if st.program != "zypper":
        return []
    sub, rest = operations.after_subcommand(args)
    if sub in _NAMELESS:
        return []
    if "--" in rest:
        tail = rest[rest.index("--") + 1:]
    else:
        tail, skip = [], False
        for a in rest:
            if skip:
                skip = False
            elif a in _VALUE_OPTS:
                skip = True
            elif not a.startswith("-"):
                tail.append(a)
    files = {a.target: a.opts.get("package") for a in getattr(st, "actions", None) or []
             if getattr(a, "target", None) and isinstance(getattr(a, "opts", None), dict)}
    out = []
    for a in tail:
        bang = a.startswith("!")
        a = a[1:] if bang else a
        if not a or a.startswith("-"):
            continue
        if _is_file(a):
            name = files.get(a) or files.get("!" + a)
            if name:
                out.append((name, bang or sub in _REMOVE))
            continue
        a = re.split(r"[<>=]", a, maxsplit=1)[0]
        out.append((a.split(":", 1)[-1], bang or sub in _REMOVE))  # "repo:name" → name
    return out


def _requested(st):
    """The names a change step asks for by name (zypper install X, flatpak install ID): the program the user
    chose, not what came with it. Not the ones an install takes away ('!Y')."""
    bang_free = []
    if st.program == "zypper" and getattr(st, "names", None) is None:
        sub = operations.after_subcommand(st.args)[0]
        for n, out in _asked(st):
            if not out or sub in _REMOVE:
                bang_free.append(n)
        return bang_free
    return [n for n, _out in _asked(st)]


def _flatpak_id(name):
    """'org.example.App' for 'org.example.App', 'org.example.App//beta' or 'app/org.example.App/x86_64/stable'."""
    if name.startswith(("app/", "runtime/")):
        parts = name.split("/")
        return parts[1] if len(parts) > 1 else name
    return name.split("//", 1)[0]


def _flatpak_changed(st):
    """What a Flatpak step that ended well changed, from what flatpak said ("Updating runtime/org…/x86_64/24.08"):
    app IDs, and runtimes with their branch. None when it said nothing of the kind (then: what it asked for)."""
    found = []
    for m in _FLATPAK_REF.finditer(getattr(st, "output", "") or ""):
        kind, ident, _arch, branch = m.groups()
        found.append(ident if kind == "app" else f"{ident}//{branch}")
    return list(dict.fromkeys(found)) or None


def _flatpak_label(ident):
    """What the notice calls a Flatpak app or runtime: the name of an app's menu entry ("Audacity") when it is
    installed on this computer, else its ID (and a runtime always: 'org.kde.Platform//6.11')."""
    if "//" in ident or host.is_remote():
        return ident
    from .txqueue import Action, flatpak_app_name
    for inst in ("user", "system"):
        name = flatpak_app_name(Action("flatpak-install", ident, installation=inst))
        if name:
            return name
    return ident


def _uname_form(evr):
    """A kernel package's edition as the running kernel says it: '0:7.3.7-1.2' → '7.3.7-1' (uname -r without the
    flavor drops the last number of the release)."""
    v = evr.split(":", 1)[-1]
    ver, _sep, rel = v.partition("-")
    if "." in rel:
        rel = rel.rsplit(".", 1)[0]
    return f"{ver}-{rel}" if rel else ver


def is_running_kernel(name, evr):
    """This package at this edition is the kernel this computer runs now."""
    running = _running_kernel()
    return running is not None and name.startswith("kernel-") and name[7:].split("-")[0] == running[1] and \
        _uname_form(evr) == running[0]


def _running_kernel():
    """(edition, flavor) of the kernel this computer runs now ('7.3.7-1', 'default'), or None (another computer
    looked after through ssh: it would be this one's)."""
    if host.is_remote():
        return None
    try:
        rel = os.uname().release
    except (AttributeError, OSError):
        return None
    m = re.match(r"^(\d[^-]*-[^-]+)-([A-Za-z0-9_]+)$", rel)
    return (m.group(1), m.group(2)) if m else None


class Job:
    """What one job did: its runs (steps, title, how it ended) and the changes the window recorded (operations,
    with the lists of installed packages before its first change and after its last one)."""

    def __init__(self):
        self.start = time.time()
        self.end = None
        self.runs = []
        self.ops = []
        self.before = None  # the installed packages before the job's first change (operations.snapshot)
        self.after = None  # and after its last one
        # a run that may have changed packages could not be recorded (the list before or after it could not be
        # read): what changed is not known, so the notice never says that nothing changed
        self.unknown = False
        self.stopped_between = False  # "Stop now" between two of its runs (a download, the look at what is left over)
        self.missed = []  # what it was asked to update and never got to a step: (name, why, a window said it already)
        self.cleaned = False  # what nothing needed any more was looked at, and none of it stays (pages/updates.py)
        self.left_open = False  # you closed the window with the solutions of a problem: it is for later, it did not fail
        self.said = None  # what its window said would happen (promised()): {"new", "changed", "removed"} -> names
        self.unsure = False  # … but something it could not know came in between (the solution of a problem)
        self.loose = set()  # programs from the web in the job: they may bring packages nobody counted
        self.rest = 0  # the updates that wait in the list after updating only the ticked ones (pages/updates.py)
        self._read = {}  # what the outputs say (unanswered.py), read once: they may be long

    def add_run(self, steps, title):
        self.runs.append(dict(steps=list(steps), title=title, outcome=None, start=time.time()))

    def promised(self, facts, web=()):
        """What the window that asked said (forecast.figures(), or zypper's own simulation), to compare it at the end
        with what happened. web: the packages that come from the authors' web sites, which the figures do not count."""
        if not facts or not facts.get("ok") or facts.get("missing") or (self.said is None and self.ops):
            self.unsure = True
            return
        said = self.said = self.said or {"new": set(), "changed": set(), "removed": set(), "clean": set()}
        for k in said:
            said[k] |= {x[0] for x in facts.get(k) or [] if k != "changed" or x[1] != x[2]}  # (not the same again)
        self.loose |= set(web)

    def surprises(self):
        """What happened and the window had not said, and what it said and did not happen: {"removed", "added",
        "updated", "not"} -> names. None when it is not known."""
        if self.said is None or self.unsure or self.unknown:
            return None
        changed, installed, removed = ({x[0] for x in lst if x[0] != "gpg-pubkey"} for lst in self.packages())
        said = self.said
        gone = removed - installed - changed  # (an old version that the new one replaces is not a package less)
        come, new = said["new"] | said["changed"], installed | changed
        out = {"removed": gone - said["removed"] - said["clean"] - self.swept(), "added": installed - come - self.loose,
               "updated": changed - come - installed - self.loose,
               "not": (come - new) | (said["removed"] - removed - changed - installed)}
        if self.loose:  # what they need came with them
            out["added"] = out["updated"] = set()
        return {k: sorted(v) for k, v in out.items()}

    def run_ended(self, ok, stopped):
        self.end = time.time()
        if self.runs:
            self.runs[-1]["outcome"] = "done" if ok else ("stopped" if stopped else "failed")

    def add_op(self, op, before=None, after=None):
        self.ops.append(op)
        if before is not None and self.before is None:
            self.before = before
        if after is not None:
            self.after = after

    def change_runs(self):
        return [r for r in self.runs if any(step_kind(st) for st in r["steps"])]

    def changed(self):
        return bool(self.change_runs())

    def change_steps(self):
        return [st for r in self.change_runs() for st in r["steps"] if step_kind(st)]

    def main_steps(self):
        """The change steps that are the job itself (not optional()); all of them when every one is optional."""
        steps = self.change_steps()
        return [st for st in steps if not optional(st)] or steps

    def work_start(self):
        """When the first run that changes something started (the simulations and questions before it are not
        work)."""
        runs = self.change_runs()
        return runs[0].get("start", self.start) if runs else self.start

    # ------------------------------------------------ what its commands said (unanswered.py)
    def _said(self, key, fn, steps):
        steps = [st for st in steps if getattr(st, "code", None) is not None]
        key = (key, tuple((id(st), st.code) for st in steps))
        if key not in self._read:
            self._read[key] = fn(steps)
        return self._read[key]

    def unanswered(self):
        """The repositories that did not answer (also to the refresh of an update in parts, a run of its own)."""
        return self._said("silent", unanswered.in_steps,
                          [st for r in self.runs for st in r["steps"] if not getattr(st, "capture", False)])

    def scripts(self):
        """The packages whose install script failed: they are installed."""
        return self._said("scripts", unanswered.scripts_in, self.change_steps())

    def refused(self):
        """The repositories because of which the update of the whole computer did not run, or []."""
        out, st = self._outcome()
        return self._said("refused", lambda steps: unanswered.refused(steps[0]) if steps else [], [st]) \
            if out == "failed" and st is not None else []

    def left_behind(self):
        """The packages that were ticked to be updated and did not change, because a repository did not answer."""
        if self.unknown or not self.unanswered():
            return []
        asked = [n for st in self._done_steps(self.main_steps()) if st.program == "zypper"
                 and operations.after_subcommand(st.args)[0] in _UPDATE for n, out in _asked(st) if not out]
        if not asked:
            return []
        touched = {x[0] for lst in self.packages() for x in lst}
        return [n for n in dict.fromkeys(asked) if n not in touched]

    # ------------------------------------------------ how it ended
    def outcome(self):
        """'failed' when a change step of the job failed (or did not run because the step before it failed: the
        download of the routine), 'stopped' when you stopped it, or left it for later, 'partial' when only an optional()
        step failed, when something it was asked for never got to a step (missed), when a repository did not answer to
        an update, or the script of a package failed, else 'done'. A refresh that failed does not count on its own, nor a
        step that a later run of the same job did again and that went well then (the routine that goes on after
        its problem window)."""
        return self._outcome()[0]

    def failed_step(self):
        return self._outcome()[1]

    def _redone(self, st, k):
        """A later run of the job ran the same command again (the routine that goes on after its problem window):
        how that one went is what counts."""
        for r in self.change_runs()[k + 1:]:
            for x in r["steps"]:
                if x.program == st.program and list(x.args) == list(st.args) and \
                        getattr(x, "state", "") in ("done", "failed"):
                    return True
        return False

    def _outcome(self):
        stopped, partial = self.stopped_between, None
        some_main = any(not optional(st) for st in self.change_steps())
        for k, r in enumerate(self.change_runs()):
            steps = r["steps"]
            for i, st in enumerate(steps):
                if not step_kind(st):
                    continue
                state = getattr(st, "state", "")
                if state not in ("failed", "skipped") or self._redone(st, k):
                    continue
                culprit = st if state == "failed" else \
                    next((b for b in reversed(steps[:i]) if getattr(b, "state", "") == "failed"), None)
                if state == "skipped" and (culprit is None or r["outcome"] == "stopped"):
                    stopped = True
                    continue
                if r["outcome"] == "stopped" and getattr(culprit, "code", None) in (
                        STOPPED_CODES | ({1} if culprit.program in _FLATPAK_PROGRAMS else set())):
                    stopped = True  # "Stop now" while it worked: the command ended because you asked, it did not fail
                    continue
                if self.left_open and getattr(culprit, "code", None) == 4:
                    stopped = True
                    continue
                if some_main and optional(st):
                    partial = partial or culprit
                    continue
                return "failed", culprit
            if r["outcome"] == "stopped":
                stopped = True
        if stopped:
            return "stopped", None
        if partial is not None or self.missed or self.scripts() or self.unanswered() and "update" in self.kinds() \
                or self.undone():
            return "partial", partial
        return "done", None

    def undone(self):
        """The prepared changes that are not about packages (a lock, a key, the cache…) and were not made, because
        their step failed or never ran after another one failed: [(the change, its step)]. The packages changed all the
        same; these stay among the prepared changes."""
        out = []
        for r in self.runs:
            if r["outcome"] == "stopped":
                continue
            for i, st in enumerate(r["steps"]):
                acts = getattr(st, "actions", None) or []
                state = getattr(st, "state", "")
                if not acts or step_kind(st) or getattr(st, "capture", False) or state not in ("failed", "skipped"):
                    continue
                if state == "skipped" and not any(getattr(b, "state", "") == "failed" for b in r["steps"][:i]):
                    continue
                if state == "failed" and getattr(st, "code", None) in STOPPED_CODES:
                    continue
                out += [(a, st) for a in acts if not any(a is x for x, _st in out)]
        return out

    def cancelled(self):
        """It failed because the administrator password was not given, and nothing changed: there was no job."""
        out, st = self._outcome()
        return out == "failed" and getattr(st, "code", None) in PASSWORD_NOT_GIVEN and not self.changed_anything()

    # ------------------------------------------------ what changed
    def packages(self):
        """(changed, installed, removed), as operations.diff gives them: from the list before the job's first change
        to the one after its last (a package updated by one run and removed by the next is removed once)."""
        if self.before is not None and self.after is not None:
            d = operations.diff(self.before, self.after)
            return d["changed"], d["installed"], d["removed"]
        # only the recorded changes: the lists before and after are made again from them, in order
        first, now = {}, {}

        def there(key, evr):  # this version is installed right before this change
            if evr not in now.setdefault(key, set()):
                first.setdefault(key, set()).add(evr)
                now[key].add(evr)
            first.setdefault(key, set())

        for op in self.ops:
            for x in op.get("changed") or []:
                key = (x[0], x[-1])
                there(key, x[1])
                now[key].discard(x[1])
                now[key].add(x[2])
            for x in op.get("removed") or []:
                key = (x[0], x[-1])
                there(key, x[1])
                now[key].discard(x[1])
            for x in op.get("installed") or []:
                key = (x[0], x[-1])
                first.setdefault(key, set())
                now.setdefault(key, set()).add(x[1])
        # as operations.diff, version by version; but the other versions of a package (the kernels that stayed) are
        # not in the changes: one version that went and one that came are a change only if a change said so
        updated = {(x[0], x[-1]) for op in self.ops for x in op.get("changed") or []}
        changed, installed, removed = [], [], []
        for key in set(first) | set(now):
            was, is_ = first.get(key, set()), now.get(key, set())
            gone, came = was - is_, is_ - was
            if key in updated and len(gone) == 1 and len(came) == 1:
                changed.append([key[0], next(iter(gone)), next(iter(came)), key[1]])
                continue
            removed += [[key[0], evr, key[1]] for evr in gone]
            installed += [[key[0], evr, key[1]] for evr in came]
        for lst in (removed, installed, changed):
            lst.sort(key=lambda x: (x[0], x[-1], x[1:-1]))
        return changed, installed, removed

    def swept(self):
        """The names that went at the end because nothing needed them any more (Step.cleaning: pages/updates.py)."""
        from .unneeded import removed_by
        steps = [st for r in self.runs for st in r["steps"] if getattr(st, "cleaning", False)]
        return {n for st in self._done_steps(steps) for n in removed_by(st)}

    def _done_steps(self, steps):
        return [st for st in steps if getattr(st, "state", "") == "done"]

    def flatpak_names(self):
        """The Flatpak apps and runtimes the job changed: what flatpak said it changed, else what was asked."""
        out = []
        for st in self._done_steps(self.change_steps()):
            if st.program in _FLATPAK_PROGRAMS:
                out += _flatpak_changed(st) or _requested(st)
        return list(dict.fromkeys(out))

    def firmware(self):
        return [st for st in self._done_steps(self.change_steps())
                if st.program == "fwupdmgr" and getattr(st, "code", 0) != FWUPD_NOTHING]

    def changed_anything(self):
        changed, installed, removed = self.packages()
        return bool(self.unknown or changed or installed or removed or self.flatpak_names() or self.firmware())

    def kinds(self):
        """What the job did, from what happened: {'update', 'install', 'remove'}. A package asked for by name that
        was installed already and changed version is an update; what a command without names did (dup, old
        kernels, recommended packages) comes from the packages that changed."""
        steps = self.main_steps()
        steps = self._done_steps(steps) or steps
        changed, installed, removed = self.packages()
        cn, inn = {x[0] for x in changed}, {x[0] for x in installed}
        rn = {x[0] for x in removed} - inn
        out, by_totals = set(), False
        for st in steps:
            if st.program != "zypper":
                out.add(step_kind(st))
                continue
            sub = operations.after_subcommand(st.args)[0]
            found = set()
            for n, _gone in _asked(st):
                if n in cn:
                    found.add("update")
                elif n in rn:
                    found.add("remove")
                elif n in inn:
                    found.add("install")
            if found:
                out |= found
            elif sub in _UPDATE:
                out.add("update")
            elif changed or installed or removed:
                by_totals = True
            else:
                out.add(step_kind(st))
        if by_totals:
            out |= {"update"} if cn else ({"install", "remove"} if inn and rn else {"install"} if inn else
                                          {"remove"} if rn else set())
        out.discard(None)
        return out or {"update"}

    def what(self):
        kinds = self.kinds()
        return "update" if "update" in kinds else ("mixed" if {"install", "remove"} <= kinds else
                                                  next(iter(kinds), "update"))

    def requested(self, gone=False):
        """The names the job's own steps asked for: to install or update (gone=False), or to remove (gone=True; also
        the '!X' of the queue's "install -- A !X")."""
        return list(dict.fromkeys(n for st in self._done_steps(self.main_steps()) for n, out in _asked(st)
                                  if out == gone))

    def installed_requests(self):
        """(packages, Flatpak app IDs) installed by name in this job, that are installed now: the programs the
        notice may offer to open."""
        _changed, installed, _removed = self.packages()
        now = {x[0] for x in installed}
        pkgs, apps = [], []
        for st in self._done_steps(self.change_steps()):
            if step_kind(st) != "install":
                continue
            for n in _requested(st):
                if st.program in _FLATPAK_PROGRAMS:
                    ident = _flatpak_id(n)
                    if ident.count(".") >= 2:
                        apps.append(ident)
                elif n in now:
                    pkgs.append(n)
        return list(dict.fromkeys(pkgs)), list(dict.fromkeys(apps))

    def new_kernel(self):
        """The version of the kernel this job installed that the computer will start with next time and does not
        run yet ('7.3.7-1.2'), or "". Not a kernel put back that is older than another one installed (an "Undo"
        of the removal of old kernels), nor one of another flavor than the running one."""
        changed, installed, _removed = self.packages()
        now = operations.versions(self.after) if self.after is not None else {}
        running = _running_kernel()
        from .backend import vercmp
        best = ""
        for x in installed + changed:
            if not _KERNEL.match(x[0]):
                continue
            evr = x[-2]
            others = now.get((x[0], x[-1]), set()) | {y[-2] for y in installed + changed if y[0] == x[0]}
            if any(vercmp(o, evr) > 0 for o in others):
                continue  # not the newest of its name: the computer starts with the newer one
            if running is not None:
                if x[0] != "kernel-" + running[1] or vercmp(_uname_form(evr), running[0]) <= 0:
                    continue
            if not best or vercmp(evr, best) > 0:
                best = evr
        return best.split(":", 1)[-1]

    def reboot(self):
        """A restart is needed: zypper said so, or a new kernel was installed."""
        if any(getattr(st, "code", None) == REBOOT_EXIT for r in self.runs for st in r["steps"]):
            return True
        return bool(self.new_kernel())


# ------------------------------------------------------------------------ programs that can be opened at once

def _desktop_entry(path):
    cp = configparser.ConfigParser(interpolation=None, strict=False)
    cp.optionxform = str
    try:
        cp.read(path, encoding="utf-8")
    except (configparser.Error, OSError, UnicodeDecodeError):
        return None
    if not cp.has_section("Desktop Entry"):
        return None
    e = cp["Desktop Entry"]
    if e.get("Type", "Application") != "Application" or e.get("NoDisplay", "").lower() == "true" or \
            e.get("Hidden", "").lower() == "true" or e.get("Terminal", "").lower() == "true" or not e.get("Exec"):
        return None
    lang = QLocale().name()  # ca_ES
    name = e.get(f"Name[{lang}]") or e.get(f"Name[{lang.split('_')[0]}]") or e.get("Name") or ""
    return dict(name=name, exec=e.get("Exec", ""), icon=e.get("Icon", ""), desktop=path)


def openable(names, flatpaks=()):
    """The programs among these freshly installed packages (and Flatpak app IDs) that have an entry in the menu:
    [dict(name, icon, words)] (words: the command that opens it). Runs rpm: call it in a thread. Not for another
    computer (it would open there)."""
    from .webapps import _exec_words
    out = []
    if host.is_remote():
        return out
    import subprocess
    for n in list(names)[:6]:
        try:
            files = subprocess.run(["rpm", "-ql", "--", n], capture_output=True, text=True, errors="replace", timeout=20,
                                   env=dict(os.environ, LC_ALL="C")).stdout.split()
        except (OSError, subprocess.SubprocessError):
            continue
        for f in files:
            if f.startswith("/usr/share/applications/") and f.endswith(".desktop"):
                e = _desktop_entry(f)
                if e:
                    words = _exec_words(e["exec"])
                    if words:
                        out.append(dict(name=e["name"] or n, icon=e["icon"], words=words, package=n))
                    break
    for app in list(flatpaks)[:6]:
        if "/" in app or app.startswith("-") or ".." in app:
            continue  # an app ID only: it makes a path below
        for base in (os.path.expanduser("~/.local/share/flatpak"), "/var/lib/flatpak"):
            f = os.path.join(base, "exports", "share", "applications", app + ".desktop")
            if os.path.isfile(f):
                e = _desktop_entry(f)
                if e:
                    out.append(dict(name=e["name"] or app, icon=e["icon"] or app, words=["flatpak", "run", app],
                                    package=app))
                break
    return out


LOGOUT_PROMPT = ("org.kde.LogoutPrompt", "/LogoutPrompt", "org.kde.LogoutPrompt")


def reboot_prompt_available():
    """Plasma's own restart window (it asks again, with a count-down) can be opened; other desktops: no button."""
    if host.is_remote():
        return False
    try:
        from PySide6.QtDBus import QDBusConnection
        bus = QDBusConnection.sessionBus()
        if not bus.isConnected():
            return False
        names = bus.interface()
        # running, or started by D-Bus when it is called (Plasma 6: ksmserver-logout-greeter)
        return bool(names.isServiceRegistered(LOGOUT_PROMPT[0]).value()) or \
            LOGOUT_PROMPT[0] in (names.activatableServiceNames().value() or [])
    except Exception:  # no D-Bus at all
        return False


def reboot_prompt():
    """Open Plasma's restart window: it asks, with a count-down; nothing restarts from here."""
    from PySide6.QtDBus import QDBusConnection, QDBusMessage
    QDBusConnection.sessionBus().send(QDBusMessage.createMethodCall(*LOGOUT_PROMPT, "promptReboot"))


# ------------------------------------------------------------------------ the notice

def _n(x):
    return QLocale().toString(x)


def _names_line(names, limit=5):
    """The names in a sentence: all of them when they are few, else "Among them: …" with a few, the programs first
    (not libraries, translations nor development files)."""
    names = sorted(names)
    plain = [n for n in names if not re.match(r"^(lib|python3\d*-|perl-|ghc-|rubygem-|texlive-)", n)
             and not n.endswith(("-lang", "-devel", "-doc", "-debuginfo"))]
    pick = (plain or names)[:limit]
    if len(pick) == len(names):
        return ", ".join(pick) + "."
    return _("Among them: {names}.").format(names=", ".join(pick))


def _why(st):
    """Why a step failed, in a few words: the password, or zypper's exit code."""
    code = getattr(st, "code", None)
    if code in PASSWORD_NOT_GIVEN:
        from . import adminsession
        if adminsession.own_password():  # the same name the question gave it
            return _("Your password was not given.")
        return _("The administrator password was not given.")
    return _("Exit code {code}.").format(code=code) if code is not None else ""


def _explained(st):
    """The first explanation of what the step said (explain.py): [(kind, text, title)] boxes. Reads the whole
    output: call it in a thread."""
    from .explain import SERIOUS, UNKNOWN, WARN, explain
    expl = [e for e in explain(getattr(st, "output", "") or "") if e["severity"] in (SERIOUS, WARN, UNKNOWN)]
    boxes = []
    if expl and expl[0]["severity"] == UNKNOWN:
        # Zypp Desk does not know what it means: zypper's own words, never "it is not necessarily bad" about a failure
        said = [e["example"] for e in expl][-3:]
        return [("info", "\n".join(said), _("What zypper said")),
                ("info", _("“Show the terminal” has everything that was said while it ran."), _("What you can do"))]
    if expl and expl[0].get("what"):
        boxes.append(("info", expl[0]["what"], _("What it means")))
    if expl and expl[0].get("todo"):
        boxes.append(("info", expl[0]["todo"], _("What you can do")))
    return boxes


def summary(job, finished_at=None, computer=None, explain=True):
    """What the notice says: dict(kind 'ok'|'partial'|'stopped'|'error', title, when, items [(icon, title, detail,
    more)], boxes [(kind, text, title)], reboot, failed (the step), single, what). computer: the name of the
    computer the window looks after when it is another one. explain: read what the failed step said (explain.py;
    slow with a long output: summary() then belongs in a thread)."""
    from .pages.workstrip import duration
    outcome, failed = job._outcome()
    kind = job.what()
    changed, installed, removed = job.packages()
    req = job.requested(gone=(kind == "remove"))
    fp = job.flatpak_names()
    fp_ids = {_flatpak_id(x) for x in fp}
    fp = list(dict.fromkeys(_flatpak_label(x) for x in fp))
    fw = job.firmware()
    anything = bool(changed or installed or removed or fp or fw or job.unknown)
    silent, behind, scripts, refused = job.unanswered(), job.left_behind(), job.scripts(), job.refused()
    missed = list(job.missed) + [(n, unanswered.no_answer(silent), False) for n in behind]
    undone = job.undone()
    from .backend import vercmp
    back = [x for x in changed if vercmp(x[2], x[1]) < 0]  # taken back to an older version: not "updated"
    changed = [x for x in changed if x not in back]
    # Flatpak › "Remove unused runtimes" only: nobody chose these runtimes by name
    mains = job.main_steps()
    unused_only = bool(mains) and all(st.program in _FLATPAK_PROGRAMS and "--unused" in st.args for st in mains)
    end = finished_at or job.end or time.time()
    at = time.strftime("%H:%M", time.localtime(end))
    took = duration(max(1, int(end - job.work_start())))
    single = None
    if outcome in ("done", "partial") and kind in ("install", "remove", "update") and len(req) == 1 and not behind:
        single = req[0]
        if kind == "update" and (fw or len(changed) + len(back) + len(fp) + len(job.missed) != 1):
            single = None  # it was not the only thing: the title does not say so
        elif _flatpak_id(single) in fp_ids:
            single = _flatpak_label(_flatpak_id(single))
    if outcome in ("done", "partial"):
        if not anything and missed:
            title = _("{names} could not be updated").format(names=unanswered.names_text([m[0] for m in missed]))
            single = None
        elif not anything:
            title = _("Everything was already up to date") if kind == "update" else _("Nothing needed changing")
            single = None
        elif unused_only:
            title = _("The Flatpak runtimes that were not used have been removed")
        elif outcome == "partial" and kind == "update" and not back and (missed or undone or silent == [""] or (
                failed is not None and not _at_the_end(failed))):
            title = _("Updated, but not everything")  # (as the page says)
        elif outcome == "partial" and undone:
            title = _("Done, but not everything")
        elif outcome == "partial" and kind == "update" and silent:
            title = (_("Updated, but zypper does not trust the signing key of {names}")
                     if unanswered.key_refused(silent) == [n for n in silent if n] else
                     _("Updated, but {names} did not answer")).format(names=unanswered.names_text(silent))
        elif outcome == "partial" and kind == "update" and scripts and failed is None:
            title = _("Updated, but the script of a package failed")
        else:
            title = {"update": _("{name} has gone back to an older version").format(name=single)
                     if single and any(x[0] == single for x in back) else
                     _("{name} has been updated").format(name=single) if single else
                     _("The changes have been made") if back and not changed else
                     _("Updated and clean") if job.cleaned and outcome == "done" and not job.rest else
                     _("The update went well"),
                     "install": (_("{name} has been installed").format(name=single) if single else
                                 _("The installation went well")),
                     "remove": (_("{name} has been removed").format(name=single) if single else
                                _("What you chose has been removed")),
                     "mixed": _("The changes have been made")}[kind]
        when = _("Finished at {time} · it took {duration}").format(time=at, duration=took)
        if job.rest and kind == "update" and anything:
            when += " · " + ngettext("{n} update is still waiting", "{n} updates are still waiting", job.rest).format(
                n=_n(job.rest))
        state = "ok" if outcome == "done" else "partial"
    elif outcome == "stopped":
        title = _("Stopped as you asked")
        when = _("Stopped at {time} · it had been working for {duration}").format(time=at, duration=took)
        state = "stopped"
    elif refused:  # nothing went wrong here, and there is nothing to report: a server did not answer
        title = _("Not updated: there is no Internet connection") if unanswered.offline_in([failed]) else \
            (_("Not updated: zypper does not trust the signing key of {names}")
             if unanswered.key_refused(refused) == [n for n in refused if n] else
             _("Not updated: {names} did not answer")).format(names=unanswered.names_text(refused))
        when = _("Stopped at {time} · it had been working for {duration}").format(time=at, duration=took)
        state = "partial"
    else:
        title = {"update": _("The update did not finish"), "install": _("The installation did not finish"),
                 "remove": _("Not everything you chose could be removed"),
                 "mixed": _("Not all the changes could be made")}[kind]
        when = _("Failed at {time} · after {duration}").format(time=at, duration=took)
        state = "error"
    items, boxes = [], []
    names = lambda lst: [x[0] for x in lst]  # noqa: E731
    if changed:
        items.append(("system-software-update",
                      ngettext("{n} package updated", "{n} packages updated", len(changed)).format(n=_n(len(changed))),
                      _names_line(names(changed)), sorted(names(changed))))
    if back:
        items.append(("edit-undo|system-software-update",
                      ngettext("{n} package taken back to an older version", "{n} packages taken back to an older version",
                               len(back)).format(n=_n(len(back))),
                      _names_line(names(back)), sorted(f"{x[0]} {x[2].split(':', 1)[-1]}" for x in back)))
    if installed:
        kern = job.new_kernel()
        alone = bool(single) and kind == "install" and single in names(installed) and not undone
        others = [x for x in installed if x[0] != single] if alone else installed
        more = sorted(f"{x[0]} {x[1].split(':', 1)[-1]}" for x in others)
        if alone:
            # one program installed: its name is the title; these are what it needed (as the approved mockup)
            if others:
                items.append(("package-new|list-add",
                              ngettext("Also {n} package that it needed", "Also {n} packages that it needed",
                                       len(others)).format(n=_n(len(others))),
                              ngettext("zypper added it.", "zypper added them.", len(others)), more))
        else:
            detail = (_("The new kernel ({version}) and what the other packages need.").format(version=kern)
                      if kern and kind == "update" else _names_line(names(installed)))
            items.append(("package-new|list-add",
                          ngettext("{n} new package", "{n} new packages", len(installed)).format(n=_n(len(installed))),
                          detail, more))
    swept = [x for x in removed if x[0] in job.swept()]
    removed = [x for x in removed if x not in swept]
    if swept:
        items.append(("edit-clear-all|edit-clear",
                      ngettext("{n} package that was no longer needed, removed",
                               "{n} packages that were no longer needed, removed", len(swept)).format(n=_n(len(swept))),
                      ngettext("{names}: no program needed it.", "{names}: no program needed them.", len(swept)).format(
                          names=_names_line(names(swept)).rstrip(".")),
                      sorted(f"{x[0]} {x[1].split(':', 1)[-1]}" for x in swept) if len(swept) > 5 else None))
    if removed:
        old = [x for x in removed if any(i[0] == x[0] for i in installed)]
        detail = (_("Old versions that the new ones replace.") if old and len(old) == len(removed) else
                  _names_line(names(removed)))
        items.append(("package-remove|list-remove",
                      ngettext("{n} package removed", "{n} packages removed", len(removed)).format(n=_n(len(removed))),
                      detail, sorted(f"{x[0]} {x[1].split(':', 1)[-1]}" for x in removed)))
    if fp:
        items.append(("flatpak-discover|package-x-generic",
                      ngettext("{n} Flatpak app or runtime changed", "{n} Flatpak apps or runtimes changed",
                               len(fp)).format(n=_n(len(fp))), _names_line(fp), fp))
    if fw:
        items.append(("cpu|preferences-system", _("Firmware updated"),
                      _("The new firmware is used when the computer or the device restarts."), None))
    if state == "partial":
        items += [("dialog-warning", _("{name} has not been updated").format(name=name),
                   why or _("The terminal says why."), None) for name, why, _said in missed]
        items += [("dialog-warning", _("Not done: {change}").format(change=a.describe()),
                   " ".join(x for x in (_why(st), _("It stays among the prepared changes.")) if x), None)
                  for a, st in undone]
        if silent and not behind and not refused:
            items.append(("dialog-warning", unanswered.no_answer(silent),
                          _("What is new there will come with another update."), None))
        if scripts:
            items.append(("dialog-warning", _("The script of a package failed"), unanswered.scripts_text(scripts), None))
    elif state == "ok" and silent:  # installing or removing: it was done without it
        items.append(("dialog-information", unanswered.no_answer(silent), _("It was done without it."), None))
    if refused:
        boxes.append(("warn", unanswered.waits(refused, unanswered.offline_in([failed])), _("What you can do")))
    elif state in ("error", "partial") and failed is not None:
        what = [n for n, _gone in _asked(failed)][:5]
        detail = " · ".join(x for x in (", ".join(what), _why(failed)) if x)
        if state == "error":
            items.append(("dialog-error", _("It failed at the step “{step}”").format(step=_step_words(failed)),
                          detail, None))
        else:
            items.append(("dialog-warning", _("The step “{step}” could not be done").format(step=_step_words(failed)),
                          detail, None))
        if explain and getattr(failed, "code", None) not in PASSWORD_NOT_GIVEN:
            boxes += _explained(failed)
    if state in ("error", "stopped") or refused:
        if not anything:
            text = _("Nothing was changed on the computer.")
        elif job.ops:
            text = _("The changes made before it stopped are kept: “Show what it did” lists them, and you can undo "
                     "them there.")
        else:  # Flatpak apps or firmware: "Undo" only puts back packages
            text = _("The changes made before it stopped are kept.")
        boxes.append(("info", text, _("The computer {computer}").format(computer=computer) if computer else
                      _("Your computer")))
    if state in ("ok", "partial") and anything and not refused:
        said = as_said(job)
        # (when something could not be done, the notice says already what: only what went away is news)
        if said and (state == "ok" or said[0] == "warn"):
            boxes.insert(0, said)
    reboot = job.reboot()
    if reboot:
        kern = job.new_kernel()
        boxes.insert(0, ("warn", (_("There is a new kernel ({version}). Until you restart, the computer goes on with "
                                    "the old one. You can keep working and restart when it suits you.").format(
            version=kern) if kern else _("zypper says that the computer must be restarted for the changes to take "
                                         "effect. You can keep working and restart when it suits you.")),
                         _("{computer} needs a restart").format(computer=computer) if computer else
                         _("The computer needs a restart")))
    # the repositories whose signing key zypper refused: the notice offers to look at the key of the first
    return dict(kind=state, title=title, when=when, items=items, boxes=boxes, reboot=reboot, failed=failed,
                single=single, what=kind, key_refused=list(unanswered.key_refused(list(refused or silent or []))))


def _some(names, limit=8):
    return ", ".join(names[:limit]) + (" " + _("and {n} more").format(n=_n(len(names) - limit)) if len(names) > limit else "")


def as_said(job):
    """The note that compares what happened with what the window said before it began: (kind, text, title), or None when
    that is not known. What went away without being announced is the one that counts: it is orange."""
    odd = job.surprises()
    if odd is None:
        return None
    if not any(odd.values()):
        return "ok", _("Not one package more, not one less."), _("It did what it said")
    said = []
    if odd["removed"]:
        said.append(_("It also removed: {names}.").format(names=_some(odd["removed"])))
    if odd["added"]:
        said.append(_("It also added: {names}.").format(names=_some(odd["added"])))
    if odd["updated"]:
        said.append(_("It also updated: {names}.").format(names=_some(odd["updated"])))
    if odd["not"]:
        said.append(_("It said it would change, and did not: {names}.").format(
            names=_some(odd["not"])))
    if odd["removed"]:
        said.append(_("If you miss it, “Show what it did” has “Undo…”."))
        return "warn", " ".join(said), _("It removed something it had not said")
    said.append(_("The repositories may have changed since the window worked it out."))
    return "info", " ".join(said), _("Almost what it said")


def notice_facts(job, computer=None):
    """summary() and the programs that can be opened from the notice (openable): both may take a while (a long
    output to explain, rpm), so the window calls this in a thread. (info, apps)."""
    info = summary(job, computer=computer)
    pkgs, apps = job.installed_requests() if info["kind"] in ("ok", "partial") else ([], [])
    found = openable(pkgs, apps) if pkgs or apps else []
    return info, list(found or [])


def _step_words(st):
    given = getattr(st, "notice_name", None)
    if given:
        return given
    from .pages.workstrip import phase_name
    try:
        name = phase_name(st)
    except Exception:
        name = ""
    return name or st.display()


def _item(ic, title, detail="", more=None, right=None):
    from . import question as Q
    return Q.item(ic, title, detail, more, right)


class FinishedDialog(QDialog):
    """The notice: a coloured head with a big icon, the title and when it ended; the changes in words (as in the
    questions); notes; the buttons (each with its tooltip). Not modal: the window can be used with it open."""

    def __init__(self, parent, info, buttons, apps=(), report=None):
        """report: opens the window that tells the authors of Zypp Desk about a problem (only when it failed)."""
        super().__init__(parent)
        from . import question as Q
        from . import APP_NAME
        color = {"ok": GREEN, "partial": ORANGE, "stopped": ORANGE, "error": RED}[info["kind"]]
        self.setWindowTitle(APP_NAME)
        self.setAccessibleName(info["title"])  # (a screen reader says how it ended when it opens)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 14)
        outer.setSpacing(12)
        head = QFrame()
        head.setObjectName("finhead")
        c = QColor(color)
        head.setStyleSheet(f"QFrame#finhead {{ background: rgba({c.red()},{c.green()},{c.blue()},0.13);"
                           f" border-bottom: 2px solid {color}; }}")
        hh = QHBoxLayout(head)
        hh.setContentsMargins(26, 20, 26, 20)
        hh.setSpacing(20)
        pic = QLabel()
        pic.setPixmap(icon({"ok": "emblem-success", "partial": "emblem-warning", "stopped": "emblem-warning",
                            "error": "emblem-error"}[info["kind"]], "dialog-ok-apply").pixmap(80, 80))
        hh.addWidget(pic, 0, Qt.AlignmentFlag.AlignVCenter)
        tv = QVBoxLayout()
        tv.setSpacing(4)
        self.title_lbl = Q.label(info["title"], bold=True)
        f = self.title_lbl.font()
        f.setPointSizeF(f.pointSizeF() * 1.75)
        self.title_lbl.setFont(f)
        tv.addWidget(self.title_lbl)
        tv.addWidget(Q.label(info["when"], muted=True))
        hh.addLayout(tv, 1)
        outer.addWidget(head)

        body = QWidget()
        bv = QVBoxLayout(body)
        bv.setContentsMargins(24, 2, 24, 2)
        bv.setSpacing(10)
        self.open_buttons = []
        for a in apps:
            b = QPushButton(icon(a["icon"], "system-run"), _("Open {name}").format(name=a["name"]))
            b.setToolTip(_("Opens the program you have just installed ({command}).").format(
                command=" ".join(a["words"])))
            b.clicked.connect(lambda _c=False, words=a["words"]: self._open(words))
            self.open_buttons.append(b)
            bv.addWidget(_item(a["icon"] or "system-run", a["name"], _("Just installed: {package}").format(
                package=a["package"]), None, b))
        for it in info["items"]:
            bv.addWidget(_item(*it))
        for kind, text, title in info["boxes"]:
            bv.addWidget(Q.box(kind, text, title))
        self.report_link = None
        if report is not None and info["kind"] == "error":
            self.report_link = LinkButton(_("Is it Zypp Desk's fault? Report the problem…"), report,
                                          _("Opens a window with the report already started. Nothing is sent."))
            Q.enter_presses(self.report_link)
            bv.addWidget(self.report_link, 0, Qt.AlignmentFlag.AlignLeft)
        bv.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(body)
        self._scroll, self._body = scroll, body
        stop_only_if_it_scrolls(scroll)
        outer.addWidget(scroll, 1)

        line = QFrame()
        line.setFrameShape(QFrame.Shape.HLine)
        line.setFrameShadow(QFrame.Shadow.Sunken)
        lw = QHBoxLayout()
        lw.setContentsMargins(20, 0, 20, 0)
        lw.addWidget(line)
        outer.addLayout(lw)
        bh = QHBoxLayout()
        bh.setContentsMargins(20, 0, 20, 0)
        bh.addStretch(1)
        self.buttons = {}
        for key, text, tip, fn in buttons:
            b = QPushButton(text)
            b.setToolTip(tip)
            if key == "ok":
                b.setDefault(True)
                bf = b.font()
                bf.setBold(True)
                b.setFont(bf)
                b.setMinimumWidth(130)
            else:
                b.setAutoDefault(False)
                # (Plasma's restart window restarts by itself after a while)
                (Q.enter_never if key == "reboot" else Q.enter_presses)(b)
            if key == "copy":  # the notice stays: the button says that it is done
                b.clicked.connect(lambda _c=False, b_=b, f_=fn: f_(b_))
            else:
                b.clicked.connect(lambda _c=False, f_=fn: self._press(f_))
            bh.addWidget(b)
            self.buttons[key] = b
        outer.addLayout(bh)
        self._fitted = False

    def _press(self, fn):
        self.close()
        if fn is not None:
            fn()

    def _open(self, words):
        from PySide6.QtCore import QProcess
        QProcess.startDetached(words[0], words[1:])
        self.close()

    def showEvent(self, ev):
        super().showEvent(ev)
        if not self._fitted:
            self._fitted = True
            if "ok" in self.buttons:
                self.buttons["ok"].setFocus(Qt.FocusReason.OtherFocusReason)
            QTimer.singleShot(0, self, self._fit)
            QTimer.singleShot(40, self, self._fit)

    def _fit(self):
        scr = (self.screen() or QGuiApplication.primaryScreen()).availableGeometry()
        width = min(720, scr.width() - 40)
        self.resize(width, self.height())
        lay = self._body.layout()
        inner = self._scroll.width() - self._scroll.verticalScrollBar().sizeHint().width()
        need = lay.totalHeightForWidth(inner) if lay.hasHeightForWidth() else lay.totalSizeHint().height()
        rest = self.height() - self._scroll.height()
        want = min(need + 4, max(160, int(scr.height() * 0.85) - rest))
        self._scroll.setMinimumHeight(want)
        self.resize(width, rest + want)
