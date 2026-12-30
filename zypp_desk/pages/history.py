# SPDX-License-Identifier: GPL-3.0-or-later
"""History (the redesign of 2.0): one list of the changes, by day, and the card of the chosen one.

The list holds what Zypp Desk changed (operations.py keeps what each change did to the installed packages: it needs
no password), each with the time, how it went, a title in words, what it did and "Undo…". The pills of the header
show only the updates, the installs or the removals; with snapper's "root" configuration, also the snapshots. The
switch at the right adds what was done with zypper outside Zypp Desk: zypper's own history (/var/log/zypp/history),
which only root can read, so it is read only when asked (one password, with the list of snapshots).

The card of a change made with Zypp Desk: its title, when and how it went, three boxes with how many packages were
updated, installed and removed, a note when it installed a new kernel, its commands, "Show what it did" (the window
of Zypp Desk's changes) and "Undo…" (the opposite, prepared in the bar at the bottom). The card of a change of
zypper's history: what changed, its command and, with snapper, comparing the files or undoing it. The card of a
snapshot: what it is and, for the pair taken around a change, comparing or undoing. If the computer was started
from an older snapshot, a band on top offers to keep it (snapper rollback). In Snapshots, the header offers a
snapshot made by hand (snapper create) and how many snapshots are kept (snapper get-config / set-config).
"""

import gettext
import os
import re
import shlex
import subprocess
import time
from datetime import date, datetime, timedelta
from functools import lru_cache
from pathlib import Path

from PySide6.QtCore import QDate, QEvent, QFileSystemWatcher, QLocale, QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter
from PySide6.QtWidgets import (QButtonGroup, QCheckBox, QDialog, QDialogButtonBox, QFrame, QGridLayout, QHBoxLayout,
                               QHeaderView, QLabel, QLineEdit, QListWidget, QListWidgetItem, QPlainTextEdit,
                               QSizePolicy, QSpinBox, QStackedWidget, QStyle, QStyledItemDelegate, QToolButton,
                               QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from .. import host, i18n, operations, snapper
from ..i18n import _, ngettext, pgettext
from ..runner import PKEXEC_CANCELLED, Step, zypper_subcommand
from ..style import BLUE, GREEN, GREY, ORANGE, RED, as_icon, row_hover, row_selected, title_grey
from ..tasks import run_async
from ..ui import tip_text  # noqa: I001
from ..ui import (Card, ElidedLabel, FlowLayout, PAGE_MARGINS, Page, RoomSplitter, app_link, button, error_box, heading,
                  icon, info_box, middle_hint, mono, muted)
from .programlist import keyboard_link

ROW_ROLE = Qt.ItemDataRole.UserRole
INFO_BOX = ("background: rgba(29, 153, 243, 0.12); border: 1px solid rgba(29, 153, 243, 0.30); "
            "border-radius: 10px; padding: 8px 10px;")
CHANGES_ORDER = ("update", "install", "remove", "downgrade", "reinstall", "radd", "rremove", "ralias", "rurl",
                 "rprio")
# the kernels the computer starts from (a new one needs a restart); not their -devel or -source
KERNEL_RE = re.compile(r"^kernel-(default|longterm|rt|preempt|vanilla|kvmsmall|64kb|azure|zfcpdump)$")
NAMES_SHOWN = 4     # names after the counts of a row
COMMANDS_SHOWN = 4  # commands in the card ("Show what it did" has them all)
TIP_MAX = 600       # characters of a command in its tooltip (an update in parts names thousands of packages)
SLACK = 120         # seconds between the end of a run and the moment Zypp Desk kept what it did
LONGEST_RUN = 12 * 3600  # a run of Zypp Desk is never longer than this (to find its lines in zypper's history)

# ------------------------------------------------------------------ words
def group_label(kind, n):
    """The title of a group in the list of changes of the card, with how many: 'Updated (212)'. Its own
    words (a plural here: in Catalan 'Actualitzats', not the 'Actualitzat' of a single package elsewhere)."""
    texts = {
        "update": ngettext("Updated ({n})", "Updated ({n})", n),
        "install": ngettext("Installed ({n})", "Installed ({n})", n),
        "remove": ngettext("Removed ({n})", "Removed ({n})", n),
        "downgrade": ngettext("Back to an older version ({n})", "Back to an older version ({n})", n),
        "reinstall": ngettext("Installed again ({n})", "Installed again ({n})", n),
        "radd": ngettext("Repository added ({n})", "Repositories added ({n})", n),
        "rremove": ngettext("Repository removed ({n})", "Repositories removed ({n})", n),
        "ralias": ngettext("Repository renamed ({n})", "Repositories renamed ({n})", n),
        "rurl": ngettext("Repository address changed ({n})", "Repository addresses changed ({n})", n),
        "rprio": ngettext("Repository priority changed ({n})", "Repository priorities changed ({n})", n),
    }
    shown = QLocale().toString(int(n))  # '1.803' in Catalan, not '1803'
    return texts[kind].format(n=shown) if kind in texts else f"{kind} ({shown})"


def join_names(names):
    names = list(names)
    if len(names) == 1:
        return names[0]
    return _("{list} and {last}").format(list=", ".join(names[:-1]), last=names[-1])


def count_text(counts):
    """'212 packages updated, 3 installed, 1 removed'."""
    parts = []
    for k in ("update", "install", "remove", "downgrade", "reinstall"):
        n = counts.get(k)
        if not n:
            continue
        first = not parts
        if k == "update":
            parts.append(ngettext("{n} package updated", "{n} packages updated", n) if first
                         else ngettext("{n} updated", "{n} updated", n))
        elif k == "install":
            parts.append(ngettext("{n} package installed", "{n} packages installed", n) if first
                         else ngettext("{n} installed", "{n} installed", n))
        elif k == "remove":
            parts.append(ngettext("{n} package removed", "{n} packages removed", n) if first
                         else ngettext("{n} removed", "{n} removed", n))
        elif k == "downgrade":
            parts.append(ngettext("{n} package back to an older version", "{n} packages back to an older version", n)
                         if first else ngettext("{n} back to an older version", "{n} back to an older version", n))
        else:
            parts.append(ngettext("{n} package installed again", "{n} packages installed again", n) if first
                         else ngettext("{n} installed again", "{n} installed again", n))
        parts[-1] = parts[-1].format(n=n)
    return ", ".join(parts)


def _name_title(one, many, names):
    if len(names) <= 1:
        return one.format(name=names[0] if names else "?")
    return many(len(names) - 1).format(name=names[0], n=len(names) - 1)


def describe(tx):
    """(title, line below it, icon kind) of a transaction, in plain words."""
    sub = tx.subcommand
    counts = tx.counts()
    kinds = set(counts)
    req = tx.requested_names
    installs = [c.name for c in tx.changes if c.kind == "install"]
    removes = [c.name for c in tx.changes if c.kind == "remove"]

    # what happened, not a command (the same words as "Install {name}" of the queue would read as a button)
    def install_title(names):
        return _name_title(_("Installed {name}"), lambda n: ngettext("Installed {name} and {n} more",
                                                                     "Installed {name} and {n} more", n), names)

    def remove_title(names):
        return _name_title(_("Removed {name}"), lambda n: ngettext("Removed {name} and {n} more",
                                                                   "Removed {name} and {n} more", n), names)

    if tx.via == "zypp-desk" and sub in ("install", "remove"):
        title, kind = _("Applied with Zypp Desk"), "zypp-desk"
    elif sub == "dup":
        title, kind = _("Update of the system (dup)"), "update"
    elif sub == "update":
        title, kind = _("Update (up)"), "update"
    elif sub == "patch":
        title, kind = _("Patches (patch)"), "update"
    elif sub == "install":
        title, kind = install_title(req or installs[:1]), "install"
    elif sub == "remove":
        title, kind = remove_title(req or removes[:1]), "remove"
    elif sub == "addrepo":
        title, kind = _("Repository added"), "repo"
    elif sub == "removerepo":
        title, kind = _("Repository removed"), "repo"
    elif sub in ("modifyrepo", "renamerepo"):
        title, kind = _("Repository changed"), "repo"
    elif sub == "refresh":
        title, kind = _("Repositories refreshed"), "repo"
    elif sub == "verify":
        title, kind = _("Dependencies fixed (verify)"), "update"
    elif sub == "inr":
        title, kind = _("New recommended packages (inr)"), "install"
    elif sub == "purge-kernels":
        title, kind = _("Old kernels removed"), "remove"
    elif sub == "source-install":
        title, kind = _("Source package installed"), "install"
    elif sub in ("addlocale", "removelocale"):
        title, kind = _("Languages changed"), "language"
    elif sub == "services":
        title, kind = _("Services changed"), "repo"
    elif sub == "removeptf":
        title, kind = _("Temporary fix removed (PTF)"), "remove"
    elif tx.is_zypper and sub:
        title, kind = "zypper " + sub, "other"
    # no command line (the start of the file) or another program (YaST, PackageKit): from what changed
    elif tx.repos and not tx.changes:
        rk = {r.kind for r in tx.repos}
        title = (_("Repository added") if rk == {"radd"} else _("Repository removed") if rk == {"rremove"}
                 else _("Repositories changed"))
        kind = "repo"
    elif tx.changes and all(c.name == "gpg-pubkey" for c in tx.changes):
        title, kind = _("Key imported"), "key"
    elif kinds == {"install"}:
        title, kind = (install_title(req) if req else _("Packages installed")), "install"
    elif kinds == {"remove"}:
        title, kind = (remove_title(req) if req else _("Packages removed")), "remove"
    elif kinds and kinds <= {"update", "downgrade", "reinstall"}:
        title, kind = _("Packages updated"), "update"
    elif tx.changes:
        title, kind = _("Packages changed"), "update"
    else:
        title, kind = _("No changes"), "other"
    if tx.dry_run:
        title = _("{title} (simulation)").format(title=title)
    elif tx.download_only:
        title = _("{title} (download only)").format(title=title)

    # the line below: what changed
    if not tx.changes:
        if tx.repos:
            line = ", ".join(dict.fromkeys(r.alias for r in tx.repos))
        elif tx.dry_run:
            line = _("a simulation: nothing changed")
        elif tx.download_only:
            line = _("only downloaded: nothing changed yet")
        else:
            line = _("nothing changed")
    elif len(kinds) == 1 and len(tx.changes) <= 3:
        names = join_names(dict.fromkeys(c.name for c in tx.changes))
        line = {"update": _("{names} updated"), "install": _("{names} installed"), "remove": _("{names} removed"),
                "downgrade": _("{names} back to an older version"),
                "reinstall": _("{names} installed again")}[kinds.pop()].format(names=names)
    elif kinds == {"install"} and req:
        n = len(tx.changes) - 1
        line = ngettext("{name} and {n} more package", "{name} and {n} more packages", n).format(name=req[0], n=n)
    else:
        line = count_text(counts)
    return title, line, kind


def date_text(d):
    """A date in the user's short format, with the whole year (22/11/2026, 11/22/2026, 22.11.2026)."""
    loc = QLocale()
    fmt = loc.dateFormat(QLocale.FormatType.ShortFormat)
    if "yyyy" not in fmt:
        fmt = fmt.replace("yy", "yyyy")
    return loc.toString(QDate(d.year, d.month, d.day), fmt)


def day_label(d, today=None):
    today = today or date.today()
    if d == today:
        return _("Today")
    if d == today - timedelta(days=1):
        return _("Yesterday")
    return date_text(d)


def when_text(dt, today=None, inside=False):
    """'Today at 15:43', 'Yesterday at 21:27', 'On 22/11/2026 at 19:10' to start a line; inside a sentence
    (inside=True) 'today at 15:43', 'yesterday at 21:27', 'on 22/11/2026 at 19:10'."""
    today = today or date.today()
    t = dt.strftime("%H:%M")
    if dt.date() == today:
        return (_("today at {time}") if inside else _("Today at {time}")).format(time=t)
    if dt.date() == today - timedelta(days=1):
        return (_("yesterday at {time}") if inside else _("Yesterday at {time}")).format(time=t)
    return (_("on {date} at {time}") if inside else _("On {date} at {time}")).format(date=date_text(dt.date()),
                                                                                       time=t)


def how_text(tx, when):
    via = tx.via
    if via == "zypp-desk":
        return _("{when}, with Zypp Desk").format(when=when)
    if via == "terminal":
        return _("{when}, from a terminal").format(when=when)
    if via == "yast":
        return _("{when}, with YaST").format(when=when)
    if via == "packagekit":
        return _("{when}, with PackageKit (Discover)").format(when=when)
    if via:
        return _("{when}, by {program}").format(when=when, program=via)
    return when


def snapshot_when(s):
    """When a snapshot was taken, to go inside a sentence ('yesterday at 21:35')."""
    if s is None:
        return ""
    if s.when is not None:
        return when_text(datetime.fromtimestamp(s.when), inside=True)
    if s.naive is not None:
        return when_text(s.naive, inside=True)
    return s.date_text


def short_versions(old, new):
    """'1.147.0 → 1.148.0': the versions without the release when they differ, the whole editions otherwise."""
    def version(e):
        return e.rpartition("-")[0] or e
    if old and new:
        vo, vn = version(old), version(new)
        return f"{vo} → {vn}" if vo != vn else f"{old} → {new}"
    return version(new or old)


def plain_label(text="", parent=None, wrap=True):
    lbl = QLabel(text, parent)
    lbl.setTextFormat(Qt.TextFormat.PlainText)
    lbl.setWordWrap(wrap)
    return lbl


def command_label(text="", parent=None):
    """The exact command, in monospace and grey; it wraps at spaces and never widens the card."""
    lbl = plain_label(text, parent)
    lbl.setFont(mono())
    lbl.setStyleSheet("color: palette(placeholder-text);")
    lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
    return lbl


# ------------------------------------------------------------------ dialogs
class ConfirmDialog:
    """A question in plain words, the exact command, and the button that does it: the common question
    (question.Question), so that Enter is "Not yet" and the look is the one of every other question. exec() gives
    QDialog.DialogCode.Accepted for the button that does it."""

    def __init__(self, parent, title, question_text, paragraphs, command, ok_text, ok_style=None, subtitle="",
                 icon_name="view-history"):
        from .. import question
        self.dlg = question.Question(
            parent, question_text, window_title=title, icon_name=icon_name, lead=subtitle or None,
            extra=[question.label(text) for text in paragraphs], commands_=[command],
            buttons=[("no", _("Not yet"), False), ("yes", ok_text, True)], help_topic="system")

    def exec(self):
        key = self.dlg.exec()
        self.dlg.deleteLater()
        return QDialog.DialogCode.Accepted if key == "yes" else QDialog.DialogCode.Rejected


class FilesDialog(QDialog):
    """The files snapper saw change between two snapshots."""

    def __init__(self, parent, pre, post, rows):
        super().__init__(parent)
        self.setWindowTitle(_("Files changed between #{pre} and #{post}").format(pre=pre, post=post))
        self.resize(780, 560)
        self.rows = rows
        v = QVBoxLayout(self)
        created = sum(1 for f, _p in rows if f.startswith("+"))
        deleted = sum(1 for f, _p in rows if f.startswith("-"))
        summary = ngettext("{n} file changed", "{n} files changed", len(rows)).format(n=len(rows))
        if rows:
            summary += " · " + _("{created} created, {deleted} deleted, {other} modified").format(
                created=created, deleted=deleted, other=len(rows) - created - deleted)
        v.addWidget(heading(summary, 1.05, self))
        self.filter = QLineEdit(self)
        self.filter.setPlaceholderText(_("Filter by path…"))
        self.filter.setClearButtonEnabled(True)
        self.filter.textChanged.connect(self._fill)
        v.addWidget(self.filter)
        self.text = QPlainTextEdit(self)
        self.text.setReadOnly(True)
        self.text.setFont(mono())
        self.text.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        v.addWidget(self.text, 1)
        legend = muted(_("What the letters mean: + created · - deleted · c content changed · t type changed (for "
                         "example a file became a link) · p permissions · u owner · g group · x extended "
                         "attributes · a access lists (ACL) · . nothing changed in that respect"), self)
        v.addWidget(legend)
        box = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, self)
        box.rejected.connect(self.reject)
        v.addWidget(box)
        self._fill()

    def _fill(self):
        t = self.filter.text().strip().lower()
        lines = [f"{flags}  {path}" for flags, path in self.rows if not t or t in path.lower()]
        self.text.setPlainText("\n".join(lines) if self.rows else _("snapper found no changed files."))


# ------------------------------------------------------------------ snapshots by hand, and how many are kept
class _Field(QLineEdit):
    """A line of a question: Enter only ends the typing (the question's default button, "Not yet", would close it and
    lose what was typed; and Enter never starts a change)."""

    def keyPressEvent(self, ev):
        super().keyPressEvent(ev)
        if ev.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            ev.accept()


class _Spin(QSpinBox):
    """A number of a question: Enter only ends the typing, as _Field."""

    def keyPressEvent(self, ev):
        super().keyPressEvent(ev)
        if ev.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            ev.accept()


def _password_text():
    """Whose password the question asks for, when the window looks after another computer (None: this one's)."""
    if host.is_remote():
        return _("It will ask for the administrator password of {computer}.").format(computer=host.name())
    return None


def description_problem_text(problem):
    """Why the description is not taken, in words ('' when it is, or when nothing is written yet)."""
    return {"long": _("At most {n} characters.").format(n=snapper.DESCRIPTION_MAX),
            "dash": _("It cannot start with “-”."),
            "character": _("It cannot have line breaks or invisible characters.")}.get(problem, "")


class SnapshotDialog:
    """"Take a snapshot now?": what to write on it, and the command that takes it (snapper create, without a cleanup
    algorithm: snapper never deletes it by itself). exec() gives the description, or None."""

    def __init__(self, parent):
        from .. import question
        self.question = question
        field = QWidget()
        fv = QVBoxLayout(field)
        fv.setContentsMargins(0, 0, 0, 0)
        fv.setSpacing(6)
        lbl = question.label(_("What to write on it, to recognise it later:"))
        fv.addWidget(lbl)
        self.edit = _Field(field)
        self.edit.setMaxLength(snapper.DESCRIPTION_MAX)
        self.edit.setPlaceholderText(_("For example: Before trying a new driver"))
        self.edit.setToolTip(_("A short text: snapper shows it next to the snapshot."))
        lbl.setBuddy(self.edit)
        fv.addWidget(self.edit)
        self.problem = question.label("", small=True, color=RED)
        self.problem.hide()
        fv.addWidget(self.problem)
        self.dlg = question.Question(
            parent, _("Take a snapshot now?"), window_title=_("Snapshot"), icon_name="camera-photo",
            lead=_("A snapshot keeps the system as it is now (not your home folder). If something goes wrong later, "
                   "the system can go back to how it was."),
            extra=[field, question.box("info", _("It is kept until you delete it: snapshots made by hand are not "
                                                 "deleted on their own.") + " " + how_to_delete())],
            commands_=[self.command()], width=620, password_text=_password_text(),
            buttons=[("no", _("Not yet"), False), ("yes", _("Yes, take it"), True)])
        self.yes = self.dlg.buttons["yes"]
        self.edit.textChanged.connect(self._changed)
        self._changed()
        QTimer.singleShot(0, self.edit, self.edit.setFocus)

    def description(self):
        return self.edit.text().strip()

    def command(self):
        return Step("snapper-create", [self.description()]).display()

    def _changed(self, _text=None):
        problem = snapper.description_problem(self.description())
        why = description_problem_text(problem)
        self.problem.setText(why)
        self.problem.setVisible(bool(why))
        self.yes.setEnabled(not problem)
        self.yes.setToolTip(self.question.default_tip(False, [self.command()]) if not problem
                            else why or _("Write first what it is for."))
        self.dlg.set_commands([self.command()])

    def exec(self):
        key = self.dlg.exec()
        desc = self.description()
        self.dlg.deleteLater()
        return desc if key == "yes" and not snapper.description_problem(desc) else None


class LimitsDialog:
    """"How many snapshots are kept?": snapper's limits of the "root" configuration (NUMBER_LIMIT,
    NUMBER_LIMIT_IMPORTANT: from N to M) and the hourly snapshots (TIMELINE_CREATE), with how many there are now.
    exec() gives the settings to write (only what changed: ['KEY=VALUE']), or None."""

    def __init__(self, parent, conf, count=None, used=None):
        from .. import question
        self.question = question
        self.current = snapper.current_settings(conf)
        self.shown = {}  # what the question showed first (a value snapper had that could not be read: its default)
        grid = QWidget()
        g = QGridLayout(grid)
        g.setContentsMargins(0, 0, 0, 0)
        g.setHorizontalSpacing(12)
        g.setVerticalSpacing(8)
        g.setColumnStretch(2, 1)  # the numbers right after the words, as in the other questions
        self.spins = {}
        rows = [("NUMBER_LIMIT", _("Of each change of packages (before and after)"),
                 _("Each change of packages takes two snapshots: one before it and one after it.")),
                ("NUMBER_LIMIT_IMPORTANT", _("Of the important changes (the kernel, glibc…)"),
                 _("The changes that touch the kernel, glibc, systemd and other packages the system needs to "
                   "start: snapper keeps these apart."))]
        for i, (key, text, tip) in enumerate(rows):
            name = question.label(text)
            # one line when it fits (a wrapped label in a grid is given the least room); longer words wrap
            name.setMinimumWidth(min(name.fontMetrics().horizontalAdvance(text) + 4, 360))
            name.setToolTip(tip)
            g.addWidget(name, i, 0)
            lo_v, hi_v = self.current[key] or snapper.DEFAULTS[key]
            lo, hi = _Spin(grid), _Spin(grid)
            floor = min(1, hi_v)  # "to" is at least 1 (0 would delete them all), unless snapper already has 0
            hi.setRange(max(floor, lo_v), min(snapper.LIMIT_MAX, max(100, hi_v)))
            hi.setValue(hi_v)
            lo.setRange(0, hi_v)
            lo.setValue(lo_v)
            lo.setToolTip(_("When the disk is short of room, snapper deletes the oldest ones down to this many."))
            hi.setToolTip(_("snapper keeps at most this many, and deletes the oldest ones."))
            lo.valueChanged.connect(lambda v, h=hi, f=floor: (h.setMinimum(max(f, v)), self._changed()))
            hi.valueChanged.connect(lambda v, low=lo: (low.setMaximum(v), self._changed()))
            hb = QHBoxLayout()
            hb.setSpacing(6)
            hb.addWidget(question.label(pgettext("from N to M snapshots", "from"), small=True, muted=True,
                                        wrap=False))
            hb.addWidget(lo)
            hb.addWidget(question.label(pgettext("from N to M snapshots", "to"), small=True, muted=True, wrap=False))
            hb.addWidget(hi)
            g.addLayout(hb, i, 1)
            self.spins[key] = (lo, hi)
            self.shown[key] = (lo_v, hi_v)
        self.timeline = QCheckBox(_("Also take one every hour (timeline)"), grid)
        self.timeline.setChecked(bool(self.current[snapper.TIMELINE_KEY]))
        self.shown[snapper.TIMELINE_KEY] = self.timeline.isChecked()
        self.timeline.setToolTip(_("snapper takes a snapshot every hour and keeps only some of them (by hour, day, "
                                   "month and year). They take room on the disk too."))
        self.timeline.toggled.connect(lambda _on: self._changed())
        g.addWidget(self.timeline, len(rows), 0, 1, 2)
        less = _("With fewer snapshots less history is kept, but less disk is used.")
        if count is None:
            usage = less
        elif used is not None:
            usage = ngettext("There is {n} now, which takes up at least {size}.",
                             "There are {n} now, which take up at least {size}.", count).format(
                n=count, size=QLocale().formattedDataSize(int(used), 1)) + " " + less
        else:
            usage = ngettext("There is {n} now.", "There are {n} now.", count).format(n=count) + " " + less
        self.dlg = question.Question(
            parent, _("How many snapshots are kept?"), window_title=_("Snapshots"), icon_name="camera-photo",
            lead=_("snapper deletes the oldest ones when it has more than you say here. It does not touch the ones "
                   "you make by hand."),
            extra=[grid, question.box("info", usage)], commands_=[self.command()], width=640,
            password_text=_password_text(),
            buttons=[("no", _("Not yet"), False), ("yes", _("Save"), True)])
        self.yes = self.dlg.buttons["yes"]
        self._changed()

    def values(self):
        out = {key: (lo.value(), hi.value()) for key, (lo, hi) in self.spins.items()}
        out[snapper.TIMELINE_KEY] = self.timeline.isChecked()
        return out

    def changes(self):
        """What to write: what differs from snapper's settings; a setting that could not be read, only when it was
        changed from what the question showed (Enter in a number, or a change undone, is not a change)."""
        values = self.values()
        touched = {k for k, v in values.items() if v != self.shown[k]}
        return snapper.settings_to_write(self.current, values, touched)

    def command(self):
        """snapper set-config with what changed; with every value while nothing has (the button is off then)."""
        settings = self.changes() or [f"{k}={snapper.setting_text(k, v)}" for k, v in self.values().items()]
        return Step("snapper-set-config", settings).display()

    def _changed(self):
        if not hasattr(self, "dlg"):
            return
        changed = bool(self.changes())
        self.yes.setEnabled(changed)
        self.yes.setToolTip(self.question.default_tip(False, [self.command()]) if changed
                            else _("Change a number or the box first: nothing has changed yet."))
        self.dlg.set_commands([self.command()])

    def exec(self):
        key = self.dlg.exec()
        settings = self.changes()
        self.dlg.deleteLater()
        return settings if key == "yes" and settings else None



# ------------------------------------------------------------------ Zypp Desk's own changes, in words
@lru_cache(maxsize=None)
def every_translation(msgid):
    """These English words and their translation in every language Zypp Desk has: a change keeps the title of its
    run in the language of that day."""
    out = {msgid}
    for d in getattr(i18n, "_LOCALE_DIRS", ()):
        try:
            langs = [p.name for p in Path(d).iterdir() if (p / "LC_MESSAGES" / f"{i18n.DOMAIN}.mo").is_file()]
        except OSError:
            continue
        for lang in langs:
            try:
                out.add(gettext.translation(i18n.DOMAIN, str(d), languages=[lang]).gettext(msgid))
            except (OSError, ValueError):
                continue
    return frozenset(out)


def _routine_prefixes():
    return {t.split("{text}")[0] for t in every_translation("Routine: {text}")} - {""}


def _words(command):
    try:
        return shlex.split(command)
    except ValueError:
        return command.split()


def zypper_calls(op):
    """[(subcommand, arguments after 'zypper')] of the zypper commands of a change, as they were shown."""
    out = []
    for c in op.get("commands") or []:
        w = _words(str(c))
        if w and os.path.basename(w[0]) == "zypper":
            out.append((zypper_subcommand(w[1:]), w[1:]))
    return out


def _named(args):
    """What an install or a remove names: the words after '--', or the ones that are not options."""
    _sub, rest = operations.after_subcommand(args)
    if "--" in rest:
        return rest[rest.index("--") + 1:]
    return [a for a in rest if not a.startswith("-")]


def op_kind(op):
    """The run that made a change: 'parts' (an update in parts), 'routine', 'cleanup' (what was no longer needed,
    removed at the end), 'dup', or '' (a change told by its packages)."""
    real = [(s, a) for s, a in zypper_calls(op) if not operations.is_dry_run(a) and not operations.is_download_only(a)]
    if any(s in ("update", "up") and "--download-in-advance" in a for s, a in real):
        return "parts"
    title = str(op.get("title") or "")
    if any(title.startswith(p) for p in _routine_prefixes()):
        return "routine"
    if title in every_translation("At the end, remove what is no longer needed") or (
            real and all(s in ("install", "in") and _named(a) and all(n.startswith("!") for n in _named(a))
                         for s, a in real)):
        return "cleanup"
    if any(s in ("dup", "dist-upgrade") for s, _a in real):
        return "dup"
    return ""


def op_source(op):
    """'web' when a change installed a program downloaded from the web of its authors, 'file' for an .rpm file
    that was opened, '' for the repositories."""
    src = ""
    for _s, args in zypper_calls(op):
        for a in args:
            if not a.lower().endswith(".rpm"):
                continue
            if "/zypp-desk/downloads/" in a and "/zypp-desk/downloads/opened/" not in a:
                return "web"
            src = "file"
    return src


def op_counts(op):
    """(updated, installed, removed) of a change made with Zypp Desk."""
    return tuple(len(op.get(k) or []) for k in ("changed", "installed", "removed"))


def op_names(op):
    """The names of its packages: the new ones first, then the removed and the updated ones (each once)."""
    return list(dict.fromkeys(x[0] for k in ("installed", "removed", "changed") for x in op.get(k) or []))


def number(n):
    return QLocale().toString(int(n))  # '2.913' in Catalan


def count_text_of(kind, n):
    """'2.913 updated', '8 new', '4 removed' (kind: changed, installed, removed)."""
    text = {"changed": ngettext("{n} updated", "{n} updated", n), "installed": ngettext("{n} new", "{n} new", n),
            "removed": ngettext("{n} removed", "{n} removed", n)}[kind]
    return text.format(n=number(n))


def count_word(kind, n):
    """The same words without the number, under the big number of a box of the card."""
    text = {"changed": ngettext("{n} updated", "{n} updated", n), "installed": ngettext("{n} new", "{n} new", n),
            "removed": ngettext("{n} removed", "{n} removed", n)}[kind]
    return " ".join(text.replace("{n}", " ").split())


def op_title(op):
    """'Update in parts', 'Update (the routine)', 'Installed bitwarden (from the web)', 'Updated zypp-desk'…"""
    kind = op_kind(op)
    if kind == "parts":
        return _("Update in parts")
    if kind == "routine":
        return _("Update (the routine)")
    if kind == "cleanup":
        return _("Cleanup at the end")
    if kind == "dup":
        return _("Update of the system (dup)")
    from .operations import names_text
    n_up, n_new, n_rm = op_counts(op)

    def names(key):
        return names_text([x[0] for x in op.get(key) or []], 2)

    if n_new and not n_up and not n_rm:
        title = ngettext("Installed {names}", "Installed {names}", n_new).format(names=names("installed"))
    elif n_up and not n_new and not n_rm:
        title = ngettext("Updated {names}", "Updated {names}", n_up).format(names=names("changed"))
    elif n_rm and not n_new and not n_up:
        return ngettext("Removed {names}", "Removed {names}", n_rm).format(names=names("removed"))
    # the run of “Do it now…” (2.0: "Doing the prepared changes"; the runs of before keep the old title)
    elif str(op.get("title") or "") in (every_translation("Doing the prepared changes")
                                        | every_translation("Applying the queue")):
        return _("Prepared changes applied")
    else:
        return _("Packages changed")
    src = op_source(op)
    if src == "web":
        return _("{title} (from the web)").format(title=title)
    if src == "file":
        return _("{title} (from a file)").format(title=title)
    return title


def op_line(op):
    """What it did, after the title: 'from 1.2.0-32.1 to 1.3.0-33.1', or '75 updated · 3 new · kernel-default, …'."""
    n_up, n_new, n_rm = op_counts(op)
    if n_up == 1 and not n_new and not n_rm:
        _name, old, new, *_rest = op["changed"][0]
        return _("from {old} to {new}").format(old=operations.plain_evr(old), new=operations.plain_evr(new))
    parts = [count_text_of(k, n) for k, n in (("changed", n_up), ("installed", n_new), ("removed", n_rm)) if n]
    names = op_names(op)
    if n_new or n_rm or len(names) > 1:
        parts.append(", ".join(names[:NAMES_SHOWN]) + (", …" if len(names) > NAMES_SHOWN else ""))
    return " · ".join(parts)


def outcome_text(outcome):
    return {"stopped": _("stopped half way"), "failed": _("ended with errors")}.get(outcome, _("it went well"))


def outcome_color(outcome):
    return {"stopped": ORANGE, "failed": RED}.get(outcome, GREEN)


def new_kernel(names):
    return any(KERNEL_RE.match(n) for n in names)


def kernels_of(tx):
    """The packages of a change of zypper's history that bring a kernel or modules for one, whatever it did to them."""
    return sorted({c.name for c in tx.changes if snapper.is_kernel(c.name)}) if tx is not None else []


def how_to_delete(number="N"):
    """Zypp Desk deletes no snapshot: the command that does."""
    return _("To delete a snapshot, type this in a terminal, with its number: {command}").format(
        command=f"sudo snapper delete {number}")


def read_all(history_text, snapper_text):
    """snapper.load's answer, and where the kernel is kept (snapper.kernel_place)."""
    return (*snapper.load(history_text, snapper_text), snapper.kernel_place() if snapper_text is not None else "inside")


def undo_facts(names):
    """What the question about undoing needs: snapper.outside_snapshots, and snapper.kernel_place."""
    try:
        found = snapper.outside_snapshots(names)
    except (OSError, subprocess.SubprocessError):
        found = (None, {})
    return (*found, snapper.kernel_place())


def via_word(via):
    """Who made a change of zypper's history, in one word for the right of its row."""
    return {"zypp-desk": "Zypp Desk", "terminal": pgettext("who made a change", "terminal"), "yast": "YaST",
            "packagekit": "Discover", "": "zypper"}.get(via, via)


def _epoch(dt):
    return time.mktime(dt.timetuple())


def match_operations(ops, txs):
    """{change id: [the transactions of zypper's history its run made]}: the transactions Zypp Desk ran (snapper.py
    knows them by their --userdata or their -n) that changed some of its packages, after the change before it and
    before the moment it was kept. With them a change knows its snapshots."""
    out = {}
    mine = sorted((t for t in txs if t.via == "zypp-desk" and t.changes), key=lambda t: t.start)
    used = set()
    prev = None
    for op in sorted(ops, key=lambda o: o.get("time") or 0):
        end = float(op.get("time") or 0)
        low = end - LONGEST_RUN if prev is None else max(prev, end - LONGEST_RUN)
        names = set(op_names(op))
        found = []
        for t in mine:
            if id(t) in used:
                continue
            a, b = _epoch(t.start), _epoch(t.end)
            if a < low - SLACK or b > end + SLACK:
                continue
            if names & {c.name for c in t.changes}:
                found.append(t)
        for t in found:
            used.add(id(t))
        if found:
            out[op.get("id")] = found
        prev = end
    return out


def snapshot_datetime(s):
    if s is None:
        return None
    if s.when is not None:
        return datetime.fromtimestamp(s.when)
    return s.naive


def snapshot_kind_text(s):
    """What a single snapshot is, in words."""
    if s.cleanup == "timeline":
        return _("taken every hour (timeline)")
    if not s.cleanup:
        return _("made by hand: kept until you delete it")
    return _("snapper deletes it when there are too many")


# ------------------------------------------------------------------ the rows
class Entry:
    """A row of the list: a change made with Zypp Desk ('op'), a change of zypper's history ('tx') or a snapshot
    ('snap': a pair taken around a change, or one alone)."""

    __slots__ = ("kind", "key", "when", "title", "line", "right", "right_color", "link", "dot", "hollow", "cats",
                 "search", "op", "tx", "pre", "post", "snap")

    def __init__(self, kind, key, when, title, line):
        self.kind, self.key, self.when, self.title, self.line = kind, key, when, title, line
        self.right, self.right_color, self.link = "", None, False
        self.dot, self.hollow = GREY, False
        self.cats = set()
        self.search = ""
        self.op = self.tx = self.pre = self.post = self.snap = None


class EntryDelegate(QStyledItemDelegate):
    """A row as in the maquette: the time, a dot (how it went), the title in bold and what it did under it, and at
    the right "Undo…" (a link), "undone", who made it or the snapshots. The days are small grey capitals."""

    ROW, DAY = 52, 28

    def __init__(self, page):
        super().__init__(page)
        self.page = page

    def sizeHint(self, option, index):
        v = index.data(ROW_ROLE)
        return QSize(200, self.DAY if isinstance(v, str) else self.ROW)

    @staticmethod
    def _small(font):
        f = QFont(font)
        f.setPointSizeF(font.pointSizeF() * 0.92)
        return f

    def link_rect(self, rect, e, font):
        """Where the text at the right of a row is (the link "Undo…" of a change made with Zypp Desk)."""
        if not e.right:
            return QRect()
        fm = QFontMetrics(self._small(font))
        w = fm.horizontalAdvance(e.right) + 4
        return QRect(rect.right() - 14 - w, rect.center().y() - 11, w, 22)

    def paint(self, p, option, index):
        v = index.data(ROW_ROLE)
        if v is None:
            return super().paint(p, option, index)
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = option.rect
        pal = option.palette
        line = QColor(127, 140, 141, 55)
        dim = pal.placeholderText().color()
        if isinstance(v, str):  # a day
            band = QColor(127, 140, 141, 22)
            p.fillRect(r, band)
            p.setPen(line)
            p.drawLine(r.bottomLeft(), r.bottomRight())
            f = QFont(option.font)
            f.setPointSizeF(option.font.pointSizeF() * 0.82)
            f.setBold(True)
            f.setCapitalization(QFont.Capitalization.AllUppercase)
            f.setLetterSpacing(QFont.SpacingType.PercentageSpacing, 106)
            p.setFont(f)
            p.setPen(title_grey(pal))
            p.drawText(r.adjusted(12, 0, -8, 0), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, v)
            p.restore()
            return
        e = self.page.entries[v]
        if option.state & QStyle.StateFlag.State_Selected:
            p.fillRect(r, row_selected())
        elif option.state & QStyle.StateFlag.State_MouseOver:
            p.fillRect(r, row_hover())
        p.setPen(line)
        p.drawLine(r.bottomLeft(), r.bottomRight())
        small = self._small(option.font)
        sfm = QFontMetrics(small)
        # the time
        p.setFont(small)
        p.setPen(dim)
        p.drawText(QRect(r.left() + 12, r.top(), 46, r.height()),
                   Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, e.when.strftime("%H:%M"))
        # the dot
        c = QColor(as_icon(e.dot))
        p.setPen(c if e.hollow else Qt.PenStyle.NoPen)
        p.setBrush(Qt.BrushStyle.NoBrush if e.hollow else c)
        p.drawEllipse(r.left() + 62, r.center().y() - 4, 8, 8)
        left = r.left() + 80
        right = r.right() - 14
        # at the right
        if e.right:
            lr = self.link_rect(r, e, option.font)
            if e.link:
                color = pal.link().color()
                if self.page.hover_link == v:
                    small.setUnderline(True)
            else:
                color = QColor(e.right_color) if e.right_color else dim
            p.setFont(small)
            p.setPen(color)
            p.drawText(lr, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, e.right)
            small.setUnderline(False)
            right = lr.left() - 12
        room = max(20, right - left)
        bold = QFont(option.font)
        bold.setBold(True)
        p.setFont(bold)
        p.setPen(pal.text().color())
        p.drawText(QRect(left, r.top() + 6, room, 20), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                   QFontMetrics(bold).elidedText(e.title, Qt.TextElideMode.ElideRight, room))
        p.setFont(small)
        p.setPen(dim)
        p.drawText(QRect(left, r.top() + 26, room, 20), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                   sfm.elidedText(e.line, Qt.TextElideMode.ElideRight, room))
        p.restore()


# ------------------------------------------------------------------ the card
class NumberBox(QFrame):
    """A big number and what it counts under it ('2.913' / 'updated')."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("numbox")
        self.setStyleSheet("QFrame#numbox { border: 1px solid rgba(127, 140, 141, 0.35); border-radius: 8px;"
                           " background: palette(base); }")
        v = QVBoxLayout(self)
        v.setContentsMargins(10, 8, 10, 8)
        v.setSpacing(0)
        self.num = heading("", 1.55, self)
        self.num.setTextFormat(Qt.TextFormat.PlainText)
        self.word = muted("", self, wrap=False)
        f = self.word.font()
        f.setPointSizeF(f.pointSizeF() * 0.92)
        self.word.setFont(f)
        v.addWidget(self.num)
        v.addWidget(self.word)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setMinimumWidth(70)

    def set(self, n, word):
        self.num.setText(number(n))
        self.word.setText(word)
        self.setToolTip(f"{number(n)} {word}")


class CommandLine(ElidedLabel):
    """A command, in monospace on a light grey band, shortened with "…" (the whole one in its tooltip)."""

    def __init__(self, parent=None):
        super().__init__("", parent)
        self.setFont(mono())
        self.setContentsMargins(7, 3, 7, 3)
        self.setObjectName("cmdline")
        self.setStyleSheet("QLabel#cmdline { background: rgba(127, 140, 141, 0.12); border-radius: 4px; }")
        self.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)

    def set_full_text(self, text):
        super().set_full_text(text)
        full = self.full_text()
        self.setToolTip(full if len(full) <= TIP_MAX else full[:TIP_MAX] + " …")

    def _elide(self):
        self.setText(self.fontMetrics().elidedText(self.full_text(), Qt.TextElideMode.ElideRight,
                                                   max(20, self.contentsRect().width())))


def small_caps(text, parent=None):
    lbl = QLabel(text, parent)
    lbl.setTextFormat(Qt.TextFormat.PlainText)
    f = lbl.font()
    f.setBold(True)
    f.setPointSizeF(f.pointSizeF() * 0.82)
    f.setCapitalization(QFont.Capitalization.AllUppercase)
    f.setLetterSpacing(QFont.SpacingType.PercentageSpacing, 106)
    lbl.setFont(f)
    lbl.setStyleSheet("color: palette(placeholder-text);")
    return lbl


class EntryCard(QWidget):
    """The card of the chosen row: the same widgets for every kind of row, shown or hidden (nothing is created or
    deleted while browsing)."""

    def __init__(self, page, parent=None):
        super().__init__(parent)
        self.page = page
        self.entry = None
        v = self.v = QVBoxLayout(self)
        v.setContentsMargins(4, 2, 4, 2)
        v.setSpacing(10)
        # nothing chosen: the hint in the middle of the card, as on the card of a package
        self.placeholder_box, self.placeholder = middle_hint(_("Choose a change on the left to see what it did."), self)
        v.addWidget(self.placeholder_box, 1)
        names = QVBoxLayout()
        names.setSpacing(2)
        self.title = heading("", 1.3, self)
        self.title.setWordWrap(True)
        self.title.setTextFormat(Qt.TextFormat.PlainText)
        self.how = muted("", self)
        self.how.setTextFormat(Qt.TextFormat.PlainText)
        names.addWidget(self.title)
        names.addWidget(self.how)
        v.addLayout(names)

        self.boxes_w = QWidget(self)
        bh = QHBoxLayout(self.boxes_w)
        bh.setContentsMargins(0, 0, 0, 0)
        bh.setSpacing(8)
        self.boxes = [NumberBox(self.boxes_w) for _i in range(3)]
        for b in self.boxes:
            bh.addWidget(b, 1)
        v.addWidget(self.boxes_w)

        self.callout = plain_label("", self)
        self.callout.setStyleSheet(INFO_BOX)
        f = self.callout.font()
        f.setBold(True)
        self.callout.setFont(f)
        v.addWidget(self.callout)

        self.grid_box = QWidget(self)
        self.grid = QGridLayout(self.grid_box)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setHorizontalSpacing(18)
        self.grid.setVerticalSpacing(6)
        self.grid.setColumnStretch(1, 1)
        self._kv_labels = []
        v.addWidget(self.grid_box)

        self.changes = QTreeWidget(self)
        self.changes.setHeaderHidden(True)
        self.changes.setColumnCount(2)
        self.changes.setRootIsDecorated(False)
        self.changes.setItemsExpandable(False)
        self.changes.setIndentation(10)
        self.changes.setSelectionMode(QTreeWidget.SelectionMode.NoSelection)
        self.changes.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        # the versions are shortened (… at the end, the whole text in the tooltip) instead of scrolling sideways
        self.changes.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.changes.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.changes.header().setMinimumSectionSize(30)
        self.changes.header().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.changes.viewport().installEventFilter(self)  # the names never take more than half of a narrow card
        self._name_width = 120
        self.changes.setStyleSheet("QTreeWidget { border: 1px solid rgba(127, 140, 141, 0.35); border-radius: 10px;"
                                   " padding: 4px 6px; background: palette(base); }")
        v.addWidget(self.changes, 1)  # it takes the room there is, and scrolls when it is not enough

        self.cmd_title = small_caps(_("The commands"), self)
        v.addWidget(self.cmd_title)
        cmds = QVBoxLayout()
        cmds.setSpacing(4)
        self.cmd_lines = [CommandLine(self) for _i in range(COMMANDS_SHOWN)]
        for c in self.cmd_lines:
            cmds.addWidget(c)
        v.addLayout(cmds)
        self.cmd_more = muted("", self)
        v.addWidget(self.cmd_more)

        snaps = QHBoxLayout()
        snaps.setSpacing(10)
        self.snap_line = muted("", self)
        self.snap_line.setTextFormat(Qt.TextFormat.PlainText)
        self.snap_link = QLabel(self)
        self.snap_link.setText(app_link("snapshots", _("Show them in Snapshots ›")))
        self.snap_link.setToolTip(_("Shows this change's snapshots, with “Compare the files…” and “Undo this "
                                    "change…”."))
        self.snap_link.linkActivated.connect(lambda _h: self.page.show_snapshots_of(self.entry))
        # a stop of Tab, and Enter opens it (it only shows the snapshots)
        keyboard_link(self.snap_link, _("Show them in Snapshots ›").rstrip(" ›"))
        snaps.addWidget(self.snap_line, 1)
        snaps.addWidget(self.snap_link)
        v.addLayout(snaps)

        self.note = muted("", self)
        self.note.setTextFormat(Qt.TextFormat.PlainText)
        v.addWidget(self.note)
        self.info = plain_label("", self)
        self.info.setStyleSheet(INFO_BOX)
        v.addWidget(self.info)
        self.stretch = QWidget(self)  # what the list of changes does not need: between the facts and the buttons
        self.stretch.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Expanding)
        v.addWidget(self.stretch, 1)

        btns = FlowLayout(spacing=8)  # wraps: in German "Diese Änderung rückgängig machen …" is long
        # a change made with Zypp Desk
        self.b_show = button(_("Show what it did"), "view-list-details", self.page.show_operation)
        self.b_show.setToolTip(_("Shows every package this change installed, removed or updated, and its commands, "
                                 "in the list of changes made with Zypp Desk. Nothing changes."))
        self.b_undo = button(_("Undo…"), "edit-undo", self.page.undo_operation)
        # a change of zypper's history, or a pair of snapshots: snapper
        self.b_compare = button(_("Compare the files…"), "document-compare", self.page.compare)
        self.b_snap_undo = button(_("Undo this change…"), "edit-undo", self.page.undo)
        for b in (self.b_show, self.b_undo, self.b_compare, self.b_snap_undo):
            btns.addWidget(b)
        v.addLayout(btns)
        self.undo_means = muted(_("Undoing puts the opposite in the bar at the bottom, with the other prepared "
                                  "changes. Earlier versions that no repository has any more cannot be brought "
                                  "back."), self)
        v.addWidget(self.undo_means)
        self.undo_cmd = command_label("", self)
        v.addWidget(self.undo_cmd)
        self.parts = (self.title, self.how, self.boxes_w, self.callout, self.grid_box, self.changes, self.cmd_title,
                      *self.cmd_lines, self.cmd_more, self.snap_line, self.snap_link, self.note, self.info,
                      self.b_show, self.b_undo, self.b_compare, self.b_snap_undo, self.undo_means,
                      self.undo_cmd)
        self.show_entry(None)

    # ---- pieces
    def _kv(self, rows):
        """Name: value lines (the same labels are reused)."""
        while len(self._kv_labels) < len(rows):
            i = len(self._kv_labels)
            key = muted("", self.grid_box, wrap=False)
            value = plain_label("", self.grid_box)
            self.grid.addWidget(key, i, 0, Qt.AlignmentFlag.AlignTop)
            self.grid.addWidget(value, i, 1)
            self._kv_labels.append((key, value))
        for i, (key, value) in enumerate(self._kv_labels):
            if i < len(rows):
                key.setText(rows[i][0])
                value.setText(rows[i][1])
            key.setVisible(i < len(rows))
            value.setVisible(i < len(rows))
        self.grid_box.setVisible(bool(rows))

    def _boxes(self, up, new, gone):
        for b, (kind, n) in zip(self.boxes, (("changed", up), ("installed", new), ("removed", gone))):
            b.set(n, count_word(kind, n))
        self.boxes_w.setVisible(True)

    def _commands(self, commands):
        commands = [c for c in commands if c]
        for i, c in enumerate(self.cmd_lines):
            c.set_full_text(commands[i] if i < len(commands) else "")
            c.setVisible(i < len(commands))
        more = len(commands) - COMMANDS_SHOWN
        self.cmd_more.setText(ngettext("and {n} more: “Show what it did” has them all",
                                       "and {n} more: “Show what it did” has them all", more).format(n=more)
                              if more > 0 else "")
        self.cmd_more.setVisible(more > 0)
        self.cmd_title.setVisible(bool(commands))

    def _fill_changes(self, tx):
        t = self.changes
        t.clear()
        groups = {}
        for c in tx.changes:
            groups.setdefault(c.kind, []).append((c.name, short_versions(c.old, c.new), c))
        if tx.changes or len(tx.repos) > 1:  # one repository is already told above (name and address)
            for r in tx.repos:
                groups.setdefault(r.kind, []).append((r.alias, r.detail, None))
        bold = QFont(t.font())
        bold.setBold(True)
        several = len(groups) > 1
        rows = 0
        for kind in CHANGES_ORDER:
            items = groups.get(kind)
            if not items:
                continue
            parent = t
            if several:
                g = QTreeWidgetItem(t, [group_label(kind, len(items)), ""])
                g.setFirstColumnSpanned(True)
                g.setFont(0, bold)
                g.setForeground(0, t.palette().placeholderText())
                parent = g
                rows += 1
            # what was asked for first, then the rest by name
            for name, text, c in sorted(items, key=lambda x: (not (x[2] and x[2].requested), x[0].lower())):
                it = QTreeWidgetItem(parent, [name, text])
                it.setFont(0, bold)
                if c is not None:
                    tip = " → ".join(e for e in (c.old, c.new) if e)
                    it.setToolTip(1, f"{tip}  ({c.arch})" if c.arch else tip)
                    if c.repo:
                        it.setToolTip(0, tip_text(_("from the repository {repo}").format(repo=c.repo)))
                else:
                    it.setToolTip(1, text)
                rows += 1
            if several:
                g.setExpanded(True)
        t.resizeColumnToContents(0)
        self._name_width = min(t.columnWidth(0) + 16, 240)
        self._fit_columns()
        rh = max(t.sizeHintForRow(0), 20) if rows else 20
        t.setMinimumHeight(min(rows, 4) * rh + 14)
        t.setMaximumHeight(rows * rh + 14)
        t.setVisible(rows > 0)
        return rows > 0

    def _fit_columns(self):
        w = self.changes.viewport().width()
        self.changes.setColumnWidth(0, min(self._name_width, max(80, w // 2)) if w > 0 else self._name_width)

    def eventFilter(self, obj, ev):
        if ev.type() == QEvent.Type.Resize and obj is self.changes.viewport():
            self._fit_columns()
        return False

    def _snapper_buttons(self, pre, post, tx=None):
        """Compare and undo with snapper, for a pair of snapshots (pre, post) around tx; hidden without one."""
        page = self.page
        can = bool(pre and post and page.info is not None)
        no_undo = can and page.kernel_place != "inside" and bool(kernels_of(tx))  # the question says why
        self.undo_cmd.setText(Step("snapper-undo", [str(pre), str(post)]).display() if can else "")
        for w in (self.undo_cmd, self.b_compare, self.b_snap_undo):
            w.setVisible(can and not (no_undo and w is self.undo_cmd))
        if pre and page.info is not None and page.kernel_place != "apart":  # (there nothing starts from a snapshot)
            self.info.setText(_("If the computer does not start after a change, choose snapshot #{pre} in the boot "
                                "menu. Once it has started, “Keep snapshot #{pre}…” will appear here.").format(pre=pre))
            self.info.show()
        if not can:
            return
        self.b_compare.setToolTip(_("Lists the files snapper saw change between #{pre} and #{post}, in a window. "
                                    "It needs the administrator password. Nothing changes.").format(
            pre=pre, post=post) + "\n" + Step("snapper-status", [str(pre), str(post)]).display())
        # started from an older snapshot (read-only): nothing can be put back until it is kept or left
        booted_old = snapper.boot_state(page.info) is not None
        self.b_snap_undo.setEnabled(not booted_old)
        self.b_snap_undo.setToolTip(
            _("Not now: the computer is running from an older snapshot (see the band above).") if booted_old else
            _("Says why this change cannot be undone from here, and what works instead. Nothing changes.") if no_undo else
            _("Asks first, then puts the system files back as they were in snapshot #{pre}, now.").format(pre=pre)
            + "\n" + self.undo_cmd.text())

    # ---- the card of a row
    def show_entry(self, e):
        self.entry = e
        for w in self.parts:
            w.setVisible(False)
        self.placeholder_box.setVisible(e is None)
        self.stretch.setVisible(e is not None)  # (the hint takes the room of the card)
        if e is None:
            return
        self.title.setText(e.title)
        self.title.show()
        self.how.show()
        self.v.setStretchFactor(self.stretch, 1)
        if e.kind == "op":
            self._show_op(e)
        elif e.kind == "tx":
            self._show_tx(e)
        else:
            self._show_snap(e)

    def _show_op(self, e):
        op = e.op
        self.how.setText(f"{when_text(e.when)} · {outcome_text(op.get('outcome'))}")
        up, new, gone = op_counts(op)
        self._boxes(up, new, gone)
        if new_kernel(x[0] for x in op.get("installed") or []):
            self.callout.setText(_("It installed a new kernel: a restart was needed."))
            self.callout.show()
        self._commands(list(op.get("commands") or []))
        if e.pre:
            self.snap_line.setText(_("Snapshots") + ": " + (
                _("#{pre} before · #{post} after").format(pre=e.pre, post=e.post) if e.post
                else _("#{pre} before").format(pre=e.pre)))
            self.snap_line.show()
            self.snap_link.show()
        undone = bool(op.get("undone_by"))
        from .operations import UNDO_TIP
        self.b_undo.setEnabled(not undone)
        self.b_undo.setToolTip(_("Already undone.") if undone else UNDO_TIP())
        for w in (self.b_show, self.b_undo, self.undo_means):
            w.show()

    def _show_tx(self, e):
        tx, page = e.tx, self.page
        self.how.setText(how_text(tx, when_text(tx.start)))
        counts = tx.counts()
        if tx.changes:
            self._boxes(counts.get("update", 0) + counts.get("downgrade", 0) + counts.get("reinstall", 0),
                        counts.get("install", 0), counts.get("remove", 0))
        if new_kernel(c.name for c in tx.changes if c.kind == "install"):
            self.callout.setText(_("It installed a new kernel: a restart was needed."))
            self.callout.show()
        rows = []
        if tx.pre and tx.post:
            rows.append((_("Snapshots"), _("#{pre} before · #{post} after").format(pre=tx.pre, post=tx.post)))
        elif tx.pre:
            rows.append((_("Snapshots"), _("#{pre} before").format(pre=tx.pre)))
        if tx.repos and len(tx.repos) == 1:
            r = tx.repos[0]
            rows.append((_("Repository"), r.alias))
            if r.kind in ("radd", "rurl") and r.detail:
                rows.append((_("Address"), r.detail))
        self._kv(rows)
        if self._fill_changes(tx):
            self.v.setStretchFactor(self.stretch, 0)  # the list of changes takes the room first
        self._commands([tx.display_command])
        note = page.snapshot_note(tx)
        self.note.setText(note)
        self.note.setVisible(bool(note))
        self._snapper_buttons(tx.pre, tx.post, tx)

    def _show_snap(self, e):
        s = e.snap
        when = snapshot_datetime(s)
        how = when_text(when) if when else s.date_text
        self.how.setText(how + (" · " + s.user if s.user and s.user != "root" else ""))
        rows = []
        if e.post is not None or s.type == "pre":
            rows.append((_("Snapshots"), _("#{pre} before · #{post} after").format(pre=e.pre, post=e.post)
                         if e.post else _("#{pre} before").format(pre=e.pre)))
        else:
            rows.append((_("Snapshot"), f"#{s.number} · {snapshot_kind_text(s)}"))
        if s.description:
            rows.append((_("Description"), s.description))
        if e.tx is not None and e.tx.changes:
            rows.append((_("Packages"), count_text(e.tx.counts())))
        if s.used_space is not None:
            rows.append((_("Room on the disk"), QLocale().formattedDataSize(int(s.used_space), 1)))
        flags = []
        if s.active:
            flags.append(_("the computer runs from it now"))
        if s.default:
            flags.append(_("the computer starts from it"))
        if flags:
            rows.append((_("Now"), "; ".join(flags)))
        self._kv(rows)
        if e.post is None and s.type == "pre":
            self.note.setText(_("This change did not finish: there is no snapshot from after it, so it cannot be "
                                "compared or undone from here."))
            self.note.show()
        else:  # the two of a change go together; snapper refuses the ones the computer runs or starts from
            both = [n for n in (e.pre, e.post) if n] or [s.number]
            if all(x and x.number and not x.active and not x.default for x in map(self.page.info.by_number, both)):
                self.note.setText(how_to_delete(" ".join(map(str, both))))
                self.note.show()
        self._snapper_buttons(e.pre, e.post, e.tx)


class _ClickLabel(QLabel):
    """The words of the switch: a click on them turns it too."""

    clicked = Signal()

    def mouseReleaseEvent(self, ev):
        if ev.button() == Qt.MouseButton.LeftButton and self.rect().contains(ev.position().toPoint()):
            self.clicked.emit()
        super().mouseReleaseEvent(ev)


# ------------------------------------------------------------------ the page
class HistoryPage(Page):
    key = "history"
    title = _("History")
    icon_name = "view-history"

    FILTERS = ("all", "update", "install", "remove", "snapshots")

    def __init__(self, ctx, parent=None):
        super().__init__(ctx, parent)
        self.ops = []             # what Zypp Desk changed (operations.load_all), newest first
        self._ops_stamp = None
        self._ops_loading = False
        self.txs = []             # zypper's history, newest first, once read (it needs the password)
        self.desc = []            # (title, line, kind) of each transaction
        self.info = None          # snapper.SnapperInfo when snapper's list was read
        self.kernel_place = "inside"  # snapper.kernel_place(), read with it
        self.snap_state = "unknown"  # absent, ok, none (no root config), failed
        self.snap_error = ""
        self.oldest = None
        self.hist_loaded = False  # zypper's history and snapper's list have been read
        self.hist_time = None
        self.reading = False
        self.op_txs = {}          # change id → its transactions of zypper's history
        self.entries = []
        self.filter = "all"
        self._filter_text = ""
        self._show_empty = False
        self._read_error = ""
        self.hover_link = None
        self._split_moved = False

        # ------------------------------------------------ the header: the pills, and at the right the switch
        self.pills = {}
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        from .frame import SECTION_STYLE
        for key, text, tip in (
                ("all", pgettext("history filter", "All"), _("Every change")),
                ("update", pgettext("history filter", "Updates"), _("Only the changes that updated packages")),
                ("install", pgettext("history filter", "Installed"),
                 _("Only the changes that installed new packages")),
                ("remove", pgettext("history filter", "Removed"), _("Only the changes that removed packages")),
                ("snapshots", pgettext("history filter", "Snapshots"),
                 _("The snapshots snapper took of the system: around each change of packages, by hand and every "
                   "hour. Reading them needs the administrator password."))):
            b = QToolButton()
            b.setText(text)
            b.setToolTip(tip)
            b.setCheckable(True)
            b.setStyleSheet(SECTION_STYLE)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _c=False, k=key: self.set_filter(k))
            self._group.addButton(b)
            self.pills[key] = b
        self.pills["all"].setChecked(True)

        # one widget at the right of the header (its parts show and hide inside it)
        self.actions = QWidget()
        ah = QHBoxLayout(self.actions)
        ah.setContentsMargins(0, 0, 0, 0)
        ah.setSpacing(8)
        from .zyppconf import Switch
        self.switch_box = QWidget(self.actions)
        sh = QHBoxLayout(self.switch_box)
        sh.setContentsMargins(0, 0, 0, 0)
        sh.setSpacing(8)
        self.switch_label = _ClickLabel(_("Show also what was done with zypper outside Zypp Desk"), self.switch_box)
        self.switch_label.setStyleSheet("color: palette(placeholder-text);")
        self.switch = Switch(self.switch_box)
        tip = _("Adds zypper's own history (/var/log/zypp/history) to the list: what was done from a terminal, with "
                "YaST or with Discover, and the older changes Zypp Desk no longer keeps. Only root can read it, so "
                "it needs the administrator password. Nothing changes.")
        for w in (self.switch_label, self.switch):
            w.setToolTip(tip)
        self.switch.setAccessibleName(self.switch_label.text())
        self.switch_label.clicked.connect(self.switch.toggle)
        self.switch.toggled.connect(self._switched)
        sh.addWidget(self.switch_label)
        sh.addWidget(self.switch)
        ah.addWidget(self.switch_box)
        # with snapper's "root" configuration, in Snapshots: both open a question first
        self.b_take = button(_("Take a snapshot…"), "camera-photo", self.take_snapshot, parent=self.actions)
        self.b_take.setToolTip(_("Asks first, then saves the system as it is now in a snapshot, which snapper keeps "
                                 "until you delete it. It needs the administrator password."))
        self.b_limits = button(_("How many are kept…"), "configure", self.snapshot_limits, parent=self.actions)
        self.b_limits.setToolTip(_("Shows how many snapshots snapper keeps before it deletes the oldest ones, and "
                                   "lets you change it. Reading them needs the administrator password; nothing "
                                   "changes until you save."))
        ah.addWidget(self.b_take)
        ah.addWidget(self.b_limits)
        self.b_take.hide()
        self.b_limits.hide()

        lay = QVBoxLayout(self)
        lay.setContentsMargins(*PAGE_MARGINS)
        # ------------------------------------------------ the band: started from an older snapshot
        self.banner = QFrame(self)
        self.banner.setObjectName("bootbanner")
        self.banner.setStyleSheet("#bootbanner { background: rgba(246, 116, 0, 0.12); border: 1px solid "
                                  "rgba(246, 116, 0, 0.55); border-radius: 12px; }")
        bh = QHBoxLayout(self.banner)
        bh.setContentsMargins(14, 10, 14, 10)
        bi = QLabel(self.banner)
        bi.setPixmap(icon("dialog-warning", "emblem-important").pixmap(32, 32))
        bh.addWidget(bi, 0, Qt.AlignmentFlag.AlignTop)
        bv = QVBoxLayout()
        bv.setSpacing(2)
        self.banner_title = heading("", 1.1, self.banner)
        self.banner_title.setTextFormat(Qt.TextFormat.PlainText)
        self.banner_text = plain_label("", self.banner)
        bv.addWidget(self.banner_title)
        bv.addWidget(self.banner_text)
        bh.addLayout(bv, 1)
        # it changes the computer now (snapper rollback), after its question: the green button of the band
        self.b_keep = button(_("Keep this one…"), "dialog-ok-apply", self.keep_snapshot, primary=True)
        bh.addWidget(self.b_keep, 0, Qt.AlignmentFlag.AlignVCenter)
        self.banner.hide()
        lay.addWidget(self.banner)

        # ------------------------------------------------ the list | the card
        lc = Card(None, self)
        lc.lay.setContentsMargins(0, 0, 0, 0)
        lc.lay.setSpacing(0)
        top = QHBoxLayout()
        top.setContentsMargins(8, 8, 8, 6)
        self.find = QLineEdit(lc)
        self.find.setPlaceholderText(_("Filter by package or word…"))
        self.find.setAccessibleName(_("Filter by package or word…"))
        self.find.setClearButtonEnabled(True)
        self.find.addAction(icon("edit-find", "search"), QLineEdit.ActionPosition.LeadingPosition)
        self.find.setToolTip(_("Shows only the changes that touch a package, a repository or a word"))
        self.find.textChanged.connect(self._set_filter_text)
        top.addWidget(self.find)
        lc.lay.addLayout(top)
        self.list_stack = QStackedWidget(lc)
        self.list = QListWidget(lc)
        self.list.setFrameShape(QFrame.Shape.NoFrame)
        self.list.setItemDelegate(EntryDelegate(self))
        self.list.setMouseTracking(True)
        self.list.setUniformItemSizes(False)
        self.list.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        self.list.setStyleSheet("QListWidget { background: transparent; } QListWidget::item:selected "
                                "{ background: transparent; }")
        self.list.currentItemChanged.connect(lambda cur, _p: self._show(cur))
        self.list.viewport().installEventFilter(self)
        self.list_stack.addWidget(self.list)
        # in the place of the list: nothing to show, or the snapshots before reading them
        note_page = QWidget(lc)
        nv = QVBoxLayout(note_page)
        nv.setContentsMargins(24, 24, 24, 24)
        nv.addStretch(1)
        self.note_icon = QLabel(note_page)
        self.note_icon.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        nv.addWidget(self.note_icon)
        self.note_title = heading("", 1.15, note_page)
        self.note_title.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        self.note_title.setWordWrap(True)
        nv.addWidget(self.note_title)
        self.note_text = muted("", note_page)
        self.note_text.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        self.note_text.setMaximumWidth(520)
        row = QHBoxLayout()  # centred without an alignment flag: with one, a wrapped label gets too little height
        row.addStretch(1)
        row.addWidget(self.note_text, 20)
        row.addStretch(1)
        nv.addLayout(row)
        self.b_read = button(_("Read the snapshots"), "view-refresh", self.load, parent=note_page)
        self.b_read.setToolTip(_("Reads snapper's list and zypper's history. It needs the administrator "
                                 "password. Nothing changes."))
        nv.addWidget(self.b_read, 0, Qt.AlignmentFlag.AlignHCenter)
        nv.addStretch(2)
        self.list_stack.addWidget(note_page)
        lc.lay.addWidget(self.list_stack, 1)
        # under the list, only with zypper's history: what changed nothing, when it was read, read it again
        self.foot = QWidget(lc)
        fh = QHBoxLayout(self.foot)
        fh.setContentsMargins(10, 4, 8, 6)
        self.empty_box = QCheckBox("", self.foot)
        self.empty_box.setToolTip(_("zypper also writes the commands that changed nothing (a refresh, a "
                                    "simulation, a download only)."))
        self.empty_box.toggled.connect(self._set_show_empty)
        fh.addWidget(self.empty_box)
        self.foot_note = muted("", self.foot)
        self.foot_note.setTextFormat(Qt.TextFormat.PlainText)
        fh.addWidget(self.foot_note, 1)
        self.b_again = button(_("Load the history again"), "view-refresh", self.load, parent=self.foot)
        self.b_again.setToolTip(self._load_tip())
        fh.addWidget(self.b_again)
        lc.lay.addWidget(self.foot)
        self.foot.hide()

        dc = Card(None, self)
        dc.lay.setContentsMargins(16, 14, 16, 14)
        self.card = EntryCard(self, dc)
        dc.lay.addWidget(self.card)
        dc.setMinimumWidth(340)
        self.split = RoomSplitter(Qt.Orientation.Horizontal, self)
        self.split.addWidget(lc)
        self.split.addWidget(dc)
        self.split.setStretchFactor(0, 1)
        self.split.setStretchFactor(1, 0)
        self.split.setChildrenCollapsible(False)
        self.split.splitterMoved.connect(lambda *_a: setattr(self, "_split_moved", True))
        lay.addWidget(self.split, 1)

        # a change kept while the page is open shows at once
        self.watcher = QFileSystemWatcher(self)
        self.watcher.directoryChanged.connect(lambda _p: self._ops_timer.start())
        self._ops_timer = QTimer(self)
        self._ops_timer.setSingleShot(True)
        self._ops_timer.setInterval(400)
        self._ops_timer.timeout.connect(lambda: self._load_ops(force=True))

    # ------------------------------------------------ header
    def header_filters(self):
        snaps = snapper.has_root_config()
        if not snaps and self.filter == "snapshots":
            self.set_filter("all")
        return [self.pills[k] for k in self.FILTERS if k != "snapshots" or snaps]

    def header_actions(self):
        self._show_actions()
        return [self.actions]

    def _show_actions(self):
        snaps = self.filter == "snapshots"
        self.switch_box.setVisible(not snaps)
        can = snaps and snapper.has_root_config()
        self.b_take.setVisible(can)
        self.b_limits.setVisible(can)
        self.actions.updateGeometry()

    @staticmethod
    def _load_tip():
        text = _("Reads what zypper changed (/var/log/zypp/history). It needs the administrator password. "
                 "Nothing changes.")
        if snapper.snapper_installed():
            text += " " + _("The list of snapshots is read at the same time.")
        return text

    # ------------------------------------------------ Zypp Desk's changes (no password)
    def activated(self):
        self.loaded = True
        self._load_ops()

    def reload(self):
        self._load_ops(force=True)

    def _ops_folder_stamp(self):
        f = operations.folder()
        try:
            st = os.stat(f)
            return (str(f), st.st_mtime_ns, st.st_nlink)
        except OSError:
            return (str(f), None, None)

    def _load_ops(self, force=False):
        stamp = self._ops_folder_stamp()
        folder = stamp[0]
        if stamp[1] is not None and folder not in self.watcher.directories():
            for d in self.watcher.directories():
                self.watcher.removePath(d)  # another computer: its own folder
            self.watcher.addPath(folder)
        if self._ops_loading or (not force and stamp == self._ops_stamp):
            return
        self._ops_loading = True
        run_async(operations.load_all, on_done=lambda ops, err, st=stamp: self._ops_loaded(ops, err, st))

    def _ops_loaded(self, ops, err, stamp):
        self._ops_loading = False
        self._ops_stamp = stamp
        self.ops = [o for o in (ops or []) if isinstance(o.get("time"), (int, float))]
        self._match()
        self._fill()

    def _match(self):
        self.op_txs = match_operations(self.ops, self.txs) if self.txs else {}

    # ------------------------------------------------ zypper's history and the snapshots (the password)
    def _switched(self, on):
        if on and not self.hist_loaded and not self.reading:
            self.load()
        self._fill()

    def load(self):
        if self.reading:
            return
        hist = Step("history", [], capture=True)
        steps = [hist]
        snap = None
        if snapper.snapper_installed():
            snap = Step("snapper-list", [], capture=True, cond="always", lang="C")
            steps.append(snap)
        self.reading = True
        self._reading_shown()
        if self.ctx.run(steps, _("Read the history"), on_done=lambda ok: self._read(hist, snap)) is False:
            self.reading = False  # something else runs: nothing was started
            self._reading_shown()
            self._not_read(_("Zypp Desk is busy with something else: try again when it has finished."))

    def _reading_shown(self):
        self.b_read.setEnabled(not self.reading)
        self.b_again.setEnabled(not self.reading)
        if self.reading:
            self.foot_note.setText(_("Reading zypper's history…"))
        self._fill()

    def _not_read(self, msg):
        """It could not be read: the switch goes back off, and the bottom of the list (or the place of the
        snapshots) says why."""
        if not self.hist_loaded and self.switch.isChecked():
            self.switch.blockSignals(True)
            self.switch.setChecked(False)
            self.switch.blockSignals(False)
        self._read_error = msg
        self._fill()

    def _read(self, hist, snap):
        self.reading = False
        self.b_read.setEnabled(True)
        self.b_again.setEnabled(True)
        if hist.code != 0:
            if hist.code in PKEXEC_CANCELLED or hist.state == "skipped":
                msg = _("The password was not given, so the history was not read.")
            else:
                msg = _("The history could not be read (exit code {code}): look at the terminal.").format(
                    code=hist.code)
            self._not_read(msg)
            return
        snap_text = None
        if snap is None:
            self.snap_state, self.snap_error = "absent", ""
        elif snap.code == 0:
            self.snap_state, self.snap_error = "ok", ""
            snap_text = snap.output
        else:
            out = snap.output.strip()
            # snapper is there, but / has no snapper configuration (not Btrfs): no snapshots at all
            if "does not exist" in out or "Unknown config" in out or "not installed" in out:
                self.snap_state = "none"
            else:
                self.snap_state = "failed"
            self.snap_error = out.splitlines()[-1] if out else ""
        self.reading = True
        run_async(read_all, hist.output, snap_text, on_done=self._parsed)

    def _parsed(self, result, err):
        self.reading = False
        if err:
            self._not_read(_("The history could not be read: {error}").format(error=err))
            return
        txs, info, snap_err, *place = result
        if self.snap_state in ("ok", "unknown") and info is None and snap_err:
            self.snap_state, self.snap_error = "failed", snap_err
        elif self.snap_state == "unknown" and info is not None:
            self.snap_state = "ok"
        self.txs = txs
        self.info = info
        self.kernel_place = place[0] if place else "inside"
        self.oldest = snapper.oldest_pre_epoch(info)
        self.desc = [describe(tx) for tx in txs]
        self.hist_loaded = True
        self.hist_time = datetime.now()
        self._read_error = ""
        self._match()
        self._update_banner()
        self._fill()

    # ------------------------------------------------ the rows
    def _op_entry(self, op):
        when = datetime.fromtimestamp(op["time"])
        e = Entry("op", ("op", op.get("id")), when, op_title(op), op_line(op))
        e.op = op
        up, new, gone = op_counts(op)
        e.cats = {k for k, n in (("update", up), ("install", new), ("remove", gone)) if n}
        e.dot = outcome_color(op.get("outcome"))
        if op.get("undone_by"):
            e.right = _("undone")
        else:
            e.right, e.link = _("Undo…"), True
        txs = self.op_txs.get(op.get("id")) or []
        pres = [t for t in txs if t.pre]
        if pres:
            e.pre = pres[0].pre
            e.post = pres[-1].post if pres[-1].post else None
        e.search = " ".join([e.title, e.line, *op_names(op), *(op.get("commands") or [])]).lower()
        return e

    def _tx_entry(self, i):
        tx = self.txs[i]
        title, line, _kind = self.desc[i]
        e = Entry("tx", ("tx", tx.start, tx.cmdline, len(tx.changes)), tx.start, title, line)
        e.tx = tx
        counts = tx.counts()
        if counts.keys() & {"update", "downgrade", "reinstall"}:
            e.cats.add("update")
        if "install" in counts:
            e.cats.add("install")
        if "remove" in counts:
            e.cats.add("remove")
        e.dot, e.hollow = GREY, True
        e.right = via_word(tx.via)
        e.search = " ".join((title, line, tx.search_text())).lower()
        return e

    def _snap_entries(self):
        info = self.info
        if info is None:
            return []
        by_pre = {t.pre: (i, t) for i, t in enumerate(self.txs) if t.pre}
        op_of = {}
        for op in self.ops:
            for t in self.op_txs.get(op.get("id")) or []:
                if t.pre:
                    op_of[t.pre] = op
        out = []
        paired = set()
        for pre, post in info.pairs:
            paired.add(pre.number)
            if post is not None:
                paired.add(post.number)
            i, tx = by_pre.get(pre.number, (None, None))
            op = op_of.get(pre.number)
            title = op_title(op) if op else (self.desc[i][0] if tx is not None else _("Before and after a change"))
            nums = f"#{pre.number} → #{post.number}" if post else f"#{pre.number} → ?"
            # the numbers are at the right; snapper's own words for a pair ("zypp(zypper)") say nothing to a person
            desc = pre.description if not pre.description.startswith("zypp(") else ""
            line = desc or snapshot_kind_text(pre)
            when = snapshot_datetime(pre) or datetime.fromtimestamp(0)
            e = Entry("snap", ("snap", pre.number), when, title, line)
            e.snap, e.pre, e.post, e.tx = pre, pre.number, post.number if post else None, tx
            e.dot = BLUE if post else ORANGE
            e.right, e.right_color = nums, BLUE
            e.search = " ".join((title, line, tx.search_text() if tx is not None else "")).lower()
            out.append(e)
        for s in info.snapshots:
            if s.number == 0 or s.number in paired or s.type != "single":
                continue
            own = s.description if s.description not in ("", "timeline") else ""
            title = own or _("Snapshot #{n}").format(n=s.number)
            line = snapshot_kind_text(s)
            when = snapshot_datetime(s) or datetime.fromtimestamp(0)
            e = Entry("snap", ("snap", s.number), when, title, line)
            e.snap, e.pre = s, s.number
            e.dot = GREEN if s.active else BLUE
            e.right, e.right_color = f"#{s.number}", BLUE
            e.search = " ".join((title, line)).lower()
            out.append(e)
        return out

    def _build(self):
        """The rows the pill, the switch and the boxes ask for, newest first."""
        if self.filter == "snapshots":
            rows = self._snap_entries()
        else:
            rows = [self._op_entry(op) for op in self.ops]
            if self.switch.isChecked() and self.hist_loaded:
                shown = {id(t) for ts in self.op_txs.values() for t in ts}
                rows += [self._tx_entry(i) for i, t in enumerate(self.txs)
                         if id(t) not in shown and (self._show_empty or not t.empty)]
            if self.filter != "all":
                rows = [e for e in rows if self.filter in e.cats]
        t = self._filter_text.strip().lower()
        if t:
            rows = [e for e in rows if t in e.search]
        rows.sort(key=lambda e: e.when, reverse=True)
        return rows

    def set_filter(self, key):
        if key not in self.pills:
            return
        self.filter = key
        if not self.pills[key].isChecked():
            self.pills[key].setChecked(True)
        self._show_actions()
        self._fill()

    def _set_filter_text(self, text):
        self._filter_text = text
        self._fill()

    def _set_show_empty(self, on):
        self._show_empty = on
        self._fill()

    def _fill(self):
        if not hasattr(self, "card"):
            return
        current = self.card.entry
        cur_key = current.key if current else None
        self.entries = self._build()
        self.list.clear()
        today = date.today()
        last_day, select = None, None
        for i, e in enumerate(self.entries):
            d = e.when.date()
            if d != last_day:
                hdr = QListWidgetItem(day_label(d, today))  # (the text: read by screen readers)
                hdr.setData(ROW_ROLE, day_label(d, today))
                hdr.setFlags(Qt.ItemFlag.NoItemFlags)
                self.list.addItem(hdr)
                last_day = d
            it = QListWidgetItem(e.title)  # typing on the list finds a row
            it.setData(ROW_ROLE, i)
            it.setToolTip(f"{e.title}\n{e.line}")
            it.setData(Qt.ItemDataRole.AccessibleTextRole, ", ".join(x for x in (e.title, e.line) if x))
            it.setData(Qt.ItemDataRole.AccessibleDescriptionRole, self.spoken_state(e))
            self.list.addItem(it)
            if select is None and (cur_key is None or e.key == cur_key):
                select = it
        self._fill_foot()
        if not self._note_if_empty():
            self.list_stack.setCurrentIndex(0)
        if select is None:
            select = next((self.list.item(r) for r in range(self.list.count())
                           if isinstance(self.list.item(r).data(ROW_ROLE), int)), None)
        if select is not None:
            self.list.setCurrentItem(select)
            self.list.scrollToItem(select)
        else:
            self.card.show_entry(None)

    @staticmethod
    def spoken_state(e):
        """What a screen reader says of a row after its title: when, how it went and what is at its right, in words
        (the row shows them as a coloured dot, "undone", who made it or the numbers of the snapshots)."""
        said = [when_text(e.when)]
        if e.kind == "op":
            said.append(outcome_text(e.op.get("outcome")))
            if e.op.get("undone_by"):
                said.append(_("undone"))
        elif e.kind == "tx":
            said.append(_("made with {who}").format(who=e.right))
        elif e.kind == "snap" and e.snap is not None:
            if e.post is not None:
                said.append(_("snapshots {before} and {after}").format(before=f"#{e.pre}", after=f"#{e.post}"))
            elif e.right.endswith("?"):
                said.append(_("snapshot {n}, without the one after").format(n=f"#{e.pre}"))
            else:
                said.append(_("snapshot {n}").format(n=f"#{e.snap.number}"))
        return ", ".join(x for x in said if x)

    def _note_if_empty(self):
        """In the place of the list when it shows nothing: why, and for the snapshots not read yet, the button
        that reads them. True when the note shows."""
        snaps = self.filter == "snapshots"
        self.b_read.setVisible(False)
        if snaps and not self.hist_loaded:
            self.note_icon.setPixmap(icon("camera-photo", "view-history").pixmap(48, 48))
            self.note_title.setText(_("The snapshots need the administrator password"))
            text = _("snapper's list can only be read by root. Nothing is read until you ask; zypper's "
                     "history is read at the same time.")
            err = getattr(self, "_read_error", "")
            self.note_text.setText(text + ("\n\n" + err if err else ""))
            self.b_read.setVisible(True)
            self.b_read.setText(_("Reading…") if self.reading else _("Read the snapshots"))
        elif self.entries:
            return False
        else:
            self.note_icon.setPixmap(icon("view-history").pixmap(48, 48))
            self.note_title.setText("")
            if self._filter_text.strip():
                text = _("Nothing matches the filter.")
            elif snaps:
                text = (self.snapshot_note(None) if self.snap_state != "ok"
                        else _("snapper has no snapshots of the system yet."))
            elif self.filter != "all":
                text = _("No change of this kind yet.")
            elif self.switch.isChecked() and self.hist_loaded:
                text = _("zypper has not written anything in its history yet.")
            else:
                text = _("Nothing yet: changes made with Zypp Desk will show here.")
            self.note_text.setText(text)
        self.note_title.setVisible(bool(self.note_title.text()))
        self.list_stack.setCurrentIndex(1)
        return True

    def _fill_foot(self):
        zypper = self.hist_loaded and (self.switch.isChecked() or self.filter == "snapshots")
        err = getattr(self, "_read_error", "")
        n_empty = sum(1 for tx in self.txs if tx.empty) if zypper and self.filter != "snapshots" else 0
        self.empty_box.setText(ngettext("Also show the command that changed nothing ({n})",
                                        "Also show the commands that changed nothing ({n})", n_empty).format(
            n=n_empty))
        self.empty_box.setVisible(n_empty > 0)
        if self.reading:
            self.foot_note.setText(_("Reading zypper's history…"))
        elif err and self.filter != "snapshots":
            self.foot_note.setText(err)
        elif zypper and self.hist_time is not None:
            self.foot_note.setText(_("zypper's history, read {when}").format(
                when=when_text(self.hist_time, inside=True)))
        else:
            self.foot_note.setText("")
        self.b_again.setVisible(zypper)
        self.foot.setVisible(zypper or self.reading or bool(err and self.filter != "snapshots"))

    def _show(self, item):
        v = item.data(ROW_ROLE) if item else None
        if isinstance(v, int) and 0 <= v < len(self.entries):
            self.card.show_entry(self.entries[v])

    def current(self):
        return self.card.entry

    # ------------------------------------------------ the link "Undo…" of a row
    def eventFilter(self, obj, ev):
        if obj is self.list.viewport():
            t = ev.type()
            if t in (QEvent.Type.MouseMove, QEvent.Type.MouseButtonRelease, QEvent.Type.Leave):
                hit = None
                if t != QEvent.Type.Leave:
                    pos = ev.position().toPoint()
                    idx = self.list.indexAt(pos)
                    v = idx.data(ROW_ROLE) if idx.isValid() else None
                    if isinstance(v, int) and 0 <= v < len(self.entries) and self.entries[v].link:
                        rect = self.list.itemDelegate().link_rect(self.list.visualRect(idx), self.entries[v],
                                                                  self.list.font())
                        if rect.contains(pos):
                            hit = v
                if hit != self.hover_link:
                    self.hover_link = hit
                    self.list.viewport().setCursor(Qt.CursorShape.PointingHandCursor if hit is not None
                                                   else Qt.CursorShape.ArrowCursor)
                    self.list.viewport().update()
                if t == QEvent.Type.MouseButtonRelease and hit is not None and \
                        ev.button() == Qt.MouseButton.LeftButton:
                    self.undo_operation(self.entries[hit].op)
                    return True
        return super().eventFilter(obj, ev)

    # ------------------------------------------------ a change made with Zypp Desk
    def show_operation(self):
        e = self.card.entry
        if e is not None and e.op is not None:
            from .operations import OperationsDialog
            OperationsDialog.open(self.ctx, self, select=e.op.get("id"))

    def undo_operation(self, op=None):
        if not isinstance(op, dict):
            e = self.card.entry
            op = e.op if e is not None else None
        if op is None or op.get("undone_by"):
            return
        from .operations import undo
        undo(self.ctx, op, self)

    def show_snapshots_of(self, e):
        """From a change made with Zypp Desk to its snapshots."""
        if e is None or not e.pre:
            return
        key = ("snap", e.pre)
        self.set_filter("snapshots")
        for r in range(self.list.count()):
            v = self.list.item(r).data(ROW_ROLE)
            if isinstance(v, int) and self.entries[v].key == key:
                self.list.setCurrentRow(r)
                self.list.scrollToItem(self.list.item(r))
                break

    # ------------------------------------------------ snapshots: the notes of a change
    def snapshot_note(self, tx):
        """A short grey line about a change's snapshots ('' when there are some); tx None: about this computer."""
        if self.snap_state in ("absent", "none"):
            return _("This computer does not take snapshots: they need Btrfs and snapper.")
        if self.snap_state == "failed":
            msg = _("The list of snapshots could not be read, so the snapshots of this change are not shown.")
            return msg + (f" ({self.snap_error})" if self.snap_error else "")
        if tx is None:
            return ""
        if tx.pre and not tx.post:
            return _("This change did not finish: there is no snapshot from after it, so it cannot be compared "
                     "or undone from here.")
        if tx.pre:
            return ""
        if not tx.changes:
            return _("No snapshot: zypper only takes snapshots when packages change.")
        if self.oldest is not None and snapper.tx_epoch(tx) < self.oldest:
            return _("Its snapshots have already been deleted: snapper keeps only the most recent ones.")
        return _("No snapshot was taken for this change.")

    # ------------------------------------------------ snapshots: compare, undo, keep
    def _pair(self):
        """(pre, post, title, line, when, names of its packages) of the chosen row, when it has both snapshots."""
        e = self.card.entry
        if e is None or not (e.pre and e.post):
            return None
        tx = e.tx
        names = sorted({c.name for c in tx.changes if c.kind != "remove"}) if tx is not None else []
        return e.pre, e.post, e.title, e.line, e.when, names

    def compare(self):
        pair = self._pair()
        if not pair:
            return
        pre, post = pair[0], pair[1]
        st = Step("snapper-status", [str(pre), str(post)], capture=True, lang="C")
        self.ctx.run([st], _("Compare snapshots #{pre} and #{post}").format(pre=pre, post=post),
                     on_done=lambda ok: self._compared(st, pre, post))

    def _compared(self, st, pre, post):
        if st.code != 0:
            self._compare_failed(st)
            return
        FilesDialog(self, pre, post, snapper.parse_status(st.output)).exec()

    def _compare_failed(self, st):
        if st.code not in PKEXEC_CANCELLED and st.state != "skipped":
            tail = "\n".join(st.output.strip().splitlines()[-6:])
            error_box(self, _("Compare the files"),
                      _("snapper could not compare the snapshots (exit code {code}).").format(code=st.code)
                      + ("\n\n" + tail if tail else ""))

    def undo_dialog(self, pair, folders=None, outside=None):
        """folders: what the snapshots of / do not hold (snapper.outside_root()); outside: {package: [folders]}
        of this change's programs with files there (snapper.outside_snapshots)."""
        pre, post, title, line, when, _names = pair
        folders = snapper.outside_root() if folders is None else folders
        outside = outside or {}
        paragraphs = [_("snapper puts the system files back as they were before this change, in snapshot #{pre}. "
                        "The programs of this change go back to their old versions; other changes made later to "
                        "the same files are lost.").format(pre=pre)]
        not_home = [f for f in folders if f != "/home"]
        if not_home:
            paragraphs.append(ngettext(
                "Not everything goes back: {folders} is not in the snapshots, so what this change wrote there "
                "stays as it is now.",
                "Not everything goes back: {folders} are not in the snapshots, so what this change wrote there "
                "stays as it is now.", len(not_home)).format(folders=join_names(not_home)))
        if outside:
            names = list(outside)
            shown = ", ".join(f"{n} ({', '.join(outside[n])})" for n in names[:10])
            if len(names) > 10:
                shown += " " + ngettext("and {n} more", "and {n} more", len(names) - 10).format(n=len(names) - 10)
            paragraphs.append(ngettext(
                "This program of the change is installed there, so it keeps its new files while rpm will say "
                "that the old version is installed: {list}. Reinstall it afterwards, so that its files match.",
                "These programs of the change are installed there, so they keep their new files while rpm will "
                "say that the old versions are installed: {list}. Reinstall them afterwards, so that their files "
                "match.", len(names)).format(list=shown))
        paragraphs.append(_("Your own files in /home are not touched. Restarting the computer afterwards is "
                            "recommended."))
        return ConfirmDialog(
            self, _("Undo this change"), _("Undo “{title}”?").format(title=title), paragraphs,
            Step("snapper-undo", [str(pre), str(post)]).display(), _("Undo the change"),
            subtitle=f"{when_text(when)} · {line}", icon_name="edit-undo")

    def undo(self):
        pair = self._pair()
        if not pair:
            return
        # first, as the user: which programs of this change live in folders the snapshots do not hold (rpm -q)
        entry = self.card.entry
        b = self.card.b_snap_undo
        was = b.isEnabled()
        b.setEnabled(False)
        run_async(undo_facts, pair[5], on_done=lambda res, err: self._undo_ask(entry, pair, was, res, err))

    def _undo_ask(self, entry, pair, was, res, err):
        if self.card.entry is None or self.card.entry.key != entry.key:
            return  # another row was chosen meanwhile (and its card set the button)
        self.card.b_snap_undo.setEnabled(was)
        folders, outside, place = res if err is None and res else (None, {}, "unknown")
        if place == "inside":
            self._undo_question(pair, folders, outside)
        elif entry.tx is not None and entry.tx.changes:
            self._undo_known(pair, folders, outside, place, kernels_of(entry.tx))
        else:  # a pair without its line in zypper's history: snapper says whether it touched a kernel
            st = Step("snapper-status", [str(pair[0]), str(pair[1])], capture=True, lang="C")
            self.ctx.run([st], _("Compare snapshots #{pre} and #{post}").format(pre=pair[0], post=pair[1]),
                         on_done=lambda ok: self._undo_compared(st, pair, folders, outside, place))

    def _undo_compared(self, st, pair, folders, outside, place):
        if st.code != 0:
            self._compare_failed(st)
            return
        self._undo_known(pair, folders, outside, place, snapper.kernels_in_status(snapper.parse_status(st.output)))

    def _undo_known(self, pair, folders, outside, place, kernels):
        if kernels:
            self.no_undo_dialog(pair, place, kernels).exec()
        else:
            self._undo_question(pair, folders, outside)

    def no_undo_dialog(self, pair, place, kernels):
        """Why a change with a kernel cannot be undone file by file when the snapshots do not hold the kernel the
        computer starts, and what works. place: snapper.kernel_place() (not "inside"); kernels: packages or versions."""
        from .. import question
        pre, _post, title, line, when, _names = pair
        first = _("This change brought or removed a kernel, or modules for it: {names}.").format(names=join_names(kernels))
        if place == "unknown":
            why = _("Zypp Desk could not find out whether the snapshots of this computer hold the kernel it starts with. "
                    "If they do not, the kernel and its files would no longer match, and the computer could start without "
                    "Wi-Fi, sound or graphics, or not start at all.")
        else:
            why = _("This computer starts its kernel from the boot partition, and the snapshots do not hold that "
                    "partition. If only the files of the system went back, the two would no longer match, and the "
                    "computer could start without Wi-Fi, sound or graphics, or not start at all.")
        if place == "apart":
            how = [_("Snapshots cannot help here, because /boot is a partition of its own. If this change was made with "
                     "Zypp Desk, use “Undo…” in its own row of the list: zypper also puts the boot partition right.")]
        else:
            how = [_("What does work is to start from the snapshot and keep it: restart the computer and choose snapshot "
                     "#{pre} in the boot menu. Once it has started, “Keep snapshot #{pre}…” will appear here, in "
                     "History.").format(pre=pre),
                   _("The whole system goes back to how it was then, also what was changed later. Your own files in /home "
                     "are not touched.")]
        return question.Question(
            self, _("“{title}” cannot be undone from here").format(title=title), window_title=_("Undo this change"),
            icon_name="edit-undo", lead=f"{when_text(when)} · {line}",
            extra=[question.label(text) for text in (first + " " + why, *how)], password=False,
            buttons=[("no", _("Close"), False)], help_topic="system")

    def _undo_question(self, pair, folders, outside):
        if self.undo_dialog(pair, folders, outside).exec() != QDialog.DialogCode.Accepted:
            return
        pre, post = pair[0], pair[1]
        st = Step("snapper-undo", [str(pre), str(post)])
        self.ctx.run([st], _("Undo the change #{pre}..#{post}").format(pre=pre, post=post),
                     on_done=lambda ok: self._undone(st))

    def _undone(self, st):
        if st.code == 0:
            info_box(self, _("Undo this change"),
                     _("The files are back as they were before the change. Restart the computer so that every "
                       "program uses them."))

    def _update_banner(self):
        state = snapper.boot_state(self.info) if self.snap_state == "ok" else None
        if not state:
            self.banner.hide()
            return
        kind, active, _default = state
        when = snapshot_when(active)
        if kind == "old":
            self.banner_title.setText(_("You are using snapshot #{n}, taken {when}").format(n=active.number,
                                                                                           when=when))
            self.banner_text.setText(_("The computer was started from an older snapshot chosen in the boot menu. "
                                       "If everything works as it should, keep it; if not, just restart and the "
                                       "computer starts as usual."))
            self.b_keep.setText(_("Keep snapshot #{n}…").format(n=active.number))
            self.b_keep.setToolTip(_("Asks first, then makes snapshot #{n} the one the computer starts from (snapper "
                                     "rollback). Restart afterwards.").format(n=active.number) + "\n"
                                   + Step("snapper-rollback", []).display())
            self.b_keep.show()
        else:
            self.banner_title.setText(_("Snapshot #{n} will be used from the next start").format(n=active.number))
            self.banner_text.setText(_("snapper has made it the default. Restart the computer to finish."))
            self.b_keep.hide()
        self.banner.show()

    def rollback_dialog(self, active):
        return ConfirmDialog(
            self, _("Keep this snapshot"), _("Keep snapshot #{n}?").format(n=active.number),
            [_("The computer was started from snapshot #{n}, taken {when}, chosen in the boot menu.").format(
                n=active.number, when=snapshot_when(active)),
             _("snapper rollback makes it the one the computer starts from next time: it makes a writable copy of "
               "it and sets it as the default. The newer state is kept as a snapshot, so you can go back to it. "
               "Restart the computer afterwards.")],
            Step("snapper-rollback", []).display(), _("Keep this one"))

    def keep_snapshot(self):
        state = snapper.boot_state(self.info)
        if not state or state[0] != "old":
            return
        active = state[1]
        if self.rollback_dialog(active).exec() != QDialog.DialogCode.Accepted:
            return
        st = Step("snapper-rollback", [])
        self.ctx.run([st], _("Keep snapshot #{n}").format(n=active.number), on_done=lambda ok: self._kept(st))

    def _kept(self, st):
        if st.code != 0:
            return
        info_box(self, _("Keep this snapshot"), _("Done. Restart the computer to start from it."))
        self.load()  # the band now says a restart is still to come

    # ------------------------------------------------ a snapshot by hand
    def take_snapshot(self):
        desc = SnapshotDialog(self).exec()
        if not desc:
            return
        st = Step("snapper-create", [desc])
        self.ctx.run([st], _("Take a snapshot"), on_done=lambda ok: self._snapshot_taken(st))

    def _snapshot_taken(self, st):
        if st.code != 0:
            return  # the terminal says why (or the password was not given)
        n = snapper.created_number(st.output)
        done = (_("Snapshot #{n} has been taken.").format(n=n) if n is not None
                else _("The snapshot has been taken."))
        info_box(self, _("Take a snapshot"), done + " " + _("snapper will not delete it by itself."))
        if self.hist_loaded:
            self.load()  # the list of snapshots again (the password is still remembered)

    # ------------------------------------------------ how many snapshots are kept
    def snapshot_limits(self):
        cfg = Step("snapper-get-config", [], capture=True, lang="C")
        lst = Step("snapper-list", ["--used-space"], capture=True, lang="C")
        self.ctx.run([cfg, lst], _("Read how many snapshots are kept"),
                     on_done=lambda ok: self._limits_read(cfg, lst))

    def _limits_read(self, cfg, lst):
        title = _("How many snapshots are kept")
        if cfg.code != 0:
            if cfg.code not in PKEXEC_CANCELLED and cfg.state != "skipped":
                tail = "\n".join(cfg.output.strip().splitlines()[-6:])
                error_box(self, title, _("snapper could not read its settings (exit code {code}).").format(
                    code=cfg.code) + ("\n\n" + tail if tail else ""))
            return
        try:
            conf = snapper.parse_config(cfg.output)
        except ValueError:
            error_box(self, title, _("snapper's settings could not be read."))
            return
        count = used = None
        if lst.code == 0:  # without the list the question only leaves out how many there are
            try:
                count, used = snapper.tally(snapper.parse_snapper_list(lst.output))
            except (ValueError, TypeError, AttributeError):
                count = used = None
        settings = LimitsDialog(self, conf, count, used).exec()
        if not settings:
            return
        st = Step("snapper-set-config", settings)
        self.ctx.run([st], _("Change how many snapshots are kept"), on_done=lambda ok: self._limits_saved(st))

    def _limits_saved(self, st):
        if st.code == 0:
            info_box(self, _("How many snapshots are kept"),
                     _("Saved. snapper applies the new numbers at its next cleanup, once a day."))

    # ------------------------------------------------ the width of the card
    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        if not self._split_moved:
            m = self.layout().contentsMargins()
            total = max(0, self.width() - m.left() - m.right() - self.split.handleWidth())
            card = max(340, min(480, int(total * 0.36)))
            self.split.setSizes([max(200, total - card), card])


