# SPDX-License-Identifier: GPL-3.0-or-later
"""The big notice at the end of a job: how an installation, an update or a removal went, in big, and what changed.

A job is everything that runs from the moment a change starts until the window is quiet again: one run of the queue,
or the routine with its steps, its parts, its problem window, the removal of what is no longer needed and the
programs from the web. The window notes each run in a Job; when nothing runs, no question is open and no page is
about to run something for a few seconds (quiet), the job ends, and the notice shows once if the job changed the
computer (packages, Flatpak apps, firmware): green when it went well, orange when you stopped it, red when a step
failed. A job of only simulations, refreshes or settings shows nothing.
"""

import configparser
import os
import re
import time

from PySide6.QtCore import QLocale, Qt, QTimer
from PySide6.QtGui import QColor, QGuiApplication
from PySide6.QtWidgets import QDialog, QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea, QVBoxLayout, QWidget

from . import host, operations
from .i18n import _, ngettext, pgettext
from .runner import zypper_subcommand
from .style import GREEN, ORANGE, RED
from .ui import icon

QUIET_MS = 2500  # this long with nothing running nor about to run: the job has ended
REBOOT_EXIT = 102  # zypper: the computer must be restarted
_KERNEL = re.compile(r"^kernel-(default|longterm|rt|preempt|vanilla|kvmsmall|64kb|azure|zfcpdump)$")
_UPDATE = {"update", "up", "dist-upgrade", "dup", "patch"}
_INSTALL = {"install", "in", "install-new-recommends", "inr", "source-install", "si", "addlocale", "aloc"}
_REMOVE = {"remove", "rm", "purge-kernels", "removeptf", "rmptf", "removelocale", "rloc"}
_FLATPAK = {"update": "update", "install": "install", "uninstall": "remove", "remove": "remove"}


def step_kind(st):
    """'update', 'install' or 'remove' for a step that changes the computer for real; None for anything else
    (a simulation, a download only, a refresh, a repository, a lock, a setting)."""
    args = list(getattr(st, "args", []) or [])
    if getattr(st, "capture", False):
        return None
    prog = getattr(st, "program", "")
    if prog == "zypper":
        if not operations.changes_packages([st]) or "--download-only" in args or "-d" in args[1:]:
            return None
        sub = zypper_subcommand(args)
        return "update" if sub in _UPDATE else "install" if sub in _INSTALL else "remove" if sub in _REMOVE \
            else "update"  # verify and the like: they install what is missing
    if prog in ("flatpak", "flatpak-system"):
        if "--no-deploy" in args or "--appstream" in args:
            return None
        verb = next((a for a in args if not a.startswith("-")), "")
        return _FLATPAK.get(verb)
    if prog == "fwupdmgr" and args[:1] in (["update"], ["install"]):
        return "update"
    return None


def _requested(st):
    """The names a change step asks for by name (zypper install X, flatpak install ID): the program the user
    chose, not what came with it."""
    args = list(st.args)
    if st.program in ("flatpak", "flatpak-system"):
        tail = [a for a in args[1:] if not a.startswith("-")]
        return [a for a in tail if a.count(".") >= 2]  # app IDs, not a remote's name
    if st.program != "zypper":
        return []
    tail = args[args.index("--") + 1:] if "--" in args else [a for a in args[1:] if not a.startswith("-")]
    out = []
    for a in tail:
        if a.startswith(("!", "-", "/")) or a.endswith(".rpm"):
            continue
        a = re.split(r"[<>=]", a, 1)[0]
        out.append(a.split(":", 1)[-1])  # "repo:name" → name
    return out


class Job:
    """What one job did: its runs (steps, title, how it ended) and the changes the window recorded (operations)."""

    def __init__(self):
        self.start = time.time()
        self.end = None
        self.runs = []
        self.ops = []

    def add_run(self, steps, title):
        self.runs.append(dict(steps=list(steps), title=title, outcome=None))

    def run_ended(self, ok, stopped):
        self.end = time.time()
        if self.runs:
            self.runs[-1]["outcome"] = "done" if ok else ("stopped" if stopped else "failed")

    def add_op(self, op):
        self.ops.append(op)

    def change_runs(self):
        return [r for r in self.runs if any(step_kind(st) for st in r["steps"])]

    def changed(self):
        return bool(self.change_runs())

    def change_steps(self):
        return [st for r in self.change_runs() for st in r["steps"] if step_kind(st)]

    def kinds(self):
        return {step_kind(st) for st in self.change_steps() if getattr(st, "state", "") == "done"} or \
            {step_kind(st) for st in self.change_steps()}

    def outcome(self):
        """'failed' when a change step failed (or did not run because the step before it failed: the download of
        the routine), 'stopped' when you stopped it, else 'done'. A refresh that failed without stopping anything
        (one repository down) does not count."""
        return self._outcome()[0]

    def failed_step(self):
        return self._outcome()[1]

    def _outcome(self):
        stopped = False
        for r in self.change_runs():
            steps = r["steps"]
            for i, st in enumerate(steps):
                if not step_kind(st):
                    continue
                state = getattr(st, "state", "")
                if state == "failed":
                    return "failed", st
                if state == "skipped":
                    before = next((b for b in reversed(steps[:i]) if getattr(b, "state", "") == "failed"), None)
                    if before is not None and r["outcome"] != "stopped":
                        return "failed", before
                    stopped = True
            if r["outcome"] == "stopped":
                stopped = True
        return ("stopped" if stopped else "done"), None

    def packages(self):
        """(changed, installed, removed): the packages of all the job's changes, as operations.diff gives them."""
        changed, installed, removed = {}, {}, {}
        for op in self.ops:
            for x in op.get("changed") or []:
                changed[(x[0], x[-1])] = x
            for x in op.get("installed") or []:
                installed[(x[0], x[1], x[-1])] = x
            for x in op.get("removed") or []:
                removed[(x[0], x[1], x[-1])] = x
        return list(changed.values()), list(installed.values()), list(removed.values())

    def flatpak_names(self):
        return list(dict.fromkeys(n for st in self.change_steps() if st.program in ("flatpak", "flatpak-system")
                                  and getattr(st, "state", "") == "done" for n in _requested(st)))

    def firmware(self):
        return [st for st in self.change_steps() if st.program == "fwupdmgr" and getattr(st, "state", "") == "done"]

    def requested(self):
        return list(dict.fromkeys(n for st in self.change_steps() if getattr(st, "state", "") == "done"
                                  for n in _requested(st)))

    def installed_requests(self):
        """(packages, Flatpak app IDs) installed by name in this job, that are installed now: the programs the
        notice may offer to open."""
        _changed, installed, _removed = self.packages()
        now = {x[0] for x in installed}
        pkgs, apps = [], []
        for st in self.change_steps():
            if getattr(st, "state", "") != "done" or step_kind(st) != "install":
                continue
            for n in _requested(st):
                if st.program in ("flatpak", "flatpak-system"):
                    apps.append(n)
                elif n in now:
                    pkgs.append(n)
        return list(dict.fromkeys(pkgs)), list(dict.fromkeys(apps))

    def reboot(self):
        """A restart is needed: zypper said so, or a new kernel was installed."""
        if any(getattr(st, "code", None) == REBOOT_EXIT for r in self.runs for st in r["steps"]):
            return True
        changed, installed, _removed = self.packages()
        return any(_KERNEL.match(x[0]) for x in installed + changed)

    def new_kernel(self):
        changed, installed, _removed = self.packages()
        for x in installed + changed:
            if _KERNEL.match(x[0]):
                return x[-2].split(":", 1)[-1]
        return ""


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
            files = subprocess.run(["rpm", "-ql", "--", n], capture_output=True, text=True, timeout=20,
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


def _short(names, limit=5):
    """A few names to say "among them": the programs first (not libraries, translations nor development files)."""
    plain = [n for n in names if not re.match(r"^(lib|python3\d*-|perl-|ghc-|rubygem-|texlive-)", n)
             and not n.endswith(("-lang", "-devel", "-doc", "-debuginfo"))]
    pick = (plain or list(names))[:limit]
    return ", ".join(pick)


def summary(job, finished_at=None):
    """What the notice says: dict(kind 'ok'|'stopped'|'error', title, when, items [(icon, title, detail, more)],
    boxes [(kind, text, title)], reboot, failed (the step), kernel)."""
    from .pages.workstrip import duration
    outcome = job.outcome()
    kinds = job.kinds()
    kind = "update" if "update" in kinds else ("mixed" if {"install", "remove"} <= kinds else
                                              next(iter(kinds), "update"))
    changed, installed, removed = job.packages()
    req = job.requested()
    at = time.strftime("%H:%M", time.localtime(finished_at or job.end or time.time()))
    took = duration(max(1, int((finished_at or job.end or time.time()) - job.start)))
    single = None
    if outcome == "done" and kind in ("install", "remove") and len(req) == 1:
        single = req[0]
    if outcome == "done":
        title = {"update": _("The update ended well"),
                 "install": (_("{name} has been installed").format(name=single) if single else
                             _("The installation ended well")),
                 "remove": (_("{name} has been removed").format(name=single) if single else
                            _("The packages have been removed")),
                 "mixed": _("The changes have been made")}[kind]
        when = _("Finished at {time} · it took {duration}").format(time=at, duration=took)
        state = "ok"
    elif outcome == "stopped":
        title = _("Stopped as you asked")
        when = _("Stopped at {time} · it had been working for {duration}").format(time=at, duration=took)
        state = "stopped"
    else:
        title = {"update": _("The update did not finish"), "install": _("The installation did not finish"),
                 "remove": _("The packages could not be removed"),
                 "mixed": _("The changes could not all be made")}[kind]
        when = _("Stopped at {time} · after {duration}").format(time=at, duration=took)
        state = "error"
    items, boxes = [], []
    names = lambda lst: [x[0] for x in lst]  # noqa: E731
    if changed:
        items.append(("system-software-update",
                      ngettext("{n} package updated", "{n} packages updated", len(changed)).format(n=_n(len(changed))),
                      _("Among them: {names}.").format(names=_short(sorted(names(changed)))), sorted(names(changed))))
    if installed:
        kern = job.new_kernel()
        detail = (_("The new kernel ({version}) and what the other packages need.").format(version=kern) if kern
                  and kind == "update" else _("Among them: {names}.").format(names=_short(sorted(names(installed)))))
        items.append(("package-new|list-add",
                      ngettext("{n} new package", "{n} new packages", len(installed)).format(n=_n(len(installed))),
                      detail, sorted(f"{x[0]} {x[1].split(':', 1)[-1]}" for x in installed)))
    if removed:
        old = [x for x in removed if any(i[0] == x[0] for i in installed)]
        detail = (_("Old versions that the new ones replace.") if old and len(old) == len(removed) else
                  _("Among them: {names}.").format(names=_short(sorted(names(removed)))))
        items.append(("package-remove|list-remove",
                      ngettext("{n} package removed", "{n} packages removed", len(removed)).format(n=_n(len(removed))),
                      detail, sorted(f"{x[0]} {x[1].split(':', 1)[-1]}" for x in removed)))
    fp = job.flatpak_names()
    if fp:
        items.append(("flatpak-discover|package-x-generic",
                      ngettext("{n} Flatpak app or runtime changed", "{n} Flatpak apps or runtimes changed",
                               len(fp)).format(n=_n(len(fp))), "", fp))
    if job.firmware():
        items.append(("cpu|preferences-system", _("Firmware updated"),
                      _("The new firmware is used when the computer or the device restarts."), None))
    failed = job.failed_step()
    if state == "error" and failed is not None:
        code = getattr(failed, "code", None)
        items.append(("dialog-error", _("It failed here: {step}").format(step=_step_words(failed)),
                      (_("Exit code {code}.").format(code=code) if code is not None else ""), None))
        from .explain import SERIOUS, UNKNOWN, WARN, explain
        expl = [e for e in explain(getattr(failed, "output", "") or "") if e["severity"] in (SERIOUS, WARN, UNKNOWN)]
        if expl and expl[0].get("what"):
            boxes.append(("info", expl[0]["what"], _("What it means")))
        if expl and expl[0].get("todo"):
            boxes.append(("info", expl[0]["todo"], _("What you can do")))
    if state != "ok":
        boxes.append(("info", _("Nothing was changed on the computer.") if not (changed or installed or removed or fp)
                      else _("What was done before it stays; “Show what it did” shows it, and you can undo it there."),
                      _("Your computer")))
    reboot = job.reboot()
    if reboot:
        kern = job.new_kernel()
        boxes.insert(0, ("warn", (_("There is a new kernel ({version}). Until you restart, the computer goes on with "
                                    "the old one. You can keep working and restart when it suits you.").format(
            version=kern) if kern else _("zypper says that the computer must be restarted for the changes to take "
                                         "effect. You can keep working and restart when it suits you.")),
                         _("The computer needs a restart")))
    return dict(kind=state, title=title, when=when, items=items, boxes=boxes, reboot=reboot, failed=failed,
                single=single, what=kind)


def _step_words(st):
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

    def __init__(self, parent, info, buttons, apps=()):
        super().__init__(parent)
        from . import question as Q
        from . import APP_NAME
        color = {"ok": GREEN, "stopped": ORANGE, "error": RED}[info["kind"]]
        self.setWindowTitle(APP_NAME)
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
        pic.setPixmap(icon({"ok": "emblem-success", "stopped": "emblem-warning", "error": "emblem-error"}[info["kind"]],
                           "dialog-ok-apply").pixmap(80, 80))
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
            bv.addWidget(_item(a["icon"] or "system-run", a["name"], _("Installed now: {package}").format(
                package=a["package"]), None, b))
        for it in info["items"]:
            bv.addWidget(_item(*it))
        for kind, text, title in info["boxes"]:
            bv.addWidget(Q.box(kind, text, title))
        bv.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(body)
        self._scroll, self._body = scroll, body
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
