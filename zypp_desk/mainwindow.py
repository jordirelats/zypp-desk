# SPDX-License-Identifier: GPL-3.0-or-later
"""The main window: sidebar, page header, pages, terminal panel and the queue bar."""

import os
import re
import shutil
import time

import shiboken6
from pathlib import Path

from PySide6.QtCore import QLocale, QSize, Qt, QTimer
from PySide6.QtGui import QIcon, QKeySequence, QShortcut
from PySide6.QtWidgets import (QApplication, QCheckBox, QDialog, QFrame, QHBoxLayout, QLabel, QListWidget,
                               QListWidgetItem, QMainWindow, QMessageBox, QPushButton, QScrollArea, QSizePolicy, QSplitter,
                               QStackedWidget, QToolButton, QVBoxLayout, QWidget)

from . import (APP_NAME, VERSION, appicons, backend, finished, host, operations, pkagent, protect, question,
               repostate, websources)
from .i18n import _, ngettext, pgettext
from .pages.apps import AppsPage
from .pages.flatpak import FlatpakPage
from .pages.keys import KeysPage
from .pages.packages import PackagesPage
from .pages.repos import ReposPage
from .pages import remote as remotepage
from .pages.home import HomePage
from .pages.help import AboutPage, HelpPage
from .pages.history import HistoryPage
from .pages.drivers import DriversPage
from .pages.expert import ExpertPage
from .pages.locales import LocalesPage
from .pages.scripts import ScriptsPage
from .pages.locks import LocksPage
from .pages.system import MaintenancePage, ServicesPage, SettingsPage
from .pages.updates import UpdatesPage
from .pages.websources import WebSourcesPage
from .pages.workstrip import WorkStrip
from .runner import Runner, helper_path, helper_version
from .settings import Settings
from .simulation import SimulationDialog, merge_results, parse_dry_run, summary_lines, why_not_simulated
from .tasks import run_async
from .terminal import TerminalPanel
from .style import ORANGE
from .txqueue import (PKG_KINDS, REVIEW_GROUP_FROM, Action, Needs, TxQueue, describe_actions, grouped,
                      installed_names, is_file_target, pkg_ident, quoted, repo_info, repo_name, step_actions)
from .ui import FlowLayout, button, error_box, icon, info_box, mono, muted

SIDEBAR = [
    (None, ["home", "apps", "packages", "updates", "flatpak"]),
    (_("Sources"), ["repos", "keys", "services", "websources", "scripts"]),
    (_("System"), ["locks", "locales", "history", "maintenance", "drivers", "settings", "expert"]),
]
# Help and About are small buttons under the list (and F1 opens Help): with them in the list, it did not fit a
# window lower than ~850 px, and Help was hidden below the fold
SIDEBAR_FOOT = ["help", "about"]
# the heights of a row and of a group's header, from roomy to tight: the first that lets every row be seen
ROW_HEIGHTS = ((38, 32), (36, 30), (34, 28), (32, 26), (30, 24))
FOOT_STYLE = ("QToolButton { border: none; border-radius: 8px; padding: 4px 8px; }"
              "QToolButton:hover { background: rgba(39, 174, 96, 0.10); }"
              "QToolButton:checked { background: rgba(39, 174, 96, 0.22); }")
# the queue bar: the commands in a dark box, like a terminal; with an empty queue, what to do in plain grey text
CMD_STYLE = "background: #2a2e32; color: #e6e9ec; border-radius: 4px; padding: 4px 8px;"
HINT_STYLE = "color: palette(placeholder-text); padding: 4px 0px;"


def version_on_disk():
    """The VERSION of the Zypp Desk files on disk now (updating the package replaces them), or None."""
    try:
        text = Path(__file__).with_name("__init__.py").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    m = re.search(r'^VERSION\s*=\s*"([^"]+)"', text, re.M)
    return m[1] if m else None


def and_list(names):
    """'a', 'a and b', 'a, b and c'."""
    names = list(names)
    if len(names) < 2:
        return "".join(names)
    return _("{list} and {last}").format(list=", ".join(names[:-1]), last=names[-1])


def number(n):
    """A count in the user's own format: '1.803' in Catalan, '1,803' in English."""
    return QLocale().toString(int(n))


class QueueBar(QFrame):
    """The bar of the queue at the bottom; fit() is called when its width changes (its buttons get shorter labels in
    a narrow window)."""

    fit = None

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        if self.fit:
            self.fit()


class Sidebar(QListWidget):
    """The list of places. Its rows get lower when the window does, so that every place shows without scrolling
    (1100×700, or a 1080p laptop at 125 %); only below that does it scroll."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._heights = None

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        self.fit_rows()

    def fit_rows(self):
        items = [self.item(i) for i in range(self.count())]
        headers = [it for it in items if it.data(Qt.ItemDataRole.UserRole) is None]
        rows = len(items) - len(headers)
        room = self.viewport().height()
        heights = next((rh for rh in ROW_HEIGHTS if rows * rh[0] + len(headers) * rh[1] <= room), ROW_HEIGHTS[-1])
        if heights == self._heights:
            return
        self._heights = heights
        for it in items:
            it.setSizeHint(QSize(0, heights[1] if it.data(Qt.ItemDataRole.UserRole) is None else heights[0]))


class ElidedLabel(QLabel):
    """One line of plain text that shortens itself with "…" to the width the layout gives it, also after the
    window changes size. It asks for its whole text (at most `cap` pixels wide) but can be narrower, so a long
    text never makes the window wider."""

    def __init__(self, parent=None, cap=None):
        super().__init__(parent)
        self._full = ""
        self._cap = cap
        self.setTextFormat(Qt.TextFormat.PlainText)  # names from repositories and files are never markup
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)

    def set_full_text(self, text):
        self._full = text or ""
        self.updateGeometry()
        self._elide()

    def full_text(self):
        return self._full

    def sizeHint(self):
        m = self.contentsMargins()
        w = self.fontMetrics().horizontalAdvance(self._full) + m.left() + m.right() + 2 * self.margin() + 2
        if self._cap:
            w = min(w, self._cap)
        return QSize(w, super().sizeHint().height())

    def minimumSizeHint(self):
        m = self.contentsMargins()
        w = self.fontMetrics().horizontalAdvance("……") + m.left() + m.right() + 2 * self.margin()
        return QSize(min(w, self.sizeHint().width()), super().minimumSizeHint().height())

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        self._elide()

    def _elide(self):
        room = max(0, self.contentsRect().width() - 2 * self.margin())
        shown = self.fontMetrics().elidedText(self._full, Qt.TextElideMode.ElideRight, room)
        if shown != self.text():
            super().setText(shown)


def word_icon(words, catalog=None):
    """The icon of a change in words: the program's own icon when the catalogue has it, else the theme's."""
    pkg = words.get("package")
    found = (catalog or {}).get(pkg) if pkg else None
    if found:
        ic = QIcon(found[1]) if found[0] == "file" else QIcon.fromTheme(found[1])
        if not ic.isNull():
            return ic
    return words["icon"]


def question_items(words, catalog=None):
    """txqueue's changes in words → question.item arguments (icon, title, detail, more)."""
    return [(word_icon(w, catalog), w["title"], w.get("detail") or "", w.get("more")) for w in words]


def _steps_list(nums):
    """'1', or '1, 2 and 3': the steps a change needs."""
    nums = [str(n) for n in nums]
    if len(nums) == 1:
        return _("⤷ Needs step {n}").format(n=nums[0])
    return _("⤷ Needs steps {list} and {last}").format(list=", ".join(nums[:-1]), last=nums[-1])


def _small_button(text):
    b = QPushButton(text)
    b.setAutoDefault(False)  # Enter never takes a change out
    f = b.font()
    f.setPointSizeF(f.pointSizeF() * 0.92)
    b.setFont(f)
    return b


class TakeOutDialog(QDialog):
    """Taking out a change that others in the queue need: says what would fail, and offers
    to take them all out, only this one, or to keep it. "Keep it in the queue" is the default (Enter, Escape)."""

    def __init__(self, parent, action, deps, actions, installed=None):
        super().__init__(parent)
        self.result_key = None
        self.setModal(True)
        k = action.kind
        title = {"key-import": _("Take the key out of the queue?"),
                 "repo-add": _("Take the repository out of the queue?")}.get(k, _("Take this change out of the queue?"))
        self.setWindowTitle(title)
        if k == "key-import":
            repos = [d.opts.get("name") or d.target for d in deps if d.kind == "repo-add"]
            if repos:
                lead = ngettext("Without this key, zypper will not trust the repository {repos}. These changes in "
                                "the queue need it:",
                                "Without this key, zypper will not trust the repositories {repos}. These changes in "
                                "the queue need it:", len(repos)).format(repos=", ".join(quoted(r) for r in repos))
            else:
                lead = _("Without this key, what it signed cannot be checked. These changes in the queue need it:")
        elif k == "repo-add":
            lead = _("Without this repository, these changes in the queue would fail:")
        else:
            lead = _("These changes in the queue need it and would fail without it:")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(20, 18, 20, 14)
        outer.setSpacing(10)
        head = QHBoxLayout()
        head.setSpacing(14)
        pic = QLabel(self)
        pic.setPixmap(icon("dialog-warning").pixmap(40, 40))
        head.addWidget(pic, 0, Qt.AlignmentFlag.AlignTop)
        text = QVBoxLayout()
        text.setSpacing(6)
        t = question.label(title, bold=True)
        tf = t.font()
        tf.setPointSizeF(tf.pointSizeF() * 1.3)
        t.setFont(tf)
        text.addWidget(t)
        text.addWidget(question.label(lead))
        for d in deps:
            text.addWidget(question.label("•  " + d.words(actions, installed)["title"]))
        head.addLayout(text, 1)
        outer.addLayout(head)
        line = QFrame(self)
        line.setFrameShape(QFrame.Shape.HLine)
        line.setFrameShadow(QFrame.Shadow.Sunken)
        outer.addWidget(line)
        total = 1 + len(deps)
        b_all = QPushButton(_("Take both out") if total == 2 else
                            ngettext("Take all {n} out", "Take all {n} out", total).format(n=total))
        b_one = QPushButton({"key-import": _("Take only the key out"),
                             "repo-add": _("Take only the repository out")}.get(k, _("Take only this one out")))
        b_keep = QPushButton(_("Keep it in the queue"))
        b_all.setToolTip(_("Takes it out of the queue, and what needs it too. Nothing has been done yet, so nothing "
                           "is undone."))
        b_one.setToolTip(_("Takes only this one out of the queue. What needs it stays, and may then fail when the "
                           "queue is applied."))
        b_keep.setToolTip(_("Changes nothing: the queue stays as it is."))
        for b in (b_all, b_one):
            b.setAutoDefault(False)
        b_keep.setDefault(True)  # the answer that does no harm (not green: it changes nothing)
        bh = QHBoxLayout()
        bh.addWidget(b_all)
        bh.addStretch(1)
        bh.addWidget(b_one)
        bh.addWidget(b_keep)
        outer.addLayout(bh)
        for b, key in ((b_all, "all"), (b_one, "one"), (b_keep, "keep")):
            b.clicked.connect(lambda _c=False, k_=key: self._press(k_))
        self.buttons = {"all": b_all, "one": b_one, "keep": b_keep}
        self.resize(560, 10)

    def showEvent(self, ev):
        super().showEvent(ev)
        # wrapped lines: as tall as the text needs at this width
        lay = self.layout()
        h = lay.totalHeightForWidth(self.width()) if lay.hasHeightForWidth() else lay.totalSizeHint().height()
        if h > self.height():
            self.resize(self.width(), h)

    def _press(self, key):
        self.result_key = key
        self.accept()

    def exec(self):
        super().exec()
        return self.result_key


class QueueDialog(QDialog):
    """What is in the queue, change by change: numbered in the order they run, each with
    its own button to take it out, nothing selected, and what each change needs from an earlier one. Many changes
    of one kind (installs, updates, removals…) are one row with "Show them" and one button, so that a queue of
    thousands of packages opens at once. Taking out a change that others need asks first
    (TakeOutDialog). Close is the default button: Enter never takes anything out of the queue. "Apply…" closes the
    window and asks the Apply question (apply_requested)."""

    def __init__(self, queue, parent=None, catalog=None):
        super().__init__(parent)
        self.queue = queue
        self.catalog = catalog or {}
        self.apply_requested = False
        # while a row's own question is open, a change of the queue (a download that ends) does not draw the rows
        # again: that would delete the button whose click is still being handled
        self._holding = 0
        self._pending = False
        self.setWindowTitle(_("Review the queue"))
        self.resize(760, 560)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(20, 18, 20, 14)
        outer.setSpacing(10)
        title = question.label(_("What is in the queue"), bold=True)
        tf = title.font()
        tf.setPointSizeF(tf.pointSizeF() * 1.35)
        title.setFont(tf)
        outer.addWidget(title)
        outer.addWidget(question.label(_("Nothing has changed yet. Taking a change out of the queue only leaves it "
                                         "out: it undoes nothing."), muted=True))
        self.scroll = QScrollArea(self)
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        outer.addWidget(self.scroll, 1)
        line = QFrame(self)
        line.setFrameShape(QFrame.Shape.HLine)
        line.setFrameShadow(QFrame.Shadow.Sunken)
        outer.addWidget(line)
        bh = QHBoxLayout()
        b_help = question.help_button(self, "queue")
        self.b_empty = QPushButton(_("Empty the queue"), self)
        self.b_empty.setAutoDefault(False)
        self.b_empty.setToolTip(_("Takes every change out of the queue. Nothing has been done yet, so nothing is "
                                  "undone."))
        self.b_empty.clicked.connect(self.queue.clear)
        self.b_close = QPushButton(_("Close"), self)
        self.b_close.setDefault(True)
        self.b_close.setToolTip(_("Closes this window. The queue stays as it is."))
        self.b_close.clicked.connect(self.reject)
        self.b_apply = QPushButton(_("Apply the queue…"), self)
        self.b_apply.setToolTip(_("Asks first, then makes the changes of the queue (with the administrator "
                                  "password)."))
        self.b_apply.setProperty("primary", True)
        self.b_apply.setAutoDefault(False)
        self.b_apply.clicked.connect(self._apply)
        bh.addWidget(b_help)
        bh.addWidget(self.b_empty)
        bh.addStretch(1)
        bh.addWidget(self.b_close)
        bh.addWidget(self.b_apply)
        outer.addLayout(bh)
        # the rows are drawn again after the click that changed the queue has finished: a row's own button must
        # not be deleted while it is still handling its click
        self._refill = QTimer(self)
        self._refill.setSingleShot(True)
        self._refill.setInterval(0)
        self._refill.timeout.connect(self.fill)
        queue.changed.connect(self._refill.start)
        self._sized = False
        self.fill()

    def showEvent(self, ev):
        super().showEvent(ev)
        if self._sized:
            return
        self._sized = True
        # as tall as the rows, up to most of the screen; then the rows scroll
        scr = (self.screen() or QApplication.primaryScreen()).availableGeometry()
        body = self.scroll.widget()
        want = body.layout().totalHeightForWidth(self.scroll.viewport().width()) if body else 0
        chrome = self.height() - self.scroll.viewport().height()
        self.resize(min(self.width(), scr.width() - 40), max(320, min(int(scr.height() * 0.85), want + chrome + 4)))

    def done(self, r):
        try:
            self.queue.changed.disconnect(self._refill.start)
        except (RuntimeError, TypeError):
            pass
        super().done(r)

    def fill(self):
        if self._holding:
            self._pending = True  # drawn again when the question closes
            return
        acts = self.queue.ordered()
        installed = installed_names(TxQueue.update_candidates(acts))
        rows = grouped(acts, installed=installed, group_from=REVIEW_GROUP_FROM)
        links = Needs(acts)  # what needs what, worked out once for every row
        row_of = {}
        for i, (_words, members) in enumerate(rows, 1):
            for a in members:
                row_of[id(a)] = i
        body = QWidget()
        v = QVBoxLayout(body)
        v.setContentsMargins(0, 0, 4, 0)
        v.setSpacing(10)
        if not acts:
            v.addWidget(question.label(_("The queue is empty."), muted=True))
        for i, (words, members) in enumerate(rows, 1):
            nums = sorted({row_of[id(n)] for a in members for n in links.all_needs(a) if id(n) in row_of} - {i})
            v.addWidget(self._row(i, members, words, nums))
        steps = self.queue.steps()
        if steps:
            cmds = question.commands([s.display() for s in steps])
            cmds.setVisible(False)
            more = question.More(_("▸ Show the exact commands ({n})").format(n=number(len(steps))),
                                 _("▾ Hide the exact commands"), cmds)
            v.addWidget(more)
            v.addWidget(cmds)
        v.addStretch(1)
        self.scroll.setWidget(body)  # the old rows are deleted
        self.b_empty.setEnabled(bool(acts))
        self.b_apply.setEnabled(bool(acts))

    def _row(self, n, members, words, nums):
        f = QFrame()
        f.setObjectName("qrow")
        f.setStyleSheet("QFrame#qrow { background: palette(base); border: 1px solid rgba(127, 140, 141, 0.35); "
                        "border-radius: 10px; }")
        h = QHBoxLayout(f)
        h.setContentsMargins(12, 9, 12, 9)
        h.setSpacing(12)
        num = QLabel(str(n))
        num.setAlignment(Qt.AlignmentFlag.AlignCenter)
        num.setFixedSize(24, 24)
        num.setStyleSheet("background: rgba(127, 140, 141, 0.18); border-radius: 12px; font-weight: 600;")
        h.addWidget(num, 0, Qt.AlignmentFlag.AlignVCenter)
        pic = QLabel()
        ic = word_icon(words, self.catalog)
        pic.setPixmap((ic if isinstance(ic, QIcon) else icon(*ic.split("|"))).pixmap(32, 32))
        pic.setFixedSize(32, 32)
        h.addWidget(pic, 0, Qt.AlignmentFlag.AlignTop)
        tv = QVBoxLayout()
        tv.setSpacing(2)
        tv.addWidget(question.label(words["title"], bold=True))
        if words.get("detail"):
            tv.addWidget(question.label(words["detail"], small=True, muted=True))
        more = words.get("more")
        if more and len(members) > 1:  # the names of a group, under "Show them"
            names = question.label("\n".join(more) if len(more) <= 400 else "\n".join(list(more[:400]) + ["…"]),
                                   small=True, selectable=True, font=mono())
            names.setVisible(False)
            tv.addWidget(question.More(_("▸ Show them ({n})").format(n=number(len(more))), _("▾ Hide them"), names))
            tv.addWidget(names)
        if nums:
            tv.addWidget(question.label(_steps_list(nums), small=True, color=ORANGE))
        h.addLayout(tv, 1)
        b = _small_button(_("✕ Take it out of the queue") if len(members) == 1 else
                          _("✕ Take them out of the queue"))
        b.setToolTip(_("Takes it out of the queue. Nothing has been done yet, so nothing is undone."))
        b.clicked.connect(lambda _c=False, m=members: self.take_out(m))
        h.addWidget(b, 0, Qt.AlignmentFlag.AlignTop)
        return f

    def take_out(self, members):
        """Take a change (or a row's group of changes) out of the queue; when others need it, ask first."""
        members = [members] if isinstance(members, Action) else list(members)
        queued = set(map(id, self.queue.actions))
        members = [a for a in members if id(a) in queued]
        if not members:
            return
        links = self.queue.links()
        mine = set(map(id, members))
        dep_ids = {id(d) for a in members for d in links.needed_by(a) if id(d) not in mine}
        if not dep_ids:
            self.queue.discard_actions(members)
            return
        acts = self.queue.ordered()
        deps = [a for a in acts if id(a) in dep_ids]  # in the order they run
        dlg = TakeOutDialog(self, members[0], deps, acts, installed_names(TxQueue.update_candidates(acts)))
        self._holding += 1
        try:
            choice = dlg.exec()
        finally:
            self._holding -= 1
            dlg.deleteLater()
        if choice == "all":
            self.queue.discard_actions([*members, *deps])
        elif choice == "one":
            self.queue.discard_actions(members)
        if self._pending and not self._holding:
            self._pending = False
            self._refill.start()  # after this click has been handled

    def _apply(self):
        self.apply_requested = True
        self.accept()


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"{APP_NAME} {VERSION}")  # the version in the title bar, so you always know which one runs
        self.resize(1360, 860)
        self.settings = Settings()
        # another computer (02/12/2026): None, "window" (this window is shown on another computer: way 1) or "ssh"
        # (this window looks after another computer: way 2, --remote)
        self.remote_mode = remotepage.mode_of(self)
        self.computer = remotepage.computer_name(self) if self.remote_mode else None
        if self.remote_mode:
            self.setWindowTitle(f"{APP_NAME} {VERSION} — {self.computer} ({_('from afar')})")
        self.queue = TxQueue(self.settings, self)
        self.queue.refused.connect(lambda text: info_box(self, APP_NAME, text))
        self.runner = Runner(self)
        self._on_done = None
        self._starting = False  # inside self.runner.run(): a run that ends at once is answered a moment later
        self._finish_pending = False
        # a run waiting for the list of installed packages before it (read in a thread): dict(steps, meta, stopped)
        self._before = None
        # the installed packages as they are now: a run that changes packages compares with it afterwards
        self._pkgs, self._pkgs_stamp, self._op, self._pkgs_loading = None, None, None, False
        # the lists after a run that are being read (_recorded): a reading started before it is older, and must not
        # take their place nor end the job
        self._recording = 0
        self._told_version = None  # the newer version on disk the window has already told about
        # the job running now (finished.Job): its runs and changes, for the big notice when it ends; it ends when
        # nothing runs nor is about to run for a moment (_job_check)
        self._job, self._notice, self._notifier = None, None, None
        self._job_timer = QTimer(self)
        self._job_timer.setSingleShot(True)
        self._job_timer.setInterval(finished.QUIET_MS)
        self._job_timer.timeout.connect(self._job_check)
        self._q_cmd_hint = None  # the queue bar shows the hint of an empty queue (True) or commands (False)
        self._terminal_used = False
        self._idle_title = None  # the window's title before a run: it says the progress while the run works
        self.icon_catalog = {}

        # ------------------------------------------------ pages
        page_classes = [HomePage, AppsPage, PackagesPage, UpdatesPage, FlatpakPage, ReposPage, KeysPage, ServicesPage,
                        WebSourcesPage, ScriptsPage, LocksPage, LocalesPage, HistoryPage, MaintenancePage,
                        DriversPage, SettingsPage, ExpertPage, HelpPage, AboutPage]
        self.terminal = TerminalPanel(self)
        self.terminal.view.fold = self.settings["fold_repeated_lines"]
        self.pages = {}
        self.stack = QStackedWidget(self)
        self._wrap = {}
        for cls in page_classes:
            p = cls(self)
            self.pages[cls.key] = p
            # each page scrolls on its own when the window is smaller than it (a laptop screen, a big font):
            # the queue bar with Apply must always stay visible
            sa = QScrollArea(self)
            sa.setWidgetResizable(True)
            sa.setFrameShape(QFrame.Shape.NoFrame)
            sa.setWidget(p)
            self._wrap[cls.key] = sa
            self.stack.addWidget(sa)
        # when what is known about the programs from the web changes, the list of updates looks again
        self.pages["websources"].sources_changed.connect(self.pages["updates"]._web_changed)

        # ------------------------------------------------ sidebar
        self.sidebar = Sidebar(self)
        self.sidebar.setIconSize(QSize(22, 22))
        self.sidebar.setFrameShape(QFrame.Shape.NoFrame)
        self.sidebar.setObjectName("sidebar")
        self._rows = {}
        for group, keys in SIDEBAR:
            if group:
                hdr = QListWidgetItem(group)
                hdr.setFlags(Qt.ItemFlag.NoItemFlags)
                hdr.setSizeHint(QSize(0, ROW_HEIGHTS[0][1]))  # fixed heights: the highlight never covers the next row
                f = hdr.font()
                f.setPointSizeF(f.pointSizeF() * 0.9)
                hdr.setFont(f)
                self.sidebar.addItem(hdr)
            for k in keys:
                p = self.pages[k]
                it = QListWidgetItem(icon(p.icon_name, "application-vnd.flatpak.ref", "package-x-generic"), p.title)
                it.setData(Qt.ItemDataRole.UserRole, k)
                it.setSizeHint(QSize(0, ROW_HEIGHTS[0][0]))
                it.setToolTip(p.title)  # a long name (German) is shortened with "…"
                self.sidebar.addItem(it)
                self._rows[k] = it
        # way 2: the pages about files of this computer do not apply to the other one (grey, with the reason)
        self.unavailable = {"websources", "scripts"} if self.remote_mode == "ssh" else set()
        for k in self.unavailable:
            it = self._rows[k]
            it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEnabled & ~Qt.ItemFlag.ItemIsSelectable)
            it.setToolTip(_("Not from afar yet: open the window of {computer} instead (the first way of “Another "
                            "computer…”).").format(computer=self.computer))
        self.sidebar.currentItemChanged.connect(lambda cur, _p: cur and self.go(cur.data(Qt.ItemDataRole.UserRole)))
        # Help and About: small buttons under the list, always in sight
        foot = QHBoxLayout()
        foot.setContentsMargins(2, 0, 2, 0)
        foot.setSpacing(2)
        self.foot = {}
        for k in SIDEBAR_FOOT:
            p = self.pages[k]
            b = QToolButton(self)
            b.setText(p.title)
            b.setIcon(icon(p.icon_name, "help-about", "help-contents"))
            b.setIconSize(QSize(18, 18))
            b.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
            b.setCheckable(True)
            b.setStyleSheet(FOOT_STYLE)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _c=False, key=k: self.go(key))
            foot.addWidget(b)
            self.foot[k] = b
        foot.addStretch(1)
        self.foot["help"].setToolTip(_("Help (F1)"))
        self.foot["about"].setToolTip(_("About Zypp Desk: its version, who made it and its license"))
        line = QFrame(self)
        line.setFrameShape(QFrame.Shape.HLine)
        line.setStyleSheet("color: rgba(127, 140, 141, 0.35);")
        self.status_lbl = muted("", self)
        self.term_toggle = QCheckBox(_("Show the terminal"), self)
        self.term_toggle.setChecked(self.settings["show_terminal"])
        self.term_toggle.toggled.connect(self._toggle_terminal)
        side = QWidget(self)
        side.setFixedWidth(240)
        sv = QVBoxLayout(side)
        sv.setContentsMargins(6, 8, 6, 8)
        sv.setSpacing(4)
        # which computer this window looks after, and the way to another one (pages/remote.py)
        self.switcher = remotepage.Switcher(self, side)
        sv.addWidget(self.switcher)
        sv.addSpacing(2)
        sv.addWidget(self.sidebar, 1)
        sv.addWidget(line)
        sv.addLayout(foot)
        sv.addSpacing(2)
        sv.addWidget(self.status_lbl)
        sv.addWidget(self.term_toggle)

        # ------------------------------------------------ header, terminal, queue bar
        # the page's buttons are one row at the right when there is room; when there is not, they wrap onto a
        # second line (still at the right) instead of making the window wider than asked or shortening the title
        # to "R…" (Repositories, Flatpak and Programs from the web made a 940 px window 1,044–1,261 px wide). The
        # title keeps its whole text (go() sets its minimum), up to a cap; only a very long one gives way ("…")
        self.page_title = ElidedLabel(self)
        f = self.page_title.font()
        f.setBold(True)
        f.setPointSizeF(f.pointSizeF() * 1.35)
        self.page_title.setFont(f)
        self.page_icon = QLabel(self)
        header = QWidget(self)
        header.setObjectName("pageheader")
        header.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.actions_host = QWidget(header)
        self.actions_box = FlowLayout(self.actions_host, right=True)
        hh = QHBoxLayout(header)
        hh.setContentsMargins(14, 8, 10, 8)
        hh.addWidget(self.page_icon)
        hh.addWidget(self.page_title, 1)
        hh.addWidget(self.actions_host)

        self.split = QSplitter(Qt.Orientation.Vertical, self)
        self.split.addWidget(self.stack)
        self.split.addWidget(self.terminal)
        self.split.setStretchFactor(0, 3)
        self.split.setStretchFactor(1, 2)
        self.terminal.hide_requested.connect(lambda: self.term_toggle.setChecked(False))
        self.terminal.setVisible(self.settings["show_terminal"])

        self.q_title = QLabel(_("Queue"), self)
        f = self.q_title.font()
        f.setBold(True)
        self.q_title.setFont(f)
        # a long summary (German, many changes) is shortened with "…" instead of widening the window
        self.q_summary = ElidedLabel(self, cap=300)
        self.q_cmd = ElidedLabel(self)
        self.q_cmd.setFont(mono())
        self.q_cmd.setStyleSheet(CMD_STYLE)
        # the summary gives way first; the command shrinks to a short start (all of it in its tooltip) so that the
        # bar, whose buttons say "the queue", does not make the window wider
        self.q_cmd.setMinimumWidth(110)
        self.q_cmd.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        # every button of the bar says it acts on the queue (the pages have their own Simulate and Clear buttons)
        self.b_review = button(_("Review the queue…"), "view-list-details", self.review_queue)
        self.b_review.setToolTip(_("See every change in the queue, in the order it runs, and take some out."))
        self.b_clear = button(_("Empty the queue"), "edit-clear", self.queue.clear)
        self.b_clear.setToolTip(_("Take every change out of the queue. Nothing on the computer changes."))
        self.b_sim = button(_("Simulate the queue"), "media-playback-start", lambda: self.simulate_queue())
        self.b_sim.setToolTip(_("zypper --dry-run of the queue: what would be installed, updated or removed, without "
                                "changing anything (with the administrator password)."))
        self.b_apply = button(_("Apply the queue…"), "dialog-ok-apply", lambda: self.apply_queue(), primary=True)
        self.b_apply.setToolTip(_("Make the changes in the queue: Zypp Desk asks first, then runs the commands shown "
                                  "on the left."))
        # while something runs: stop it, at once and safely (zypper finishes the package it is on)
        self.b_stop = button(_("Stop now"), "process-stop", self.stop_now)
        self.b_stop.setObjectName("stopnow")
        self.b_stop.setStyleSheet("QPushButton#stopnow { background: #da4453; color: white; font-weight: bold;"
                                  " border: 1px solid #b8303f; border-radius: 6px; padding: 4px 12px; }"
                                  "QPushButton#stopnow:disabled { background: rgba(246,116,0,0.15); color: #a65200;"
                                  " border-color: #f67400; }")
        self.b_stop.setToolTip(_("Stops the command that is running, safely: zypper finishes the package it is "
                                 "installing or removing and does no more. The commands after it do not run. What "
                                 "was already done stays done, and “Undo…” can put the packages back."))
        self.b_stop.hide()
        # in a narrow window (or a language with long words) the labels get short: the bar is titled "Queue" on the
        # left, and each tooltip says the rest. Each button's minimum is its short label, so the window can shrink.
        self._qbar_labels = [(self.b_review, _("Review the queue…"), pgettext("queue bar", "Review…")),
                             (self.b_clear, _("Empty the queue"), pgettext("queue bar", "Empty")),
                             (self.b_sim, _("Simulate the queue"), pgettext("queue bar", "Simulate")),
                             (self.b_apply, _("Apply the queue…"), pgettext("queue bar", "Apply…"))]
        self._qbar_full = {}
        for b, full, short in self._qbar_labels:
            b.setText(short)
            b.setMinimumWidth(b.sizeHint().width())
            b.setText(full)
            self._qbar_full[b] = b.sizeHint().width()
        qbar = QueueBar(self)
        qbar.setObjectName("queuebar")
        self.qbar = qbar
        qbar.fit = self._fit_qbar
        qh = QHBoxLayout(qbar)
        qh.setContentsMargins(10, 6, 10, 6)
        qh.addWidget(self.q_title)
        qh.addWidget(self.q_summary)
        qh.addWidget(self.q_cmd, 1)
        qh.addWidget(self.b_stop)
        for b in (self.b_review, self.b_clear, self.b_sim, self.b_apply):
            qh.addWidget(b)

        right = QWidget(self)
        rv = QVBoxLayout(right)
        rv.setContentsMargins(0, 0, 0, 0)
        rv.setSpacing(0)
        # another computer: which one, always in sight
        self.remote_band = remotepage.RemoteBand(self, right) if self.remote_mode else None
        if self.remote_band is not None:
            rv.addWidget(self.remote_band)
        rv.addWidget(header)
        # while something runs: what it does, its phases and how long, also with the terminal hidden; at the top,
        # with boxes like the routine's on Updates (hidden there while the routine's own boxes show the run)
        self.workstrip = WorkStrip(self.runner, right)
        self.workstrip.progress.connect(self._work_progress)
        rv.addWidget(self.workstrip)
        # after a change that touched packages: what it did, "Show what it did" and "Undo…"
        from .pages.operations import OperationBand
        self.op_band = OperationBand(self, right)
        rv.addWidget(self.op_band)
        rv.addWidget(self.split, 1)
        rv.addWidget(qbar)

        central = QWidget(self)
        ch = QHBoxLayout(central)
        ch.setContentsMargins(0, 0, 0, 0)
        ch.setSpacing(0)
        ch.addWidget(side)
        ch.addWidget(right, 1)
        self.setCentralWidget(central)

        # ------------------------------------------------ wiring
        self.runner.output.connect(self.terminal.view.feed)
        self.runner.note.connect(self._note)
        self.runner.finished.connect(self._finished)
        self.runner.password_needed.connect(self._remote_password)
        if self.remote_mode == "ssh":
            self.q_title.setText(_("Queue for {computer}").format(computer=self.computer))
        self.queue.changed.connect(self._queue_changed)
        self._queue_changed()
        QShortcut(QKeySequence("Ctrl+F"), self, activated=lambda: self.go("packages"))
        QShortcut(QKeySequence(QKeySequence.StandardKey.HelpContents), self, activated=lambda: self.go("help"))
        self.status_timer = QTimer(self)
        self.status_timer.timeout.connect(self.update_status)
        self.status_timer.start(30000)
        self.update_status()
        run_async(appicons.load_catalog, on_done=self._catalog_loaded)
        self._refresh_pkgs()  # (update_status already started it: then nothing more)
        run_async(websources.clean_downloads, on_done=lambda _r, _e: None)
        self.sidebar.setCurrentItem(self._rows["home"])
        self.terminal.view.note(_("zypper's own output appears here while it works."), "info")
        # way 1: from afar nobody else can ask for the administrator password: this window's own agent asks. Here,
        # the same when the desktop has no agent of its own (IceWM, Sway…: pkagent.session_agent, in a thread)
        self.pkagent = None
        self.pkagent_here = False
        self._agent_off = False
        if self.remote_mode == "window" and pkagent.available():
            self._start_agent(here=False)
        elif not self.remote_mode and pkagent.available():
            run_async(pkagent.session_agent, on_done=self._agent_looked)
        if self.remote_mode == "ssh":  # its helper is on the other computer: asked in a thread
            run_async(lambda: (helper_path(), helper_version()), on_done=self._helper_checked)
        elif not helper_path():
            QTimer.singleShot(400, self._warn_no_helper)
        elif helper_version() != VERSION:
            QTimer.singleShot(400, self._warn_old_helper)

    # ------------------------------------------------ navigation
    def _cover_strip(self):
        """The band at the bottom is hidden while Updates is in front and the run is the one its boxes show (the
        routine, in parts): the progress is shown once, up there."""
        up = self.pages.get("updates")
        shown = list(getattr(up, "run_steps", None) or []) if up is not None else []
        steps = self.workstrip.steps if self.workstrip.active else []
        covered = (bool(steps) and self.stack.currentWidget() is self._wrap.get("updates")
                   and all(any(s is r for r in shown) for s in steps))
        self.workstrip.set_covered(covered)

    def go(self, key, run_routine=False):
        if key in getattr(self, "unavailable", ()):
            return
        page = self.pages[key]
        row = self._rows.get(key)
        if row is not None:
            if self.sidebar.currentItem() is not row:
                self.sidebar.setCurrentItem(row)
        elif self.sidebar.currentItem() is not None:  # Help or About: a button under the list, not a row
            self.sidebar.setCurrentRow(-1)
            self.sidebar.clearSelection()
        for k, b in self.foot.items():
            b.setChecked(k == key)
        self.stack.setCurrentWidget(self._wrap[key])
        self._cover_strip()
        self.page_title.set_full_text(page.title)
        self.page_title.setToolTip(page.title)
        # the whole title, unless it is very long: the buttons wrap first
        cap = self.page_title.fontMetrics().averageCharWidth() * 24
        self.page_title.setMinimumWidth(min(self.page_title.sizeHint().width(), cap))
        self.page_icon.setPixmap(icon(page.icon_name, "application-vnd.flatpak.ref", "package-x-generic").pixmap(28, 28))
        while self.actions_box.count():
            w = self.actions_box.takeAt(0).widget()
            if w:
                w.setParent(None)
        for w in page.header_actions():
            self.actions_box.addWidget(w)
        self.actions_box.invalidate()  # (a FlowLayout: the lines are worked out again for the new buttons)
        # an empty terminal only takes room: it appears the first time something runs, and then stays
        self.terminal.setVisible(self.term_toggle.isChecked() and (self.runner.busy or self._terminal_used))
        page.activated()
        if run_routine and key == "updates":
            # the tray and the command line: the same as the green button, which asks first when some rows of
            # Updates are unticked (the routine updates everything)
            (getattr(page, "update_everything", None) or page.run_routine)()

    def handle_request(self, req):
        """What the command line asked for, from this start or from a later one (app.py forwards it)."""
        token = req.get("token")
        if isinstance(token, str) and token:
            os.environ["XDG_ACTIVATION_TOKEN"] = token  # Qt uses it once, to bring this window to the front
        if self.isMinimized():
            self.showNormal()
        self.raise_()
        self.activateWindow()
        page = req.get("page")
        if page in self.pages:
            self.go(page)
        if req.get("search"):
            self.go("packages")
            self.pages["packages"].term.setText(str(req["search"]))
            self.pages["packages"].search()
        if req.get("run_routine"):
            self.go("updates", run_routine=not self.working())
        files = [f for f in req.get("files") or [] if isinstance(f, str)]
        if files:
            QTimer.singleShot(0, lambda: self.open_files(files))

    def open_files(self, paths):
        """Downloaded .rpm files and software lists of "Move to another computer" (.zdesk), opened from Dolphin or
        given on the command line."""
        lists = [p for p in paths if p.lower().endswith(".zdesk")]
        paths = [p for p in paths if p not in lists]
        for path in lists[:1]:  # one list at a time: each one fills the queue
            from .pages.migrate import open_import
            open_import(self, self, path)
        if not paths:
            return
        try:
            from .pages.localrpm import LocalRpmDialog
        except ImportError as e:
            error_box(self, APP_NAME, _("This part is not available: {error}").format(error=e))
            return
        dlg = LocalRpmDialog(self, paths, self)
        dlg.exec()
        dlg.deleteLater()

    def _catalog_loaded(self, catalog, err):
        if catalog:
            self.icon_catalog = catalog
            self.pages["packages"].refresh_icons()

    def set_badge(self, key, text):
        """A number after a section's name in the sidebar (for example, new versions found)."""
        page = self.pages[key]
        row = self._rows.get(key)
        if row is not None:
            row.setText(f"{page.title}  ({text})" if text else page.title)

    def show_terminal(self):
        """Bring the terminal in (a download or a run writes there)."""
        self._terminal_used = True
        self.term_toggle.setChecked(True)
        self.terminal.setVisible(True)

    def _toggle_terminal(self, on):
        if on:
            self._terminal_used = True  # asked for: show it, even empty
        self.terminal.setVisible(on)
        self.settings["show_terminal"] = on
        self.settings.save()

    # ------------------------------------------------ running
    def working(self):
        """True while something runs, or is about to: the list of installed packages before it is being read."""
        return self.runner.busy or self._finish_pending or self._before is not None

    def run(self, steps, title, on_done=None):
        """Run the steps now, with their output in the terminal. on_done(ok) is called when they end, always
        after run() has returned (also when they end at once, for example without the helper)."""
        if self.working():
            QMessageBox.information(self, APP_NAME, _("Wait until the current command finishes."))
            return False
        self._job_add(steps, title)
        self._terminal_used = True
        if not any(s.capture for s in steps):
            self.term_toggle.setChecked(True)
        self.terminal.setVisible(self.term_toggle.isChecked())
        self.terminal.set_title(title)
        self.terminal.notes.hide()
        self._run_start = self.terminal.view.document().blockCount()
        self._on_done = on_done
        self._op = None
        self._set_busy(True)
        self.workstrip.begin(steps)
        self._cover_strip()
        if operations.changes_packages(steps):
            # what is installed before it, to know afterwards what it did (and to undo it): the list taken at
            # start or after the last run, unless something changed the packages since. Then it is read again
            # first: 'rpm -qa' takes seconds, so in a thread, and the run starts when the list is there (the
            # window does not freeze; "Stop now" until then runs nothing)
            meta = dict(title=title, commands=[s.display() for s in steps])
            if self._pkgs is not None and self._pkgs_stamp == operations.rpmdb_stamp():
                self._op = dict(before=self._pkgs, **meta)
            else:
                self._before = dict(steps=list(steps), meta=meta, stopped=False)
                self.runner.stop_requested = False  # "Stop after this step" from now on is about this run
                self.terminal.view.note(_("Reading the list of installed packages before the change…"), "info")
                self.workstrip.set_waiting(_("Reading the list of installed packages before the change…"))
                stamp = operations.rpmdb_stamp()
                run_async(operations.snapshot, on_done=lambda snap, err, st=stamp: self._before_read(snap, st))
                return True
        self._start(steps)
        return True

    def _start(self, steps):
        self._starting = True
        try:
            self.runner.run(steps)
        finally:
            self._starting = False

    def _before_read(self, snap, stamp):
        """The list of installed packages before a run has been read: the run starts now, unless "Stop now" (or
        "Stop after this step") was pressed meanwhile; then nothing runs."""
        pending, self._before = self._before, None
        if pending is None:
            return
        steps = pending["steps"]
        if pending["stopped"] or self.runner.stop_requested:
            for st in steps:
                st.state = "skipped"
                self.terminal.view.note(_("Not run (stopped): {cmd}").format(cmd=st.display()), "info")
            self.runner.steps = steps
            self.runner.stopped = True
            self._finished(False)
            return
        if snap is not None:
            self._pkgs, self._pkgs_stamp = snap, stamp
            self._op = dict(before=snap, **pending["meta"])
        self._start(steps)

    def _explain_run(self):
        from .explain import explain
        text = "\n".join(s.output for s in self.runner.steps if not s.capture)
        run_async(explain, text, on_done=lambda items, err: self._explained(items or []))

    def _explained(self, items):
        self.terminal.show_explanations(items)
        if items:  # give the explanations room to be read
            sizes = self.split.sizes()
            total = sum(sizes)
            if total and sizes[1] < total * 0.4:
                self.split.setSizes([int(total * 0.55), int(total * 0.45)])

    def _note(self, text, kind):
        if kind == "prompt":
            self.terminal.view.prompt(text)
        else:
            self.terminal.view.note(text, kind)

    def _finished(self, ok):
        if self._starting:
            # it ended inside run(): the caller has not seen run() return yet, so it hears about it later
            self._finish_pending = True
            QTimer.singleShot(0, lambda: self._finished_later(ok))
            return
        self._set_busy(False)
        if ok:
            self.terminal.view.note(_("Finished."), "ok")
        elif self.runner.stopped and not any(s.state in ("done", "failed") for s in self.runner.steps):
            self.terminal.view.note(_("Stopped as you asked: nothing ran."), "info")
        elif self.runner.stopped:
            self.terminal.view.note(_("Stopped as you asked: the steps after it did not run."), "info")
        else:
            self.terminal.view.note(_("Finished with errors."), "error")
        self._explain_run()
        if self._job is not None:
            self._job.run_ended(ok, bool(self.runner.stopped))
        if self._op is not None:
            op, self._op = self._op, None
            outcome = "done" if ok else ("stopped" if self.runner.stopped else "failed")
            self._recording += 1  # the list after it is also the next run's "before"
            stamp = operations.rpmdb_stamp()
            run_async(operations.snapshot,
                      on_done=lambda after, err, o=op, out=outcome, st=stamp: self._recorded(o, out, after, st))
        elif self._job is not None and any(
                finished.step_kind(s) and (s.state == "done" or s.state == "failed"
                                           and s.code not in finished.PASSWORD_NOT_GIVEN)
                for s in self.runner.steps if s.program == "zypper"):
            self._job.unknown = True  # it ran without the list before it: what it changed is not known
        self._check_self_update()
        cb, self._on_done = self._on_done, None
        if cb:
            cb(ok)
        self.update_status()
        self._job_kick()

    def _refresh_pkgs(self):
        """Read the installed packages again, in a thread (one reading at a time)."""
        if self._pkgs_loading or self._recording:
            return
        self._pkgs_loading = True
        stamp = operations.rpmdb_stamp()
        run_async(operations.snapshot, on_done=lambda snap, err, st=stamp: self._pkgs_loaded(snap, st))

    def _pkgs_loaded(self, snap, stamp):
        self._pkgs_loading = False
        if snap is not None and not self._recording:  # else the list after a run is on its way: newer
            self._pkgs, self._pkgs_stamp = snap, stamp

    def _recorded(self, op, outcome, after, stamp=None):
        """After a run that may have changed packages: keep what it did, and say it with "Undo…"."""
        self._recording = max(0, self._recording - 1)
        job = self._job
        if after is None:
            if job is not None:
                job.unknown = True  # the list after it could not be read: what it changed is not known
                self._job_kick()
            return
        self._pkgs, self._pkgs_stamp = after, stamp if stamp is not None else operations.rpmdb_stamp()
        d = operations.diff(op["before"], after)
        if job is not None and job.before is not None:
            job.after = after  # the job's list after its last change (finished.Job.packages)
        if operations.empty(d):
            if job is not None:
                self._job_kick()
            return
        saved = operations.save(op["title"], op["commands"], outcome, d)
        if job is not None:
            job.add_op(saved, before=op["before"], after=after)
            self._job_kick()
        if hasattr(self, "op_band"):
            self.op_band.show_operation(saved)

    def _finished_later(self, ok):
        self._finish_pending = False
        self._finished(ok)

    # ------------------------------------------------ the end of a job: the big notice
    def _job_add(self, steps, title):
        """A run starts: it belongs to the job running now, or starts one."""
        if self._job is None:
            self._job = finished.Job()
        self._job.add_run(steps, title)
        self._job_timer.stop()

    def _job_kick(self):
        if self._job is not None:
            self._job_timer.start()

    def _job_busy(self):
        """Something runs, or is about to: a run, the list of packages after it, a question, a page in the middle
        of its job (the routine between its steps, a program from the web being downloaded)."""
        if self.working() or self._pkgs_loading or self._recording or \
                QApplication.activeModalWidget() is not None:
            return True
        return any(p.job_busy() for p in self.pages.values() if hasattr(p, "job_busy"))

    def _job_check(self):
        if self._job is None:
            return
        if self._job_busy():
            self._job_timer.start()
            return
        job, self._job = self._job, None
        if not job.changed() or not self.settings.get("finished_notice", True):
            return
        if job.cancelled():  # the password was not given: nothing started, as the run itself said
            return
        # another computer: its name, where the notice says "your computer"
        computer = self.computer if self.remote_mode else None
        # in a thread: what the failed step said is read (a long output), and rpm says what can be opened
        run_async(finished.notice_facts, job, computer,
                  on_done=lambda res, err, j=job, c=computer: self._notice_ready(j, c, res, err))

    def _notice_ready(self, job, computer, res, err):
        if err is not None or not res:
            info, apps = finished.summary(job, computer=computer, explain=False), []
        else:
            info, apps = res
        self._show_notice(job, info, apps)

    def _show_notice(self, job, info, apps):
        from .pages.operations import OperationsDialog
        buttons = []
        # the job's biggest change: the update, not the removal of what is no longer needed after it
        big = max(job.ops, key=lambda o: sum(len(o.get(k) or []) for k in ("changed", "installed", "removed")),
                  default=None)
        if big is not None:
            buttons.append(("show", _("Show what it did"), _("Opens the list of Zypp Desk's changes, with “Undo…”."),
                            lambda: OperationsDialog.open(self, self, select=big["id"])))
        if info["kind"] in ("error", "partial"):
            buttons.append(("terminal", _("Show the terminal"), _("Shows the terminal, with everything that was "
                                                                  "said while it ran."), self._show_terminal_end))
        # never for another computer: Plasma's restart window would open on the screen of the computer that runs
        # this window (with waypipe: the other one) or of this one (through ssh)
        if info["reboot"] and not self.remote_mode and finished.reboot_prompt_available():
            buttons.append(("reboot", _("Restart now…"), _("Opens Plasma's restart window, which asks you first. "
                                                          "Nothing restarts from here."), finished.reboot_prompt))
        buttons.append(("ok", _("OK"), _("Closes this notice."), None))
        if info["kind"] in ("ok", "partial") and info["what"] == "install" and info["single"] and len(apps) == 1:
            info["title"] = _("{name} has been installed").format(name=apps[0]["name"])  # its name in the menu
        old = self._notice
        if old is not None and shiboken6.isValid(old):
            old.close()
        dlg = finished.FinishedDialog(self, info, buttons, apps)
        self._notice = dlg
        dlg.show()
        dlg.raise_()
        if not self.isActiveWindow():  # it worked in the background: Plasma says it too
            from .tray import DBusNotifier, notify_icon_name
            if self._notifier is None:
                self._notifier = DBusNotifier(self)
            self._notifier.send(info["title"], info["when"], [], notify_icon_name())
        dlg.activateWindow()

    def _show_terminal_end(self):
        self.term_toggle.setChecked(True)
        self.terminal.setVisible(True)
        bar = self.terminal.view.verticalScrollBar()
        bar.setValue(bar.maximum())

    def _check_self_update(self):
        """After a run that updated Zypp Desk itself: this window still runs the old version, and a part of it
        that is opened later would come from the new files. It says to close the window and open it again
        (once per version; the tray restarts itself instead)."""
        new = version_on_disk()
        if not new or new == VERSION or new == self._told_version:
            return
        self._told_version = new
        text = _("Zypp Desk {new} is installed now, but this window is still {old}. Close the window and open it "
                 "again to use the new version.").format(new=new, old=VERSION)
        self.terminal.view.note(text, "info")
        box = QMessageBox(QMessageBox.Icon.Information, APP_NAME, text, QMessageBox.StandardButton.Ok, self)
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setWindowModality(Qt.WindowModality.NonModal)  # the run's own questions may follow: never in their way
        box.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        box.show()

    def _set_busy(self, busy):
        # "Stop now" takes room in the bar: while it shows, the command of the queue may shrink to nothing, so that
        # the window does not get wider during a run (the work strip above says what runs). Showing a button lays
        # the window out at once, so the command gives way before the button shows, and takes its room back after
        # the button hides.
        if busy:
            self.q_cmd.setMinimumWidth(0)
        self.b_stop.setVisible(busy)
        if busy:
            self.b_stop.setEnabled(True)
            self.b_stop.setText(_("Stop now"))
        else:
            self.q_cmd.setMinimumWidth(110)
        self._fit_qbar()
        for b in (self.b_sim, self.b_apply, self.b_clear):
            b.setEnabled(not busy and len(self.queue) > 0)
        self._paint_apply()
        self.status_lbl.setText(_("Working…") if busy else self.status_lbl.text())
        if not busy:
            self.workstrip.end()
            if self._idle_title is not None:  # the title it had before the run
                self.setWindowTitle(self._idle_title)
                self._idle_title = None
            self._queue_changed()  # the queue may have changed while it ran

    def _work_progress(self, what, status, _fraction):
        """The work strip, once a second: the progress in the window's title (seen from the task bar and from
        other windows) and the time under the sidebar."""
        if not self.working():
            return
        if self._idle_title is None:
            self._idle_title = self.windowTitle()
        parts = [APP_NAME, self.computer if self.remote_mode == "ssh" else None, what]
        self.setWindowTitle(" — ".join(p for p in parts if p))
        self.status_lbl.setText(status)

    # ------------------------------------------------ queue
    def _queue_changed(self):
        n = len(self.queue)
        parts = self.queue.summary()
        if n and not (self.queue.of("install", "remove")
                      or any(a.kind.startswith("flatpak-") for a in self.queue.actions)):
            # only changes of other kinds: "1 change", not "1 other change" (there is no other)
            parts = [ngettext("{n} change", "{n} changes", n).format(n=n)]
        self.q_summary.set_full_text(" · ".join(parts) if parts else _("empty"))
        self.q_summary.setToolTip(" · ".join(parts))
        preview = self.queue.preview()
        hint = not preview
        if hint != self._q_cmd_hint:
            # an empty queue has no command: what to do, in plain grey text, not in the dark box of the commands
            self._q_cmd_hint = hint
            self.q_cmd.setFont(QApplication.font() if hint else mono())
            self.q_cmd.setStyleSheet(HINT_STYLE if hint else CMD_STYLE)
        preview = preview or _("Nothing to do yet: choose packages, locks or repository changes.")
        self.q_cmd.set_full_text(preview)  # shortened with "…" to the width it gets, also after a resize
        self.q_cmd.setToolTip(preview)  # a tool tip that looks like markup would be shown as markup: never is
        busy = self.working()
        for b in (self.b_review, self.b_clear, self.b_sim, self.b_apply):
            b.setEnabled(n > 0 and not busy)
        self._paint_apply()

    def stop_now(self):
        """"Stop now": zypper finishes the package it is on and does no more (runner.stop_now). While the list
        of installed packages before a run is still being read, nothing has run yet, and nothing will."""
        if self._before is not None:
            self._before["stopped"] = True
            self.b_stop.setEnabled(False)
            self.b_stop.setText(_("Stopping…"))
            return
        if not self.runner.busy:
            return
        st = self.runner.steps[self.runner.index] if 0 <= self.runner.index < len(self.runner.steps) else None
        at_once = self.runner.stop_now()
        self.b_stop.setEnabled(False)
        self.b_stop.setText(_("Stopping…"))
        if not at_once:
            text = _("This command cannot be interrupted safely: it ends, and nothing after it runs.")
        elif st is not None and st.program == "zypper":
            text = _("Stopping: zypper finishes the package it is on and does no more.")
        else:
            text = _("Stopping: the command ends as soon as it can, and nothing after it runs.")
        self.terminal.view.note(text, "info")

    def _fit_qbar(self):
        """Full labels ("Review the queue…") when they fit in the bar, short ones ("Review…") when they do not."""
        lay = self.qbar.layout()
        if lay is None:
            return
        m = lay.contentsMargins()
        need = (m.left() + m.right() + lay.spacing() * max(0, lay.count() - 1) + self.q_title.sizeHint().width()
                + self.q_summary.minimumSizeHint().width() + self.q_cmd.minimumWidth() + sum(self._qbar_full.values())
                + (self.b_stop.sizeHint().width() if self.b_stop.isVisibleTo(self.qbar) else 0))
        full = self.qbar.width() >= need
        for b, long_text, short in self._qbar_labels:
            want = long_text if full else short
            if b.text() != want:
                b.setText(want)

    def _paint_apply(self):
        """The "Apply the queue…" button is green only when it can be pressed: an empty queue has nothing to do."""
        on = self.b_apply.isEnabled()
        if bool(self.b_apply.property("primary")) != on:
            self.b_apply.setProperty("primary", on)
            self.b_apply.style().unpolish(self.b_apply)
            self.b_apply.style().polish(self.b_apply)

    def review_queue(self):
        dlg = QueueDialog(self.queue, self, self.icon_catalog)
        dlg.exec()
        want = dlg.apply_requested
        dlg.deleteLater()
        if want and len(self.queue):
            self.apply_queue()

    def _drop_stale_removals(self):
        """Removals of packages that are no longer installed leave the queue, and the terminal says so: zypper
        would stop on them (code 104, "No provider found"). It happens when a page still showed a package an
        earlier Apply removed. A removal of one version ('kernel-default.x86_64=7.3.6-1.1', from Undo) leaves when
        that version is no longer installed."""
        from .txqueue import SOLVABLE_KINDS
        by_name = {}
        for a in self.queue.actions:
            if a.kind != "remove" or a.opts.get("type", "package") != "package":
                continue
            target = a.opts.get("package") or a.target
            head, _sep, rest = target.partition(":")
            if rest and head in SOLVABLE_KINDS and head != "package":
                continue  # a pattern, a product…: not an rpm package
            name = (rest or head).split("=", 1)[0].strip()
            if name and not any(c in name for c in "*?[<>"):
                by_name.setdefault(name, []).append(a)
        if not by_name:
            return
        have = backend.installed_versions(list(by_name))
        if have is None:
            return  # rpm could not be asked: as if they were all there
        stale, gone = [], []
        for name, acts in by_name.items():
            for a in acts:
                want = a.target.split("=", 1)[1].strip() if "=" in a.target else None
                if name not in have or (want and not any(want in (e, operations.plain_evr(e)) for e in have[name])):
                    stale.append(a)
                    gone.append(f"{name} {want}" if want else name)
        if stale:
            self.queue.discard_actions(stale)
            gone = list(dict.fromkeys(gone))
            self.terminal.view.note(ngettext("{names} is no longer installed: it left the queue.",
                                             "{names} are no longer installed: they left the queue.",
                                             len(gone)).format(names=and_list(gone)), "info")

    def simulate_queue(self):
        self._drop_stale_removals()
        # what is simulated and shown is what will be applied: a snapshot of the queue at this moment
        snapshot = list(self.queue.actions)
        preview = self.queue.preview()
        sims = self.queue.simulation_steps()
        others = [s for s in self.queue.steps() if not s.args[1:2] or s.args[1] not in ("install", "remove")]
        later = self.queue.not_simulable()
        if later:
            self.terminal.view.note(_("Not simulated, because their repository is only added or enabled when the "
                                      "queue is applied: {list}").format(list=", ".join(a.target for a in later)),
                                    "info")
        if not sims:
            info_box(self, _("Simulate the queue"),
                     _("Changes to repositories, signing keys, locks, languages, zypp.conf, Flatpak apps and "
                       "firmware cannot be simulated. These commands will run:") + "\n\n" + preview)
            return
        self.run(sims, _("Simulation of the queue"), on_done=lambda ok: self._simulated(sims, others, snapshot, preview))

    def _unasked_removals(self, res):
        """The packages a simulation would remove that are not in the queue: zypper takes away what needs a package
        you remove (and, with "also remove what only it needed", what nothing needs any more)."""
        asked, asked_version = set(), set()
        for a in self.queue.of("remove"):
            target = a.opts.get("package") or a.target
            name = target.split(":", 1)[-1].split("=", 1)[0]
            if "=" in a.target:  # one version of it (Undo of a new kernel): the other versions were not asked for
                asked_version.add((name, a.target.split("=", 1)[1].strip()))
            else:
                asked.add(name)
        out = set()
        for it in res.get("groups", {}).get("to-remove", []):
            name, ed = it["name"], it.get("edition") or ""
            if name in asked or (name, ed) in asked_version or (name, operations.plain_evr(ed)) in asked_version:
                continue
            out.add(name)
        return sorted(out)

    def _simulated(self, sims, others, snapshot, preview):
        if self.runner.stopped:
            # "Stop now": what zypper printed is cut short, and is neither a result nor a problem
            self.terminal.view.note(why_not_simulated(sims, stopped=True), "info")
            return
        if any(st.code in (126, 127) for st in sims):
            return  # the password was not given: nothing was simulated, nothing to show
        res = merge_results([parse_dry_run(st.output, source="zypper " + (st.args[2] if len(st.args) > 2 else ""))
                             for st in sims])
        for line in summary_lines(res):
            self.terminal.view.note(line, "error" if res["problems"] and line.startswith(_("Problem: {text}").split("{")[0]) else "ok")
        dlg = SimulationDialog(res, preview, extra_steps=others, parent=self,
                               problem_note=_("A lock or an unlock you choose runs at once (a simulation only knows "
                                              "the locks that exist); the rest goes to the queue."),
                               unasked=self._unasked_removals(res),
                               protected=protect.protected_rpms(
                                   self.settings, [it["name"] for it in res.get("groups", {}).get("to-remove", [])]),
                               cleaning=any(a.opts.get("clean_deps") for a in self.queue.of("remove")),
                               queue_count=len(snapshot),
                               not_simulated=len([a for a in snapshot if a.kind not in PKG_KINDS])
                               + len(self.queue.not_simulable()))
        rc = dlg.exec()
        chosen = getattr(dlg, "chosen", None) or []
        dlg.deleteLater()
        if rc == QDialog.DialogCode.Accepted:
            self.apply_queue(confirm=False, expected=snapshot)
        elif rc == getattr(SimulationDialog, "TAKE_OUT", 3):
            gone = self.queue.of("remove")
            self.queue.discard_actions(gone)
            self.terminal.view.note(ngettext("{n} removal taken out of the queue: nothing will be removed.",
                                             "{n} removals taken out of the queue: nothing will be removed.",
                                             len(gone)).format(n=len(gone)), "info")
        elif rc == getattr(SimulationDialog, "RESOLVE", 2):
            # the problem window already showed what runs now and asked: no second question
            self.apply_solutions(chosen, then=self.simulate_queue, confirmed=True)

    def apply_solutions(self, solutions, then=None, now=False, confirmed=False):
        """What you chose for each problem of a simulation, then `then` (simulate again). confirmed: the window
        the choice came from already showed what runs now and asked for it (the problem window), so the question
        before the commands that run at once is not asked again.

        Queue simulation (now=False): installs and removals join the queue, a "discard" takes an install or a
        removal out of it, and locks and unlocks run at once, because a dry run only knows the locks that exist.
        Dup simulation (now=True): there is no queue to edit, so everything runs at once: installs and removals
        as one 'zypper install -- new '!old'' (zypper refuses, and changes nothing, if something installed still
        needs a package to remove), and "do not install X" or "keep X" become a lock of X.
        pages/problems.solution_plan makes the commands, the same ones the problem window shows."""
        from .pages.problems import solution_plan
        steps, add, discard = solution_plan(solutions, now)
        with self.queue.batch():
            for a in add:
                self.queue.add(a)
            for d in discard:
                # 'pattern:kde' only matches the pattern; 'packman:vlc' (queued from Search online) matches vlc
                want = pkg_ident(Action("install", d.get("target") or ""))
                kinds = (d["of"],) if d.get("of") else ("install", "remove")
                self.queue.discard_actions([x for x in self.queue.of(*kinds) if pkg_ident(x) == want])
        if not steps:
            if then:
                then()
            return
        if not confirmed and not self._ask_solutions(steps, then, now, queued=bool(add or discard)):
            return
        # libzypp's list of what came in as a dependency, read before the solutions run: 'zypper install X=version'
        # takes X out of it (unneeded.remember_solution_deps)
        auto = None
        if now:
            try:
                from . import unneeded
                if unneeded.solution_targets(solutions):
                    auto = unneeded.autoinstalled()
            except Exception:
                auto = None
        self.run(steps, _("Choose a solution"),
                 on_done=lambda ok: self._solutions_done(ok, then, solutions if now else None, auto))

    def _ask_solutions(self, steps, then, now, queued=False):
        """The question before the solutions that run at once (locks, unlocks and, for an upgrade, installs and
        removals): what each one does in words, what it means, the commands underneath."""
        acts = [a for st in steps for a in step_actions(st)]
        items = question_items(describe_actions(acts, in_transaction=True), self.icon_catalog)
        means = [_("an upgrade has no queue, so these changes are made now.") if now else
                 _("locks and unlocks are made now, not in the queue, because a simulation only knows the locks "
                   "that exist.")]
        if queued:
            means.append(_("The other choices went to the queue."))
        # a removal written as '!name' says under its own title that it goes only if nothing still needs it
        locked = sum(len(st.args) - st.args.index("--") - 1 for st in steps if "addlock" in st.args and "--" in st.args)
        if locked:
            means.append(ngettext("You can unlock it later in Locks.", "You can unlock them later in Locks.", locked))
        if then:
            title, lead = _("Do this now, then simulate again?"), _("Zypp Desk will do this now, then simulate again:")
        else:
            title, lead = _("Do this now?"), _("Zypp Desk will do this now:")
        return question.confirm(self, title, _("Yes, do it now"), window_title=_("Choose a solution"), lead=lead,
                                items=items, means=" ".join(means), commands_=[s.display() for s in steps],
                                help_topic="problems")

    def _solutions_done(self, ok, then, solutions=None, auto=None):
        if ok and solutions and auto:
            # a package that came in as a dependency, installed now at another version or vendor, counts for
            # zypper as installed by you: remembered, so that it can go when nothing needs it (unneeded.py)
            try:
                from . import unneeded
                unneeded.remember_solution_deps(self.settings, solutions, auto=auto)
            except OSError:
                pass
        self.after_change()  # locks, installs or removals may have changed: the pages look again
        if ok and then:
            then()
        elif not ok and then is not None and callable(getattr(then, "on_fail", None)):
            then.on_fail()  # the one who waits for the solution (a routine stopped on a problem) is told it did not run

    def apply_queue(self, confirm=True, expected=None, why=None):
        """Apply the queue, after the Apply question (confirm=False: the simulation window already asked, for the
        queue it simulated: expected). why: why the question is asked again ("simulation", "question")."""
        self._drop_stale_removals()
        actions = list(self.queue.actions)
        steps = self.queue.steps()
        if not steps:
            return
        if expected is None and self.queue.of("remove"):
            # 'zypper remove' also takes away, without asking, every installed package that needs one of these
            # (--no-force-resolution does not stop it). So removals are always simulated first: the simulation
            # window shows everything that would go and does not apply more than the queue without a clear yes.
            self.terminal.view.note(_("The queue removes packages: it is simulated first, so that you see "
                                      "everything that would be removed."), "info")
            self.simulate_queue()
            return
        if expected is not None and actions != expected:
            # something joined or left the queue after the simulation (a download finished): show it and ask again
            confirm, why = True, why or "simulation"
        # the servers tested before the first step that downloads (Settings › Downloads): a help, not a change. In
        # the question too: its commands and how many times it asks for the password count it
        from . import mirrors
        steps = mirrors.insert_for_queue(steps, self.settings, _("before applying the queue"))
        if confirm and not self._ask_apply(steps, changed=why):
            return
        if list(self.queue.actions) != actions:
            # it changed while the question was open: ask again, and say why
            return self.apply_queue(confirm=True, why="question")
        if not self._files_unchanged(actions):
            return
        self.run(steps, _("Applying the queue"), on_done=lambda ok: self._applied(ok, actions, steps))

    def _ask_apply(self, steps, changed=None):
        """The Apply question: each change in words, in the order it runs, what it means
        for you, a warning when it can hurt, and the exact commands underneath, small. changed: why it is asked
        again ("simulation": the queue changed after the simulation; "question": while the question was open)."""
        acts = self.queue.actions
        n = len(acts)
        items = question_items(self.queue.words(), self.icon_catalog)
        extra = []
        if changed == "simulation":
            extra.append(question.box("info", _("The queue changed after the simulation: this is what it holds "
                                                 "now.")))
        elif changed:
            extra.append(question.box("info", _("The queue changed while the question was open: this is what it "
                                                 "holds now.")))
        # what really happens (runner.py): every step after the first runs only if the one before it succeeded,
        # and Apply takes out of the queue only the changes whose commands all ended well (_applied)
        means = [_("it is what you put in the queue.")]
        if len(steps) > 1:
            means.append(_("If a step fails, Zypp Desk stops there: what was done stays done, and the rest stays in "
                           "the queue."))
        else:
            means.append(_("If it fails, it stays in the queue."))
        if any(a.kind in PKG_KINDS for a in acts):
            means.append(_("“Simulate the queue” shows first what else zypper would install or remove with these "
                           "changes."))
        if any(getattr(s, "mirrors_test", False) for s in steps):
            means.append(_("Before downloading, Zypp Desk tests the servers for a few seconds and does not use the "
                           "slow ones for this download (Settings › Downloads)."))
        warnings = []
        for a in acts:
            if a.kind == "repo-remove" or (a.kind == "repo-modify" and a.opts.get("enabled") is False):
                if repostate.is_tumbleweed({"alias": a.target, "url": repo_info(a.target).get("url", "")}):
                    from . import distro  # the system's own name: Leap and Slowroll too (distro.py)
                    which = {distro.LEAP: _("Without the repository “{name}”, Leap is not updated."),
                             distro.SLOWROLL: _("Without the repository “{name}”, Slowroll is not updated.")}.get(
                        distro.kind(), _("Without the repository “{name}”, Tumbleweed is not updated."))
                    warnings.append(which.format(name=repo_name(a.target)))
        # --allow-unsigned-rpm: say which files go in without a signature (a bridge says it under its own title)
        loose = [a for a in self.queue.unsigned_files() if not a.opts.get("bridge_for")]
        if loose:
            warnings.append(ngettext("This file is not signed, so nothing can check who made it: {files}.",
                                     "These files are not signed, so nothing can check who made them: {files}.",
                                     len(loose)).format(files=", ".join(os.path.basename(a.target) for a in loose)))
        if any(a.kind == "firmware" for a in acts):
            warnings.append(_("Keep the computer plugged in and do not turn it off while the firmware is updated."))
        password = any(s.root or (s.program in ("flatpak", "fwupdmgr") and "--user" not in s.args) for s in steps)
        # how many times: each call of the helper that asks every time (trust.py; root steps next to each other go
        # together, runner.batch_end), and once for the usual changes, which polkit then remembers a few minutes. On
        # another computer, every call of the helper asks.
        from .runner import password_asks
        asks = password_asks(steps, False)
        password_text = None
        if asks > 1:
            password_text = ngettext(
                "It will ask for the administrator password up to {n} time: some of these changes need it every "
                "time.",
                "It will ask for the administrator password up to {n} times: some of these changes need it every "
                "time.", asks).format(n=asks)
        if self.remote_mode == "ssh":  # another computer: its name in the title, the button and the commands
            pc = self.computer
            roots = password_asks(steps, True)
            extra.insert(0, question.box("info", ngettext(
                "It is done on {computer}, not on this computer: the command goes there over SSH.",
                "They are done on {computer}, not on this computer: the commands go there over SSH.",
                len(steps)).format(computer=pc)))
            return question.confirm(
                self, ngettext("Make this change to {computer}?", "Make these {n} changes to {computer}?", n).format(
                    n=n, computer=pc),
                ngettext("Yes, make the change on {computer}", "Yes, make the {n} changes on {computer}", n).format(
                    n=n, computer=pc),
                window_title=_("Apply"),
                lead=_("Zypp Desk will do this, in this order:") if len(items) > 1 else _("Zypp Desk will do this:"),
                items=items, extra=extra, means=" ".join(means), warning="\n⚠ ".join(warnings) or None,
                commands_=[s.display() for s in steps], password=password, help_topic="queue",
                commands_title=ngettext("The command it will use on {computer}:",
                                        "The commands it will use on {computer}, in this order:",
                                        len(steps)).format(computer=pc),
                password_text=_("It will ask for the root password of {computer}.").format(computer=pc) if roots < 2
                else ngettext("It will ask for the root password of {computer} up to {n} time.",
                              "It will ask for the root password of {computer} up to {n} times.",
                              roots).format(computer=pc, n=roots))
        return question.confirm(
            self, ngettext("Make this change to the computer?", "Make these {n} changes to the computer?", n).format(n=n),
            ngettext("Yes, make the change", "Yes, make the {n} changes", n).format(n=n),
            window_title=_("Apply"),
            lead=_("Zypp Desk will do this, in this order:") if len(items) > 1 else _("Zypp Desk will do this:"),
            items=items, extra=extra, means=" ".join(means), warning="\n⚠ ".join(warnings) or None,
            commands_=[s.display() for s in steps], password=password, help_topic="queue", password_text=password_text)

    def _files_unchanged(self, actions):
        """Downloaded files must still be exactly the ones that were checked and accepted."""
        for a in actions:
            want = a.opts.get("sha256")
            if a.kind != "install" or not want:
                continue
            try:
                got = websources.sha256_of(a.target)
            except OSError as e:
                error_box(self, _("Apply"), _("{file} cannot be read any more: {error}").format(file=a.target, error=e))
                return False
            if got != want:
                error_box(self, _("Apply"), _("{file} changed after it was checked, so it is not installed. Take it "
                                              "out of the queue and download it again.").format(file=a.target))
                return False
        return True

    def _applied(self, ok, applied, steps=()):
        """After Apply: the changes that were made leave the queue. When a step failed, the steps after it did not
        run (runner.py): only the changes whose commands all ended well leave, and the rest stays for another
        try (a repository added again would fail: its alias exists)."""
        if ok:
            done = list(applied)
        else:
            done = [a for a in applied if self._made(a, steps)]
        if done:
            self.queue.discard_actions(done)  # changes added while it ran stay in the queue
            # files from the web wait in the private download folder until they are installed; now they join the
            # folder where you keep them (often a local zypper repository, synced with a cloud)
            web = []
            for a in done:
                if a.kind == "install" and a.opts.get("copy_to"):  # a file you opened: keep a copy with the others
                    try:
                        dest = os.path.join(a.opts["copy_to"], os.path.basename(a.target))
                        if os.path.abspath(dest) != os.path.abspath(a.target) and not os.path.exists(dest):
                            shutil.copy2(a.target, dest)
                    except OSError as e:
                        self.terminal.view.note(_("{file} could not be copied to {folder}: {error}").format(
                            file=a.target, folder=a.opts["copy_to"], error=e), "error")
                if a.kind == "install" and a.opts.get("move_to"):
                    web.append(a.opts.get("package"))
                    try:
                        websources.place(a.target, {"folder": a.opts["move_to"]})
                    except OSError as e:
                        self.terminal.view.note(_("{file} could not be moved to {folder}: {error}").format(
                            file=a.target, folder=a.opts["move_to"], error=e), "error")
                elif a.kind == "install" and is_file_target(a.target, a.opts):
                    # the private copy of a file you opened (what root read): installed, and kept above if asked
                    try:
                        from . import localrpm
                        if localrpm.is_private_copy(a.target):
                            localrpm.drop_private_copy(a.target)
                    except (ImportError, AttributeError, OSError):
                        pass
            if web:  # new versions of programs from the web: offer to throw the old ones away
                QTimer.singleShot(800, lambda pk=set(filter(None, web)): self.pages["websources"].tidy(packages=pk))
        self.after_change()

    @staticmethod
    def _made(action, steps):
        """True when every command of this change ran and ended well."""
        mine = [s for s in steps if any(x is action for x in getattr(s, "actions", ()))]
        return bool(mine) and all(s.state == "done" for s in mine)

    def after_change(self):
        """Call after anything that may have changed the system (Apply, the routine, zypper dup, maintenance,
        solutions run at once): the tray counts again, the page in front looks again now and the others when
        you open them (not all at once)."""
        from . import tray
        tray.poke("check")  # nothing happens if there is no tray icon
        current = self.stack.currentWidget()
        for key, p in self.pages.items():
            if not p.loaded or key == "history":
                continue
            if self._wrap[key] is current:
                p.reload()  # Packages also looks again for what it showed (a search or a list)
            else:
                p.loaded = False

    # ------------------------------------------------ status
    def update_status(self):
        run_async(lambda: (backend.zypp_lock(), backend.run_c(["needs-rebooting"]).returncode),
                  on_done=self._status_loaded)
        # packages changed outside Zypp Desk (a terminal, a key imported): the list is read again now, in a
        # thread, so that the next run does not have to wait for it
        if not self.working() and self._pkgs_stamp != operations.rpmdb_stamp():
            self._refresh_pkgs()

    def _status_loaded(self, res, err):
        if err or not res or self.working():
            return
        lock, nr = res
        lines = [_("Package manager in use by {proc}").format(proc=lock) if lock else _("Package manager free"),
                 _("Restart needed") if nr == 102 else _("No restart needed")]
        if self._told_version:
            lines.append(_("Open the window again for {version}").format(version=self._told_version))
        self.status_lbl.setText("\n".join(lines))

    def _warn_old_helper(self):
        """The helper is from another version than this window (updated from the source, install.sh not run
        again): new commands would fail later with "unknown command", after the password."""
        path = helper_path() or ""
        found = helper_version(path) or _("older than 0.4.1")
        if path.startswith("/usr/local/"):
            todo = _("Run install.sh from the source folder again.")
        else:
            todo = _("Update the zypp-desk package.")
        QMessageBox.warning(self, APP_NAME, _("The helper that runs zypper as root ({path}) is from another "
                                              "version of Zypp Desk: helper {found}, window {version}. Some "
                                              "changes will fail until both match.").format(
                                                  path=path, found=found, version=VERSION) + "\n\n" + todo)

    def _warn_no_helper(self):
        QMessageBox.information(self, APP_NAME, _("The helper that runs zypper as root is not installed, so the "
                                                  "window can search and show information but cannot change "
                                                  "anything yet. Run install.sh from the source folder."))

    # ------------------------------------------------ another computer (pages/remote.py)
    def _helper_checked(self, result, error):
        """Way 2: the helper of the other computer, found (or not) in a thread."""
        if error is not None or result is None:
            return
        path, version = result
        if not path:
            QMessageBox.information(self, APP_NAME, _("Zypp Desk is not installed on {computer}, so this window can "
                                                      "show what it has but cannot change anything: its "
                                                      "administrator commands go through Zypp Desk's helper "
                                                      "there.").format(computer=self.computer))
        elif version != VERSION:
            QMessageBox.warning(self, APP_NAME, _("{computer} has Zypp Desk {theirs}, and this window is {ours}. "
                                                  "Some changes may fail until both have the same version: update "
                                                  "the zypp-desk package on both computers.").format(
                computer=self.computer, theirs=version or _("older than 0.4.1"), ours=VERSION))

    def _root_commands(self):
        """The commands of this run that need the password (the one running and the next ones)."""
        if not self.runner.busy:
            return []
        start = max(self.runner.index, 0)
        return [s.display() for s in self.runner.steps[start:] if s.root and s.state in ("pending", "running")]

    def _start_agent(self, here):
        self.pkagent_here = here
        self.pkagent = pkagent.TtyAgent(self)
        self.pkagent.asked.connect(self._agent_asked)
        self.pkagent.start()

    def _agent_looked(self, has_agent, err):
        """The desktop has no password agent of its own: this window's asks (only for what this window starts)."""
        if shiboken6.isValid(self) and err is None and has_agent is False and self.pkagent is None \
                and not self._agent_off:
            self._start_agent(here=True)

    def _our_pkexec_asks(self, context):
        """The question comes while a root step of this window runs (its pkexec is what asks), for one of Zypp
        Desk's own actions. Anything else that writes to the agent's terminal gets no password (review of 1.2.0)."""
        r = self.runner
        if not r.busy or not 0 <= r.index < len(r.steps):
            return False
        st = r.steps[r.index]
        if not st.root or st.state != "running":
            return False
        return any(line.startswith("==== AUTHENTICATING FOR io.github.jordirelats.ZyppDesk.") for line in context)

    def _agent_asked(self, prompt, context):
        """pkexec asks this window's agent for the password (pkagent.py): way 1, or a desktop without an agent."""
        if not self._our_pkexec_asks(context):
            if self.pkagent is not None:
                self.pkagent.cancel()
            return
        if self.pkagent_here:
            pw = remotepage.ask_password_here(self, prompt, pkagent.identity(context), pkagent.desktop_name(),
                                              self._root_commands(), remotepage.computer_name(self))
        else:
            pw = remotepage.ask_password(self, prompt, self._root_commands(), self.computer)
        if self.pkagent is None:
            return
        if pw is None:
            self.pkagent.cancel()
        else:
            self.pkagent.answer(pw)

    def _remote_password(self, prompt):
        """Way 2: pkexec on the other computer asks for its root password."""
        pw = remotepage.ask_password(self, prompt, self._root_commands(), self.computer)
        if pw is None:
            self.runner.cancel_password()
        else:
            self.runner.answer_password(pw)

    def closeEvent(self, ev):
        if self.working():
            # Stopping zypper half-way through installing could leave the system half updated.
            QMessageBox.information(self, APP_NAME, _("zypper is still working. Wait until it finishes before "
                                                      "closing the window."))
            ev.ignore()
            return
        web = self.pages.get("websources")
        if web is not None and web.downloading and QMessageBox.question(
                self, APP_NAME, _("A program from the web is still downloading. Close anyway? The download stops "
                                  "and nothing is added to the queue.")) != QMessageBox.StandardButton.Yes:
            ev.ignore()
            return
        if self.remote_mode == "ssh" and self.queue.actions and QMessageBox.question(
                self, APP_NAME, _("The queue holds changes for {computer} that were not applied. Close anyway? They "
                                  "are not made.").format(computer=self.computer)) != QMessageBox.StandardButton.Yes:
            ev.ignore()
            return
        self._agent_off = True
        if self.pkagent is not None:
            self.pkagent.stop()
        if self.remote_mode == "ssh":
            remotepage.end_shared_connection()
        super().closeEvent(ev)
