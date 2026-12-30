# SPDX-License-Identifier: GPL-3.0-or-later
"""The main window: the places at the top, the page with its sections, the terminal panel and the prepared
changes at the bottom (pages/frame.py, pages/prepared.py)."""

import os
import re
import shutil
import time

import shiboken6
from pathlib import Path

from PySide6.QtCore import QEvent, QEventLoop, QLocale, QObject, QSize, Qt, QTimer
from PySide6.QtGui import QIcon, QKeySequence, QShortcut
from PySide6.QtWidgets import (QApplication, QDialog, QFrame, QHBoxLayout, QLabel, QLineEdit, QMainWindow, QMessageBox,
                               QPushButton, QScrollArea, QSizePolicy, QSplitter, QStackedWidget, QVBoxLayout, QWidget)

from . import (APP_NAME, VERSION, adminsession, appicons, backend, dropzone, finished, host, operations, pkagent, presence,
               protect, retired, question, report, repostate, trust, unneeded, webkeep, websources, winstate)
from .i18n import _, ngettext, pgettext
from .pages.adminband import AdminBand
from .pages.apps import AppsPage
from .pages.computer import ComputerPage
from .pages.flatpak import FlatpakPage
from .pages.keys import KeysPage
from .pages.packages import PackagesPage
from .pages.programs import ProgramsPage
from .pages.repos import ReposPage
from .pages.sources import SourcesPage
from .pages import donow
from .pages import remote as remotepage
from .pages import report as reportpage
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
from .runner import SESSION_HELPER, Runner, helper_at_least, helper_path, helper_version
from .settings import Settings
from .updatejob import from_simulation
from .simulation import (SimulationDialog, locked_out, merge_results, parse_dry_run, summary_lines,
                         why_not_simulated)
from .tasks import run_async
from .terminal import TerminalPanel
from .style import BLUE, GREEN, ORANGE, RED
from .txqueue import (PKG_KINDS, REVIEW_GROUP_FROM, Action, Needs, TxQueue, describe_actions, grouped,
                      installed_names, is_file_target, pkg_ident, quoted, repo_info, repo_name, step_actions)
from .ui import (FlowLayout, announce, error_box, focus_chain, icon, info_box, install_focus_rings, mono, name_views, plain,
                 take_out, tip_text)

EMPTY_TERMINAL = _("zypper's own output appears here while it works.")
REPORT_WAIT = 4000  # ms: the report of a problem does not wait longer for another computer


def version_on_disk():
    """The VERSION of the Zypp Desk files on disk now (updating the package replaces them), or None."""
    try:
        text = Path(__file__).with_name("__init__.py").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    m = re.search(r'^VERSION\s*=\s*"([^"]+)"', text, re.M)
    return m[1] if m else None


def _unique_keys(*keys):
    """The key sequences of a shortcut, each one once (a QKeySequence, or a standard key with all its sequences)."""
    out = []
    for k in keys:
        for seq in (QKeySequence.keyBindings(k) if isinstance(k, QKeySequence.StandardKey) else [k]):
            if not seq.isEmpty() and seq not in out:
                out.append(seq)
    return out


def and_list(names):
    """'a', 'a and b', 'a, b and c'."""
    names = list(names)
    if len(names) < 2:
        return "".join(names)
    return _("{list} and {last}").format(list=", ".join(names[:-1]), last=names[-1])


def number(n):
    """A count in the user's own format: '1.803' in Catalan, '1,803' in English."""
    return QLocale().toString(int(n))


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
    """Taking out a change that other prepared changes need: says what would fail, and offers
    to take them all out, only this one, or to keep it. "Keep it prepared" is the default (Enter, Escape)."""

    def __init__(self, parent, action, deps, actions, installed=None):
        super().__init__(parent)
        self.result_key = None
        self.setModal(True)
        k = action.kind
        title = {"key-import": _("Take the key out of the prepared changes?"),
                 "repo-add": _("Take the repository out of the prepared changes?")}.get(
            k, _("Take this prepared change out?"))
        self.setWindowTitle(title)
        if k == "key-import":
            repos = [d.opts.get("name") or d.target for d in deps if d.kind == "repo-add"]
            if repos:
                lead = ngettext("Without this key, zypper will not trust the repository {repos}. These prepared "
                                "changes need it:",
                                "Without this key, zypper will not trust the repositories {repos}. These prepared "
                                "changes need it:", len(repos)).format(repos=", ".join(quoted(r) for r in repos))
            else:
                lead = _("Without this key, what it signed cannot be checked. These prepared changes need it:")
        elif k == "repo-add":
            lead = _("Without this repository, these prepared changes would fail:")
        else:
            lead = _("These prepared changes need it and would fail without it:")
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
        b_keep = QPushButton(_("Keep it prepared"))
        b_all.setToolTip(_("Takes it out of the prepared changes, and what needs it too. Nothing has been done yet, "
                           "so nothing is undone."))
        b_one.setToolTip(_("Takes only this one out of the prepared changes. What needs it stays, and may then fail "
                           "when you press “Do it now…”."))
        b_keep.setToolTip(_("Changes nothing: the prepared changes stay as they are."))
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
    """What is in the queue (the prepared changes), change by change: numbered in the order they run, each with
    its own button to take it out, nothing selected, and what each change needs from an earlier one. Many changes
    of one kind (installs, updates, removals…) are one row with "Show them" and one button, so that a queue of
    thousands of packages opens at once. Taking out a change that others need asks first
    (TakeOutDialog). Close is the default button: Enter never takes anything out of the queue. "Do it now…" closes
    the window and asks the Apply question (apply_requested)."""

    def __init__(self, queue, parent=None, catalog=None):
        super().__init__(parent)
        self.queue = queue
        self.catalog = catalog or {}
        self.apply_requested = False
        # while a row's own question is open, a change of the queue (a download that ends) does not draw the rows
        # again: that would delete the button whose click is still being handled
        self._holding = 0
        self._pending = False
        self.setWindowTitle(_("Prepared changes"))
        self.resize(760, 560)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(20, 18, 20, 14)
        outer.setSpacing(10)
        title = question.label(_("Prepared changes"), bold=True)
        tf = title.font()
        tf.setPointSizeF(tf.pointSizeF() * 1.35)
        title.setFont(tf)
        outer.addWidget(title)
        outer.addWidget(question.label(_("Nothing has changed yet. Taking out a prepared change only leaves it out: "
                                         "it undoes nothing."), muted=True))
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
        self.b_empty = QPushButton(_("Take them all out"), self)
        self.b_empty.setAutoDefault(False)
        self.b_empty.setToolTip(_("Takes every change out. Nothing has been done yet, so nothing is undone."))
        self.b_empty.clicked.connect(self.queue.clear)
        self.b_close = QPushButton(_("Close"), self)
        self.b_close.setDefault(True)
        self.b_close.setToolTip(_("Closes this window. What you prepared stays in the bar at the bottom."))
        self.b_close.clicked.connect(self.reject)
        self.b_apply = QPushButton(_("Do it now…"), self)
        self.b_apply.setToolTip(_("Asks first, then makes the prepared changes (with the administrator password)."))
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
            v.addWidget(question.label(_("No prepared changes."), muted=True))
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
        b = _small_button(_("✕ Take it out") if len(members) == 1 else _("✕ Take them out"))
        b.setToolTip(_("Takes it out of the prepared changes. Nothing has been done yet, so nothing is undone."))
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


class _SideButtons(QObject):
    """The "back" and "forward" buttons of a mouse, wherever the pointer is, as ‹ and › (and as in a web browser). The
    filter is on the native window: it sees only what the window itself gets, before any list takes the click."""
    def __init__(self, win):
        super().__init__(win)
        self.win = win

    def eventFilter(self, _obj, ev):
        if ev.type() in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonDblClick):
            go = {Qt.MouseButton.BackButton: self.win.go_back,
                  Qt.MouseButton.ForwardButton: self.win.go_forward}.get(ev.button())
            if go is not None:
                if QApplication.activeModalWidget() is None:
                    go()
                return True
        return False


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
        # while root mode is open only the person at this window uses it (presence.py)
        self.presence = presence.Watch(QApplication.instance())
        self._screen_lock = presence.ScreenLock(self)
        self._screen_lock.locked.connect(self._screen_locked)
        self._close_admin_after = False  # the screen was locked while something ran
        self._on_done = None
        self._starting = False  # inside self.runner.run(): a run that ends at once is answered a moment later
        self._finish_pending = False
        self._held = False  # an update between two of its runs (hold)
        self._helper_there = None  # the version of the other computer's helper, once it is known (_helper_checked)
        self._admin_mode_waits = False  # a new way of asking for the password, chosen while something runs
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
        self._reporting, self._report_left = False, ("", [])
        self._promise = self._queue_facts = None  # what a window has just said would happen (run_as_said)
        self._job_timer = QTimer(self)
        self._job_timer.setSingleShot(True)
        self._job_timer.setInterval(finished.QUIET_MS)
        self._job_timer.timeout.connect(self._job_check)
        self._terminal_used = False
        self._idle_title = None  # the window's title before a run: it says the progress while the run works
        self.icon_catalog = {}

        # ------------------------------------------------ pages
        page_classes = [HomePage, ProgramsPage, AppsPage, PackagesPage, UpdatesPage, FlatpakPage, SourcesPage,
                        ReposPage, KeysPage, ServicesPage, WebSourcesPage, ScriptsPage, ComputerPage, LocksPage,
                        LocalesPage, HistoryPage, MaintenancePage, DriversPage, SettingsPage, ExpertPage, HelpPage,
                        AboutPage]
        self.terminal = TerminalPanel(self)
        self.terminal.view.fold = self.settings["fold_repeated_lines"]
        self.pages = {}
        self.stack = QStackedWidget(self)
        self._wrap = {}
        for cls in page_classes:
            p = cls(self)
            self.pages[cls.key] = p
            name_views(p, p.title)
            # each page scrolls on its own when the window is smaller than it (a laptop screen, a big font):
            # the queue bar with Apply must always stay visible
            sa = QScrollArea(self)
            sa.setWidgetResizable(True)
            sa.setFrameShape(QFrame.Shape.NoFrame)
            sa.setFocusPolicy(Qt.FocusPolicy.NoFocus)  # not a stop of Tab: the wheel and its bar still scroll it
            sa.setWidget(p)
            self._wrap[cls.key] = sa
            self.stack.addWidget(sa)
        # when what is known about the programs from the web changes, the list of updates looks again
        self.pages["websources"].sources_changed.connect(self.pages["updates"]._web_changed)

        install_focus_rings()  # the lists show the keyboard focus on their current row (ui._RowRing)

        # ------------------------------------------------ the frame (2.0): no sidebar. At the top the places, under
        # them how the computer is; in a place, its sections; at the bottom the prepared changes, always in sight
        from .pages import frame
        self.frame = frame
        # way 2: the pages about files of this computer do not apply to the other one (grey, with the reason)
        self.unavailable = {"websources", "scripts"} if self.remote_mode == "ssh" else set()
        self.switcher = remotepage.Switcher(self, compact=True)
        self.topbar = frame.TopBar(self, self.switcher, self)
        self.topbar.place_chosen.connect(self.go_place)
        self.topbar.back.connect(self.go_back)
        self.topbar.forward.connect(self.go_forward)
        self.statusline = frame.StatusLine(self)
        self.statusline.set_targets(self.go_place)
        self.status_lbl = self.statusline.manager
        self._idle_status = None  # what the package manager chip said before a run: back at once when it ends
        self.term_toggle = self.statusline.term
        # checked exactly while the terminal shows (its words say what a click does); a click also keeps the choice
        # in the setting "show_terminal". It shows the first time something runs, or when asked
        self.term_toggle.setChecked(False)
        self.term_toggle.toggled.connect(self._toggle_terminal)
        self._current = None
        self._history, self._ahead = [], []  # the pages seen before and after, for ‹ and ›
        self._side_buttons = None
        self._last_in_place = {}  # the section last open in each place: a place opens where you left it
        self._left_on = {}  # the control that had the keyboard on each page when it was left

        # ------------------------------------------------ header, terminal
        # a place with several sections: their pills at the left; with one, its title. The page's buttons at the
        # right; when there is no room, the pills and the buttons wrap onto more lines instead of making the
        # window wider
        self.page_title = ElidedLabel(self)
        f = self.page_title.font()
        f.setBold(True)
        f.setPointSizeF(f.pointSizeF() * 1.25)
        self.page_title.setFont(f)
        self.page_icon = QLabel(self)
        self.sections = frame.Sections(self)
        self.sections.chosen.connect(self.go)
        header = self.header = QWidget(self)
        header.setObjectName("pageheader")
        header.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.actions_host = QWidget(header)
        self.actions_box = FlowLayout(self.actions_host, right=True)
        hh = QHBoxLayout(header)
        hh.setContentsMargins(14, 8, 10, 8)
        hh.addWidget(self.page_icon)
        hh.addWidget(self.page_title, 1)
        hh.addWidget(self.sections, 1)
        # a page's own filters (Page.header_filters: pills such as "All", "Repositories (46)"…) take the place of
        # its title at the left
        self.filters_host = QWidget(header)
        self.filters_box = FlowLayout(self.filters_host, spacing=6)
        hh.addWidget(self.filters_host, 1)
        hh.addWidget(self.actions_host)
        # the row is as tall as a button also when the page has none in it: the title and what is under it do not
        # move up and down from one page to the next
        probe = QPushButton(icon("list-add"), "Xg")
        hh.addStrut(probe.sizeHint().height())
        probe.deleteLater()

        self.split = QSplitter(Qt.Orientation.Vertical, self)
        self.split.addWidget(self.stack)
        self.split.addWidget(self.terminal)
        self.split.setStretchFactor(0, 3)
        self.split.setStretchFactor(1, 2)
        # neither folds away when the line between them is dragged too far: a terminal folded to 0 px could not
        # be brought back with "Show the terminal"
        self.split.setCollapsible(0, False)
        self.split.setCollapsible(1, False)
        self.terminal.hide_requested.connect(lambda: self.term_toggle.setChecked(False))
        self.terminal.setVisible(False)

        central = QWidget(self)
        rv = QVBoxLayout(central)
        rv.setContentsMargins(0, 0, 0, 0)
        rv.setSpacing(0)
        self.setCentralWidget(central)
        rv.addWidget(self.topbar)
        # another computer: which one, always in sight
        self.remote_band = remotepage.RemoteBand(self, central) if self.remote_mode else None
        if self.remote_band is not None:
            rv.addWidget(self.remote_band)
        # the administrator is open (adminsession.py): a red band, and a red frame round the window
        self.admin_band = AdminBand(self, central)
        rv.addWidget(self.admin_band)
        rv.addWidget(self.statusline)
        rv.addWidget(header)
        # while something runs: what it does, its phases and how long, also with the terminal hidden; at the top,
        # with boxes like the routine's on Updates (hidden there while the routine's own boxes show the run)
        self.workstrip = WorkStrip(self.runner, central)
        self.workstrip.progress.connect(self._work_progress)
        rv.addWidget(self.workstrip)
        # after a change that touched packages: what it did, "Show what it did" and "Undo…"
        from .pages.operations import OperationBand
        self.op_band = OperationBand(self, central)
        rv.addWidget(self.op_band)
        rv.addWidget(self.split, 1)
        # the prepared changes (the queue), at the bottom from side to side (pages/prepared.py)
        from .pages.prepared import PreparedBar
        self.prepared = PreparedBar(self, central)
        rv.addWidget(self.prepared)
        self.qbar = self.prepared
        self.q_title, self.q_summary = self.prepared.q_title, self.prepared.q_summary
        self.b_review, self.b_sim, self.b_apply = self.prepared.b_review, self.prepared.b_sim, self.prepared.b_apply
        self.b_stop, self.b_clear = self.prepared.b_stop, self.prepared.sheet.b_clear

        # ------------------------------------------------ wiring
        self.runner.output.connect(self.terminal.view.feed)
        self.runner.note.connect(self._note)
        self.runner.finished.connect(self._finished)
        self.runner.password_needed.connect(self._remote_password)
        self.runner.admin_changed.connect(self._admin_changed)
        self._admin_was = False
        self.apply_admin_mode()
        self.queue.changed.connect(self._queue_changed)
        self._queue_changed()
        QShortcut(QKeySequence("Ctrl+F"), self, activated=lambda: (self.go("programs"),
                                                                   self.pages["programs"].focus_search()))
        # (the focus too: from the bar of the prepared changes it stayed on "Do it now…", with the help in sight)
        QShortcut(QKeySequence(QKeySequence.StandardKey.HelpContents), self,
                  activated=lambda: (self.go("help"), self._focus_page("help")))
        # the places: Alt+0 ("What do you want to do?"), Alt+1…5; Ctrl+K the search; Alt+← and Alt+→ back and
        # forward. One shortcut for each, with every key it has: two shortcuts with the same key (Alt+← is also
        # the system's "Back") would cancel each other and do nothing
        for key, _name, _ic, _pages, alt in frame.PLACES:
            QShortcut(QKeySequence(f"Alt+{alt}"), self, activated=lambda k=key: self.go_place(k, keyboard=True))
        QShortcut(QKeySequence("Ctrl+K"), self, activated=self.focus_search)
        # F6 and Shift+F6: from zone to zone (the top row, the page, the status line and terminal, the bar of the
        # prepared changes), as in Dolphin or a web browser; never a change
        QShortcut(QKeySequence("F6"), self, activated=lambda: self.jump_zone(True))
        QShortcut(QKeySequence("Shift+F6"), self, activated=lambda: self.jump_zone(False))
        for keys, slot in (((QKeySequence("Alt+Left"), QKeySequence.StandardKey.Back),
                            lambda: self.go_back(keyboard=True)),
                           ((QKeySequence("Alt+Right"), QKeySequence.StandardKey.Forward),
                            lambda: self.go_forward(keyboard=True))):
            sc = QShortcut(self)
            sc.setKeys(_unique_keys(*keys))
            sc.activated.connect(slot)
        # F5: the button "Look for new updates" of Updates, from anywhere
        QShortcut(QKeySequence("F5"), self, activated=self.look_for_updates)
        self.kept = winstate.Keeper(self)  # the size of the window and its lists, as you left them
        # a file dropped on the window opens (this computer's: a window that looks after another one takes none)
        self.drop_zone = None if self.remote_mode == "ssh" else dropzone.DropZone(self, self.open_files)
        self.status_timer = QTimer(self)
        self.status_timer.timeout.connect(self.update_status)
        self.status_timer.start(30000)
        self.update_status()
        run_async(appicons.load_catalog, on_done=self._catalog_loaded)
        self._refresh_pkgs()  # (update_status already started it: then nothing more)
        run_async(websources.clean_downloads, on_done=lambda _r, _e: self._keep_web())
        self.go("home")
        # at the start the keyboard is in the search of "What do you want to do?" (it says "type a few letters")
        home_field = getattr(self.pages["home"], "search", None)
        if home_field is not None:
            home_field.setFocus(Qt.FocusReason.OtherFocusReason)
        self.terminal.view.note(EMPTY_TERMINAL, "info")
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
        if self.settings.kept_as:
            QTimer.singleShot(500, self._warn_lost_settings)
        self.settings.on_unsaved = lambda why: QTimer.singleShot(0, lambda: self._warn_unsaved_settings(why))

    # ------------------------------------------------ navigation
    def go(self, key, run_routine=False, _nav=False):
        if key in getattr(self, "unavailable", ()):
            return
        page = self.pages[key]
        frame = self.frame
        place = frame.PLACE_OF.get(key, "home")
        sheet = getattr(getattr(self, "prepared", None), "sheet", None)
        if sheet is not None and sheet.isVisible():
            sheet.close_sheet()  # (a shortcut with the sheet open: the page would change under its shade)
        if self._current is not None and self._current != key:
            # where the keyboard was on the page that goes: Alt+← comes back there (to the link that was followed)
            fw, wrap = self.focusWidget(), self._wrap.get(self._current)
            if fw is not None and wrap is not None and wrap.isAncestorOf(fw) and shiboken6.createdByPython(fw):
                self._left_on[self._current] = fw
            else:
                self._left_on.pop(self._current, None)
        if not _nav and self._current is not None and self._current != key:
            self._history.append(self._current)
            del self._history[:-60]
            self._ahead.clear()
        self._current = key
        self._last_in_place[place] = key
        self.topbar.set_current(place)
        self.topbar.set_history(bool(self._history), bool(self._ahead))
        several = len(frame.SECTIONS.get(place, ())) > 1
        self.sections.set_place(place, key)
        self.sections.setVisible(several)
        # "What do you want to do?" says it in big letters itself: no header there
        self.page_title.setVisible(not several and key != "home")
        self.page_icon.setVisible(not several and key != "home")
        self.header.setVisible(key != "home")
        self.stack.setCurrentWidget(self._wrap[key])
        self.page_title.set_full_text(page.title)
        self.page_title.setToolTip(page.title)
        # the whole title, unless it is very long: the buttons wrap first
        cap = self.page_title.fontMetrics().averageCharWidth() * 24
        self.page_title.setMinimumWidth(min(self.page_title.sizeHint().width(), cap))
        self.page_icon.setPixmap(frame.place_pixmap(page.icon_name, 24, "package-x-generic"))
        while self.actions_box.count():
            w = self.actions_box.takeAt(0).widget()
            if w:
                take_out(w)
        for w in page.header_actions():
            self.actions_box.addWidget(w)
        self.actions_box.invalidate()  # (a FlowLayout: the lines are worked out again for the new buttons)
        while self.filters_box.count():
            w = self.filters_box.takeAt(0).widget()
            if w:
                take_out(w)
        filters = list(page.header_filters())
        for w in filters:
            self.filters_box.addWidget(w)
        self.filters_box.invalidate()
        self.filters_host.setVisible(bool(filters))
        if filters:
            self.page_title.setVisible(False)
            self.page_icon.setVisible(False)
        page.activated()
        if run_routine and key == "updates":
            # the tray and the command line: the same as the green button, which asks first when some rows of
            # Updates are unticked (the routine updates everything)
            (getattr(page, "update_everything", None) or page.run_routine)()

    def show_program(self, name):
        """Programs with this name searched (the links "Show it in Programs" of every place)."""
        self.go("programs")
        if name:
            self.pages["programs"].search(name)

    def show_repo(self, repo, name=""):
        """Programs with everything a repository has (and name in its search field)."""
        self.go("programs")
        self.pages["programs"].open_repo(repo, name)

    def show_list(self, key):
        """Programs with one of its lists: "orphaned", "unneeded", "recommended", "suggested", "retracted"."""
        self.go("programs")
        self.pages["programs"].open_list(key)

    def go_place(self, place, keyboard=False):
        """A place of the top row: the section last open in it, else its first one. The place you are in, chosen
        again: the page goes back to its start (its search emptied: clear_search, when it has one). keyboard (a
        shortcut, or the place pressed with Space or Enter): the focus goes to the first control of the page."""
        keys = [k for k in self.frame.SECTIONS.get(place, ()) if k not in self.unavailable]
        if not keys:
            return
        fw = QApplication.focusWidget()
        keyboard = keyboard or (fw is not None and self.topbar.isAncestorOf(fw))
        again = self._current is not None and self.frame.PLACE_OF.get(self._current) == place
        key = self._last_in_place.get(place)
        key = key if key in keys else keys[0]
        self.go(key)
        page = self.pages[key]
        if again and callable(getattr(page, "clear_search", None)):
            page.clear_search()
        elif keyboard:
            self._focus_page(key)

    def go_back(self, keyboard=False):
        while self._history:
            key = self._history.pop()
            if key in self.pages and key not in self.unavailable:
                if self._current is not None:
                    self._ahead.append(self._current)
                self.go(key, _nav=True)
                if keyboard:
                    self._focus_back(key)
                return

    def go_forward(self, keyboard=False):
        while self._ahead:
            key = self._ahead.pop()
            if key in self.pages and key not in self.unavailable:
                if self._current is not None:
                    self._history.append(self._current)
                self.go(key, _nav=True)
                if keyboard:
                    self._focus_back(key)
                return

    def _focus_back(self, key):
        """Back on a page with the keyboard: the focus where it was when the page was left, if that is still there."""
        was = self._left_on.pop(key, None)
        if was is not None and shiboken6.isValid(was) and was.isVisible() and was.isEnabled():
            if not was.hasFocus():
                was.setFocus(Qt.FocusReason.OtherFocusReason if isinstance(was, QLineEdit)
                             else Qt.FocusReason.ShortcutFocusReason)
            return
        self._focus_page(key, only_if_lost=True)

    def _focus_page(self, key, only_if_lost=False):
        """The keyboard on the first control of a page (its search field when it has one). only_if_lost: only when
        the focus is nowhere useful (no widget, a hidden one, or the page's frame)."""
        if only_if_lost:
            fw = QApplication.focusWidget()
            if fw is not None and fw.isVisible() and fw not in self._wrap.values():
                return
        page = self.pages[key]
        if key == "home":
            field = getattr(page, "search", None)
            if field is not None:
                field.setFocus(Qt.FocusReason.ShortcutFocusReason)
                return
        own = getattr(page, "focus_search", None) or getattr(page, "focus_first", None)
        if callable(own) and own() is not False:  # (False: nothing special now, the first control)
            return
        stops = self._tab_stops()
        for place in (self._wrap[key], self.header):  # a page with nothing to reach (no locks): the buttons of its header
            for w in stops:
                if place.isAncestorOf(w):
                    if w.hasFocus():
                        w.clearFocus()  # it got it as the page was shown: again, or its frame is not drawn
                    w.setFocus(Qt.FocusReason.ShortcutFocusReason)  # (Breeze draws the frame at once only with this one)
                    now = QApplication.focusWidget()
                    if now is not None and now.isVisible() and place.isAncestorOf(now):
                        return

    # ------------------------------------------------ the order of Tab
    def _tab_stops(self):
        """Every control of the window that Tab can reach now, in the order of the focus chain (the order they were
        made): visible, enabled, and taking the focus from Tab. A control that hands its focus to another one (a tab
        widget to its tab bar) is there too: moving to it may not move the focus, and then Tab goes on to the next.
        (Never focusProxy() here, nor the chain by hand: see ui.focus_chain.)"""
        flag = (Qt.FocusPolicy.TabFocus
                if QApplication.styleHints().tabFocusBehavior() == Qt.TabFocusBehavior.TabFocusAllControls
                else Qt.FocusPolicy.StrongFocus)
        fv = flag.value
        # the cheap test first: most of the chain is on the pages that are not shown
        return [w for w in focus_chain(self) if w.isVisibleTo(self) and (w.focusPolicy().value & fv) == fv
                and w.isEnabled() and w.window() is self]

    def _tab_regions(self):
        """The parts of the window in the order Tab visits them: the top row, the band of another computer, the
        page's header, the work strip, the band after a change, the page, "Show the terminal" (with the status
        line), the terminal, the prepared changes. While the sheet of the prepared changes is open: only the sheet
        and the bar under it (the rest is under its shade). sort: the controls in the order they are on the screen
        (top to bottom, left to right) instead of the order they were made."""
        sheet = self.prepared.sheet
        if sheet.isVisible():
            return [(sheet, False), (self.prepared, True)]
        regions = [(self.topbar, True)]
        if self.remote_band is not None:
            regions.append((self.remote_band, True))
        regions += [(self.admin_band, True), (self.header, True), (self.workstrip, False), (self.op_band, False)]
        wrap = self._wrap.get(self._current)
        if wrap is not None:
            regions.append((wrap, False))
        regions += [(self.statusline, True), (self.terminal, False), (self.prepared, True)]
        return regions

    def _zones(self):
        """The zones F6 goes through, in order, each a list of (region, by_place) as in _tab_regions: the top row
        (with the band of another computer), the page (its header, the work strip, the band after a change, the
        page itself), the status line with the terminal, the bar of the prepared changes. While the sheet of the
        prepared changes is open: the sheet and the bar."""
        sheet = self.prepared.sheet
        if sheet.isVisible():
            return [[(sheet, False)], [(self.prepared, True)]]
        top = [(self.topbar, True)]
        if self.remote_band is not None:
            top.append((self.remote_band, True))
        page = [(self.header, True), (self.workstrip, False), (self.op_band, False)]
        wrap = self._wrap.get(self._current)
        if wrap is not None:
            page.append((wrap, False))
        return [top, [(self.admin_band, True)], page, [(self.statusline, True), (self.terminal, False)],
                [(self.prepared, True)]]

    def _zone_stops(self, zone, stops):
        out = []
        for region, by_place in zone:
            if region is None or not region.isVisible():
                continue
            inside = [w for w in stops if region.isAncestorOf(w)]
            if by_place:
                def where(w, r=region):
                    p = w.mapTo(r, w.rect().center())
                    return (p.y() // 16, p.x())
                inside.sort(key=where)
            out += inside
        return out

    def jump_zone(self, forward=True):
        """F6 (Shift+F6 back): the keyboard to the next zone that has something to reach, on its first control (the
        page: its search or first control, as Alt+1…5 do). It only moves the focus."""
        try:
            stops = self._tab_stops()
            zones = self._zones()
            lists = [self._zone_stops(z, stops) for z in zones]
        except RuntimeError:  # (a widget being deleted)
            return
        fw = QApplication.focusWidget()
        here = next((i for i, (z, ws) in enumerate(zip(zones, lists))
                     if fw is not None and (fw in ws or any(r is not None and r.isVisible() and r.isAncestorOf(fw)
                                                            for r, _b in z))), None)
        n = len(zones)
        start = (here + (1 if forward else -1)) % n if here is not None else (0 if forward else n - 1)
        for k in range(n):
            i = (start + (k if forward else -k)) % n
            if not lists[i]:
                continue
            # the bar: on "Show them ▴" (never on the ✕ of a chip, where Space would take a change out)
            if zones[i] == [(self.prepared, True)]:
                b = getattr(self.prepared, "b_review", None)
                if b is not None and b.isVisible() and b.isEnabled():
                    b.setFocus(Qt.FocusReason.TabFocusReason)
                    if QApplication.focusWidget() is b:
                        return
            is_page = any(r is self._wrap.get(self._current) for r, _b in zones[i])
            if is_page and not self.prepared.sheet.isVisible():
                before = QApplication.focusWidget()
                self._focus_page(self._current)
                now = QApplication.focusWidget()
                if now is not None and now is not before and now.isVisible():
                    return
            for w in lists[i]:
                w.setFocus(Qt.FocusReason.TabFocusReason)
                now = QApplication.focusWidget()
                if now is not None and now.isVisible() and now is not fw:
                    return

    def focusNextPrevChild(self, next_):
        """Tab and Shift+Tab follow the screen: the top row, the page's header, the page, "Show the terminal", the
        terminal, the bar of the prepared changes (and round again). Inside the page, the page's own order. Qt also
        calls this when the widget with the focus is being hidden or disabled (a page changes, a button greys): then
        Qt's own way, untouched (the focus chain is changing under it)."""
        fw = QApplication.focusWidget()
        if (getattr(self, "_tabbing", False) or not hasattr(self, "prepared")
                or (fw is not None and (not fw.isVisible() or not fw.isEnabled() or fw.window() is not self))):
            return super().focusNextPrevChild(next_)
        self._tabbing = True
        try:
            return self._tab_to(next_)
        finally:
            self._tabbing = False

    def _tab_to(self, next_):
        try:
            stops = self._tab_stops()
            order = []
            for region, by_place in self._tab_regions():
                if region is None or not region.isVisible():
                    continue
                inside = [w for w in stops if region.isAncestorOf(w)]
                if by_place:
                    def where(w, r=region):
                        p = w.mapTo(r, w.rect().center())
                        return (p.y() // 16, p.x())
                    inside.sort(key=where)
                order += inside
        except RuntimeError:  # (a widget being deleted)
            return super().focusNextPrevChild(next_)
        if not order:
            return super().focusNextPrevChild(next_)
        fw = QApplication.focusWidget()
        n, d = len(order), (1 if next_ else -1)
        if fw in order:
            start = order.index(fw) + d
        else:
            # the focus is somewhere Tab does not stop (a click, a hidden page): the next stop in the focus chain
            # from there that is in the order; else the first (or last) one
            start = 0 if next_ else n - 1
            chain = focus_chain(self)
            if fw in chain:
                i = chain.index(fw)
                after = chain[i + 1:] + chain[:i]
                found = next((w for w in (after if next_ else reversed(after)) if w in order), None)
                if found is not None:
                    start = order.index(found)
        reason = Qt.FocusReason.TabFocusReason if next_ else Qt.FocusReason.BacktabFocusReason
        target = None
        for k in range(n):
            cand = order[(start + k * d) % n]
            cand.setFocus(reason)
            now = QApplication.focusWidget()
            # a control that hands the focus to the one that already had it, or to a hidden one: the next stop
            if now is not None and now is not fw and now.isVisible() and now.isEnabled():
                target = now
                break
        if target is None:
            if fw is not None and fw.isVisible():
                fw.setFocus(reason)
            return True
        # in sight: a control further down a page that scrolls
        parent = target.parentWidget()
        while parent is not None and parent is not self:
            if isinstance(parent, QScrollArea) and parent.widget() is not None and parent.widget().isAncestorOf(target):
                parent.ensureWidgetVisible(target, 20, 20)
            parent = parent.parentWidget()
        return True

    def focus_search(self):
        """Ctrl+K: "What do you want to do?" with its search field ready to type in."""
        self.go("home")
        field = getattr(self.pages["home"], "search", None)
        if field is not None:
            field.setFocus(Qt.FocusReason.ShortcutFocusReason)
            field.selectAll()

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
        if req.get("search"):  # (zypp-desk --search X) the search of "What do you want to do?", with X written
            self.focus_search()
            self.pages["home"].search.setText(str(req["search"]))
        if req.get("run_routine"):
            self.go("updates", run_routine=not self.working())
        files = [f for f in req.get("files") or [] if isinstance(f, str)]
        if files:
            QTimer.singleShot(0, lambda: self.open_files(files))

    def look_for_updates(self):
        """F5: Updates, and what its button "Look for new updates" does (while something runs, only the page)."""
        up = self.pages["updates"]
        self.go("updates")
        if not self.working() and up.look_btn.isEnabled():
            up.look_for_new()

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
            self.pages["programs"].refresh_icons()
            self.pages["updates"].refresh_icons()

    def set_badge(self, key, text):
        """A number after a section's name (for example, new versions found); the updates' also on their place in
        the top row."""
        self.sections.set_badge(key, text)
        if key == "updates":
            self.topbar.set_badge("updates", text)

    def show_terminal(self):
        """Bring the terminal in (a download or a run writes there). The setting does not change: only a click on
        "Show the terminal" (or the switch in Settings) does."""
        self._terminal_used = True
        self._set_terminal(True)

    def _set_terminal(self, on):
        """Show or hide the terminal, and keep "Show/Hide the terminal" saying what a click does."""
        t = self.term_toggle
        if t.isChecked() != on:
            t.blockSignals(True)
            t.setChecked(on)
            t.blockSignals(False)
        self.statusline._term_text(on)
        self.terminal.setVisible(on)
        if on:
            QTimer.singleShot(0, self._terminal_room)

    def _terminal_room(self):
        """A terminal that shows has some height (the line between it and the page may have been dragged down)."""
        if not shiboken6.isValid(self) or not self.terminal.isVisible():
            return
        sizes = self.split.sizes()
        total = sum(sizes)
        if total and sizes[1] < 90:
            self.split.setSizes([int(total * 0.62), total - int(total * 0.62)])

    def _toggle_terminal(self, on):
        """A click on "Show/Hide the terminal" (or the switch in Settings, or the terminal's own ✕): shown or
        hidden now, and remembered."""
        if on:
            self._terminal_used = True  # asked for: show it, even empty
        self.terminal.setVisible(on)
        if on:
            QTimer.singleShot(0, self._terminal_room)
        self.settings["show_terminal"] = on
        self.settings.save()

    # ------------------------------------------------ running
    def working(self):
        """True while something runs, or is about to: the list of installed packages before it is being read, or an
        update is between two of its runs (hold)."""
        return self.runner.busy or self._finish_pending or self._before is not None or self._held

    def hold(self, on):
        """An update between two of its runs (pages/updates.py): a program from the web is being downloaded, or what is
        no longer needed is being looked at. It is still the same job: nothing else starts meanwhile, the window does
        not close, and "Stop now" stays and stops it. The update lets go just before its next run."""
        if self._held == bool(on):
            return
        self._held = bool(on)
        if not self._held:
            self.presence.ended()  # its next run belongs to the same job
            if self._close_admin_after:
                QTimer.singleShot(int(presence.NEXT * 1000), self, self._close_admin_when_free)
        self._set_busy(self._held)

    def run(self, steps, title, on_done=None):
        """Run the steps now, with their output in the terminal. on_done(ok) is called when they end, always
        after run() has returned (also when they end at once, for example without the helper)."""
        if self.working():
            QMessageBox.information(self, APP_NAME, _("Wait until the current command finishes."))
            return False
        asked_here = self.presence.allows() or not any(st.root for st in steps)
        if not asked_here:
            # another program can press the buttons of a window, but not use its keyboard nor its mouse: neither root
            # mode nor the few minutes polkit remembers the password are for what starts that way
            self.runner.close_admin()
            for st in steps:
                if st.root:
                    st.trust = st.trust or trust.NOBODY
        self._job_add(steps, title)
        self._terminal_used = True
        # zypper's output goes to the terminal: it shows (also when you hid it before; the setting stays as it
        # is); a run whose output is only read by the window shows it only when the setting says so
        if self.settings["show_terminal"] or not any(s.capture for s in steps):
            self._set_terminal(True)
        self.terminal.set_title(title)
        self.terminal.notes.hide()
        if not asked_here and adminsession.STATE.mode != "each":
            self.terminal.view.note(_("This was not confirmed with the keyboard or the mouse in this window: it asks for "
                                      "the password again."), "info")
        self._run_start = self.terminal.view.document().blockCount()
        self._on_done = on_done
        self._op = None
        self._set_busy(True)
        self.workstrip.begin(steps, title)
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
                self.admin_band.look()  # (it could not know yet, in _set_busy)
                return True
        self._start(steps)
        self.admin_band.look()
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
        self.presence.ended()
        self._set_busy(False)
        if self._close_admin_after:
            QTimer.singleShot(int(presence.NEXT * 1000), self, self._close_admin_when_free)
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
            if any(retired.is_ours(s) for s in self.runner.steps):  # the lock around the dup, as it was in the end
                op["commands"] = [s.display() for s in self.runner.steps if not (retired.is_ours(s) and s.idle)]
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
        if operations.changes_packages(self.runner.steps):
            self._keep_web()
        self.update_status()
        self._job_kick()

    def _keep_web(self):
        """The repository of the programs from the web has what is installed now (webkeep.py)."""
        run_async(webkeep.sync, dict(self.settings), on_done=lambda _r, _e: None)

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
            home = self.pages.get("home")
            if home is not None and home.loaded:  # "What do you want to do?" counts the packages
                home._programs_text()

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
        if not host.is_remote():  # gone, or installed now by you: not "came in as a dependency" any more
            unneeded.forget(self.settings, removed={x[0] for kind in ("removed", "installed") for x in d[kind]})
        pending = getattr(self, "pending_undo", None)
        if pending and outcome == "done":
            touched = {x[0] for kind in ("removed", "installed", "changed") for x in d[kind]}
            if pending["names"] <= touched:
                operations.mark_undone(pending["id"], saved["id"])
                self.pending_undo = None
                history = self.pages.get("history")
                if history is not None and history.loaded and hasattr(history, "reload"):
                    history.reload()
        if job is not None:
            job.add_op(saved, before=op["before"], after=after)
            self._job_kick()
        if hasattr(self, "op_band"):
            whole = None
            if job is not None and len(job.ops) > 1 and job.before is not None and job.after is not None:
                whole = dict(operations.diff(job.before, job.after), n=len(job.ops))
            self.op_band.show_operation(saved, whole)

    def _finished_later(self, ok):
        self._finish_pending = False
        self._finished(ok)

    # ------------------------------------------------ the end of a job: the big notice
    def _job_add(self, steps, title):
        """A run starts: it belongs to the job running now, or starts one."""
        if self._job is None:
            self._job = finished.Job()
        if self._promise is not None:
            self._job.promised(*self._promise)
            self._promise = None
        self._job.add_run(steps, title)
        self._job_timer.stop()

    def run_as_said(self, facts, web, steps, title, on_done=None):
        """run(), after a window that said what would happen (facts, web: finished.Job.promised): the notice at the end
        compares it with what did."""
        self._promise = (facts, web)
        try:
            return self.run(steps, title, on_done=on_done)
        finally:
            self._promise = None

    def job_missed(self, name, why="", said=False):
        """Something this job was asked to update never got to a step (a program from the web whose file could not be
        had): the notice at the end says it. said: a window has said it already, so alone it needs no notice."""
        if self._job is None:
            self._job = finished.Job()
        self._job.missed.append((name, why, said))
        self._job_kick()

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
        if not (job.changed() or any(not said for _n, _w, said in job.missed)) \
                or not self.settings.get("finished_notice", True):
            return
        if job.cancelled():  # the password was not given: nothing started, as the run itself said
            return
        if job.left_open and not job.changed_anything():
            return  # you closed the window with the solutions: the page has said that it is for later
        if job.missed and all(said for _n, _w, said in job.missed) and not job.unanswered() \
                and job._outcome() == ("partial", None) \
                and not job.changed_anything():
            return  # nothing else changed, and a window has said why already (or you did not accept the file)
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

    def _typing(self):
        """The text of the field that is being written in, in this window; None: in none."""
        fw = QApplication.focusWidget()
        if not self.isActiveWindow() or not isinstance(fw, QLineEdit) or fw.isReadOnly() or not fw.text():
            return None
        return fw.text()

    def _show_notice(self, job, info, apps, typed=None):
        """typed: what the field said a moment ago. While you write, the notice waits: it would take the letters."""
        now = self._typing()
        if typed is not None and self._job is not None:
            return  # something else has begun meanwhile: its own notice will come (the band already says what was done)
        if now is not None and now != typed or typed is not None and self._job_busy():
            now = now or ""
            QTimer.singleShot(1500, self, lambda: self._show_notice(job, info, apps, now))
            return
        from .pages.operations import OperationsDialog
        buttons = []
        # the job's biggest change: the update, not the removal of what is no longer needed after it
        big = max(job.ops, key=lambda o: sum(len(o.get(k) or []) for k in ("changed", "installed", "removed")),
                  default=None)
        if big is not None:
            buttons.append(("show", _("Show what it did"), _("Opens the list of Zypp Desk's changes, with “Undo…”."),
                            lambda: OperationsDialog.open(self, self, select=big["id"])))
        if info.get("key_refused"):  # (it only opens a window: the key, with its fingerprint)
            buttons.append(("key", _("Look at the key…"), tip_text(
                _("Shows the key of {name} with its fingerprint, in Sources. Nothing is imported yet.").format(
                    name=info["key_refused"][0])),
                            lambda name=info["key_refused"][0]: self.look_at_key(name)))
        if info["kind"] == "error" or info.get("failed") is not None:
            buttons.append(("copy", _("Copy it to ask for help"), _(
                "Copies the versions, the repositories, the command and what it said, with your name and folders covered: "
                "what they ask you for in a forum. Nothing is sent."),
                            lambda b: self.copy_for_help(self._report_about(info.get("failed")), b)))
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
        about = self._report_about(info.get("failed"))
        dlg = finished.FinishedDialog(self, info, buttons, apps, report=lambda: self.report_problem(about))
        self._notice = dlg
        question.deaf_at_first(dlg)  # Space on its way to a list or a button under it would press "OK"
        dlg.show()
        dlg.raise_()
        if not self.isActiveWindow():  # it worked in the background: Plasma says it too
            from .tray import DBusNotifier, notify_icon_name
            if self._notifier is None:
                self._notifier = DBusNotifier(self)
            self._notifier.send(info["title"], info["when"], [], notify_icon_name())
        dlg.activateWindow()

    def look_at_key(self, name):
        """“Look at the key…” of a notice or of Updates: Sources, with the key of this repository (as zypper named it)."""
        self.go("sources")
        self.pages["sources"].look_at_key(name)

    def _show_terminal_end(self):
        # shown for the end of a run: the toggle follows, the setting stays as the user left it
        self._terminal_used = True
        self._set_terminal(True)
        bar = self.terminal.view.verticalScrollBar()
        bar.setValue(bar.maximum())

    def _report_about(self, step=None):
        """What a report opened now is about: (the end of the terminal, the command, its exit code). step: the one that
        failed, when it is known (others may have run after it)."""
        lines, block = [], self.terminal.view.document().lastBlock()
        while block.isValid() and len(lines) < 200:
            if block.text() != EMPTY_TERMINAL:
                lines.insert(0, block.text())
            block = block.previous()
        st = step or report.last_step(self.runner.steps)
        return lines, st.display() if st else None, st.code if st else None

    def copy_for_help(self, about, b):
        """What a forum asks for, in the clipboard (report.for_help). b: the button, which says when it is there."""
        words, b_ok = b.text(), lambda: shiboken6.isValid(b)
        b.setMinimumWidth(b.width())  # (its other words are shorter: nothing moves)
        b.setText(_("Copying…"))

        def ready(text, err):
            if err is None and text:
                QApplication.clipboard().setText(text)
            if b_ok():
                said = _("Copied ✓") if err is None and text else _("It could not be copied")
                b.setText(said)
                announce(b, said)
                QTimer.singleShot(3000, b, lambda: b.setText(words))
        run_async(report.for_help, *about, on_done=ready)

    def report_problem(self, about=None):
        """The window that writes a report for the authors of Zypp Desk (pages/report.py). It sends nothing. about: what
        a notice was about, when it opens from one (something else may have run since)."""
        if self._reporting:
            return
        self._reporting = True
        QApplication.setOverrideCursor(Qt.CursorShape.BusyCursor)
        args = (*(about or self._report_about()), report.last_error())
        first, typed = [], self._typing()  # the answer that came first; what a field said when it was asked for

        def ready(data, err):
            if first:
                return
            first.append(True)
            QApplication.restoreOverrideCursor()
            if err is not None:
                data = {"versions": f"{APP_NAME} {VERSION}", "command": "", "code": None, "error": [],
                        "error_time": "", "lines": [], "covered": []}
            self._open_report(data, typed)

        run_async(report.gather, *args, on_done=ready)
        # another computer that does not answer: without its versions
        QTimer.singleShot(REPORT_WAIT, self, lambda: first or run_async(report.gather, *args, True, on_done=ready))

    def _open_report(self, data, typed):
        """While another window asks something or you write in a field, it waits: it would take the letters (of a
        password too)."""
        now = self._typing()
        if QApplication.activeModalWidget() is not None or now != typed:
            QTimer.singleShot(700, self, lambda: self._open_report(data, now))
            return
        try:
            dlg = reportpage.ReportDialog(self, data, *self._report_left)
            dlg.exec()
            self._report_left = dlg.unsent()  # closed without wanting to: still there the next time
            dlg.deleteLater()
        finally:
            self._reporting = False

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
        question.deaf_at_first(box)
        box.show()

    def _set_busy(self, busy):
        self.prepared.set_busy(busy)
        if busy:
            self.statusline.set_chip(self.status_lbl, BLUE, _("Working…"))
        if not busy:
            # at once what it said before the run ("Working · 8 s" would stay until the status is read again,
            # in a thread); update_status() below corrects it a moment later if something changed
            color, text = self._idle_status or (GREEN, _("Package manager free"))
            self.statusline.set_chip(self.status_lbl, color, text)
            self.workstrip.end()
            if self._idle_title is not None:  # the title it had before the run
                self.setWindowTitle(self._idle_title)
                self._idle_title = None
            self._queue_changed()  # the queue may have changed while it ran
            self.update_status()  # the status line says how the computer is again, not "Working…"
        self.admin_band.look()

    def _work_progress(self, what, status, _fraction):
        """The work strip, once a second: the progress in the window's title (seen from the task bar and from
        other windows) and the time under the sidebar."""
        if not self.working():
            return
        if self._idle_title is None:
            self._idle_title = self._title
        parts = [APP_NAME, self.computer if self.remote_mode == "ssh" else None, what]
        self.setWindowTitle(" — ".join(p for p in parts if p))
        self.statusline.set_chip(self.status_lbl, BLUE, status)

    # ------------------------------------------------ queue
    def _queue_changed(self):
        """The bar at the bottom draws the prepared changes again itself (a moment later, once)."""
        self.prepared._redraw.start()

    def stop_now(self):
        """"Stop now": zypper finishes the package it is on and does no more (runner.stop_now). While the list
        of installed packages before a run is still being read, nothing has run yet, and nothing will."""
        if self._before is not None:
            self._before["stopped"] = True
            self.b_stop.setEnabled(False)
            self.b_stop.setText(_("Stopping…"))
            return
        if self._held:
            self.b_stop.setEnabled(False)
            self.b_stop.setText(_("Stopping…"))
            self.pages["updates"].stop_between_runs()
            return
        if not self.runner.busy:
            return
        st = self.runner.steps[self.runner.index] if 0 <= self.runner.index < len(self.runner.steps) else None
        at_once = self.runner.stop_now()
        self.b_stop.setEnabled(False)
        self.b_stop.setText(_("Stopping…"))
        if not at_once:
            text = _("This command cannot be interrupted safely: it ends, and nothing after it runs.")
        elif not self.runner.stop_sent:  # still being prepared, or the password is being asked
            text = _("Stopping: this step has not started, and it will not run.")
        elif st is not None and st.program == "zypper":
            text = _("Stopping: zypper finishes the package it is on and does no more.")
        else:
            text = _("Stopping: the command ends as soon as it can, and nothing after it runs.")
        self.terminal.view.note(text, "info")

    def review_queue(self):
        """Every prepared change, with its command (the sheet that opens up from the bar at the bottom)."""
        if len(self.queue):
            self.prepared.sheet.open_sheet()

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
            self.terminal.view.note(ngettext("{names} is no longer installed: it left the prepared changes.",
                                             "{names} are no longer installed: they left the prepared changes.",
                                             len(gone)).format(names=and_list(gone)), "info")

    def simulate_queue(self):
        self._drop_stale_removals()
        # what is simulated and shown is what will be applied: a snapshot of the queue at this moment
        snapshot = list(self.queue.actions)
        preview = self.queue.preview()
        sims = self.queue.simulation_steps()
        others = [s for s in self.queue.steps() if not s.args[1:2] or s.args[1] not in ("install", "remove", "update",
                                                                                       "refresh")]
        later = self.queue.not_simulable()
        if later:
            self.terminal.view.note(_("Not simulated, because their repository is only added or enabled when you "
                                      "press “Do it now…”: {list}").format(list=", ".join(a.target for a in later)),
                                    "info")
        if not sims:
            info_box(self, _("Simulate the prepared changes"),
                     _("Changes to repositories, signing keys, locks, languages, zypp.conf, Flatpak apps and "
                       "firmware cannot be simulated. These commands will run:") + "\n\n" + preview)
            return
        self.run(sims, _("Simulation of the prepared changes"),
                 on_done=lambda ok: self._simulated(sims, others, snapshot, preview))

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
        if locked_out(sims):  # not a problem of the changes: it only has to wait
            donow.tell_locked(self)
            return
        res = merge_results([parse_dry_run(st.output, source="zypper " + (st.args[2] if len(st.args) > 2 else ""),
                                           code=st.code) for st in sims])
        for line in summary_lines(res):
            self.terminal.view.note(line, "error" if res["problems"] and line.startswith(_("Problem: {text}").split("{")[0]) else "ok")
        dlg = SimulationDialog(res, preview, extra_steps=others, parent=self,
                               problem_note=_("A lock or an unlock you choose runs at once (a simulation only knows "
                                              "the locks that exist); the rest is prepared."),
                               unasked=self._unasked_removals(res),
                               protected=protect.protected_rpms(
                                   self.settings, [it["name"] for it in res.get("groups", {}).get("to-remove", [])]),
                               cleaning=any(a.opts.get("clean_deps") for a in self.queue.of("remove")),
                               queue_count=len(snapshot),
                               not_simulated=len([a for a in snapshot if a.kind not in PKG_KINDS])
                               + len(self.queue.not_simulable()))
        # the result comes when zypper ends, not when a button is pressed: it waits while you write somewhere else
        rc = dlg.exec() if question.comes_alone(dlg) else QDialog.DialogCode.Rejected
        chosen = getattr(dlg, "chosen", None) or []
        dlg.deleteLater()
        if rc == QDialog.DialogCode.Accepted:
            self._queue_facts = from_simulation(res)  # what its window has shown
            self.apply_queue(confirm=False, expected=snapshot)
        elif rc == getattr(SimulationDialog, "TAKE_OUT", 3):
            gone = self.queue.of("remove")
            self.queue.discard_actions(gone)
            self.terminal.view.note(ngettext("{n} removal taken out of the prepared changes: nothing will be removed.",
                                             "{n} removals taken out of the prepared changes: nothing will be "
                                             "removed.",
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
        if self._job is not None:
            self._job.unsure = True  # what the window said counted without this
        if now:
            try:
                if unneeded.solution_targets(solutions):
                    auto = unneeded.autoinstalled()
            except Exception:
                auto = None
        if not self.run(steps, _("Choose a solution"),
                        on_done=lambda ok: self._solutions_done(ok, then, solutions if now else None, auto)) \
                and callable(getattr(then, "on_fail", None)):
            then.on_fail()  # something else was running: the update that waits for it ends, and says so

    def _ask_solutions(self, steps, then, now, queued=False):
        """The question before the solutions that run at once (locks, unlocks and, for an upgrade, installs and
        removals): what each one does in words, what it means, the commands underneath."""
        acts = [a for st in steps for a in step_actions(st)]
        items = question_items(describe_actions(acts, in_transaction=True), self.icon_catalog)
        means = [_("an upgrade is not prepared first, so these changes are made now.") if now else
                 _("locks and unlocks are made now, not prepared, because a simulation only knows the locks that "
                   "exist.")]
        if queued:
            means.append(_("The other choices are prepared."))
        # a removal written as '!name' says under its own title that it goes only if nothing still needs it
        locked = sum(len(st.args) - st.args.index("--") - 1 for st in steps if "addlock" in st.args and "--" in st.args)
        if locked:
            means.append(ngettext("You can unlock it later in Computer › Locks.", "You can unlock them later in Computer › Locks.", locked))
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
            self.terminal.view.note(_("The prepared changes remove packages: they are simulated first, so that you "
                                      "see everything that would be removed."), "info")
            self.simulate_queue()
            return
        if expected is not None and actions != expected:
            # something joined or left the queue after the simulation (a download finished): show it and ask again
            confirm, why = True, why or "simulation"
        # the servers tested before the first step that downloads (Settings › Downloads): a help, not a change. In
        # the question too: its commands and how many times it asks for the password count it
        from . import mirrors
        steps = mirrors.insert_for_queue(steps, self.settings, _("before doing the prepared changes"))
        if confirm and not self._ask_apply(steps, changed=why):
            return
        if list(self.queue.actions) != actions:
            # it changed while the question was open: ask again, and say why
            return self.apply_queue(confirm=True, why="question")
        if not self._files_unchanged(actions):
            return
        # while they are made, the bar says so and they cannot be taken out (taking one out would not stop it)
        self.prepared.set_doing(actions)
        title = _("Doing the prepared changes")
        updates = bool(self.queue.updates())  # it updates something: at the end, what nothing needs any more goes
        self._queue_phases(steps, title, updates)
        facts, self._queue_facts = self._queue_facts, None
        ended = lambda ok: self._queue_done(ok, actions, steps, updates)  # noqa: E731
        if not (self.run_as_said(facts, (), steps, title, ended) if facts else self.run(steps, title, on_done=ended)):
            self.prepared.set_doing(())
            self.workstrip.clear_plan()

    def _ask_apply(self, steps, changed=None):
        """The Apply question: each change in words, in the order it runs, what it means
        for you, a warning when it can hurt, and the exact commands underneath, small. changed: why it is asked
        again ("simulation": the queue changed after the simulation; "question": while the question was open)."""
        acts = self.queue.actions
        n = len(acts)
        items = question_items(self.queue.words(), self.icon_catalog)
        if webkeep.adds(webkeep.steps(self.queue.web_files())):
            items.append(("folder", pgettext("change", "Add the repository “{name}”").format(name=webkeep.name()),
                          webkeep.words()[1]))
        extra = []
        if changed == "simulation":
            extra.append(question.box("info", _("Something was prepared or taken out after the simulation: this is "
                                                 "what is prepared now.")))
        elif changed:
            extra.append(question.box("info", _("Something was prepared or taken out while the question was open: "
                                                 "this is what is prepared now.")))
        # what really happens (runner.py): every step after the first runs only if the one before it succeeded,
        # and Apply takes out of the queue only the changes whose commands all ended well (_applied)
        means = [_("it is what you prepared.")]
        if len(steps) > 1:
            means.append(_("If a step fails, Zypp Desk stops there: what was done stays done, and the rest stays "
                           "prepared."))
        else:
            means.append(_("If it fails, it stays prepared."))
        # how many packages it is in all, with what they need: known a moment after the question opens
        from .pages import comes
        packages = comes.of_queue(self, self.simulate_queue)
        if packages is not None:
            extra.append(packages)
        elif any(a.kind in PKG_KINDS for a in acts):
            means.append(_("“Simulate”, in the bar at the bottom, shows first what else zypper would install or "
                           "remove with these changes."))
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
        if password and not any(s.root for s in steps):
            password = "own"  # fwupd asks for it itself: the administrator (adminsession.py) has nothing to do
        # how many times: each call of the helper that asks every time (trust.py; root steps next to each other go
        # together, runner.batch_end), and once for the usual changes, which polkit then remembers a few minutes. On
        # another computer, every call of the helper asks.
        from .runner import password_asks
        asks = password_asks(steps, False)
        password_text = None
        if asks > 1 and adminsession.own_password():
            password_text = ngettext(
                "It will ask for your password up to {n} time: some of these changes need it every time.",
                "It will ask for your password up to {n} times: some of these changes need it every time.",
                asks).format(n=asks)
        elif asks > 1:
            password_text = ngettext(
                "It will ask for the administrator password up to {n} time: some of these changes need it every "
                "time.",
                "It will ask for the administrator password up to {n} times: some of these changes need it every "
                "time.", asks).format(n=asks)
        cmds = [s.display() for s in steps]
        self._queue_facts = None

        def said(yes):  # what the question showed, for the notice at the end
            self._queue_facts = packages.facts if yes and packages is not None and not packages.languages else None
            return yes

        def body(head=""):
            """What goes under the changes. At the end the exact commands, folded under their link as in the windows of
            Programs and Updates (pages/plan.py): with many changes they took half the window."""
            from .pages import plan
            last = [question._means(" ".join(means))]
            if warnings:
                last.append(question.box("warn", "⚠ " + "\n⚠ ".join(warnings)))
            last.append(plan.folded_commands(cmds, zypper=all("zypper" in c for c in cmds), head=head))
            return extra + last

        def buttons(yes):  # (the green one still says its commands in its tooltip, now that the question has no grey box)
            return [("no", _("Not yet"), False), ("yes", yes, True, question.default_tip(False, cmds))]
        if self.remote_mode == "ssh":  # another computer: its name in the title, the button and the commands
            pc = self.computer
            roots = password_asks(steps, True)
            extra.insert(0, question.box("info", ngettext(
                "It is done on {computer}, not on this computer: the command goes there over SSH.",
                "They are done on {computer}, not on this computer: the commands go there over SSH.",
                len(steps)).format(computer=pc)))
            yes = ngettext("Yes, make the change on {computer}", "Yes, make the {n} changes on {computer}", n).format(
                n=n, computer=pc)
            return said(question.confirm(
                self, ngettext("Make this change to {computer}?", "Make these {n} changes to {computer}?", n).format(
                    n=n, computer=pc),
                yes, buttons=buttons(yes), window_title=_("Do it now"),
                lead=_("Zypp Desk will do this, in this order:") if len(items) > 1 else _("Zypp Desk will do this:"),
                items=items, extra=body(ngettext("The command it will use on {computer}:",
                                                 "The commands it will use on {computer}, in this order:",
                                                 len(steps)).format(computer=pc)),
                password=password, help_topic="queue",
                password_note=question.firmware_note(steps) if password != "own" else None,
                password_text=_("It will ask for the administrator password of {computer}.").format(computer=pc) if roots < 2
                else ngettext("It will ask for the administrator password of {computer} up to {n} time.",
                              "It will ask for the administrator password of {computer} up to {n} times.",
                              roots).format(computer=pc, n=roots)))
        yes = ngettext("Yes, make the change", "Yes, make the {n} changes", n).format(n=n)
        return said(question.confirm(
            self, ngettext("Make this change to the computer?", "Make these {n} changes to the computer?", n).format(n=n),
            yes, buttons=buttons(yes), window_title=_("Do it now"),
            lead=_("Zypp Desk will do this, in this order:") if len(items) > 1 else _("Zypp Desk will do this:"),
            items=items, extra=body(), password=password, help_topic="queue", password_text=password_text,
            password_note=question.firmware_note(steps) if password != "own" else None))

    def apply_only(self, actions, title, phase=None, on_done=None, said=None):
        """Do these changes now, and only these: what else is prepared in the bar stays there. The window that says
        what will happen has asked (pages/plan.py). said: the figures it showed. phase: the name of their box in the band, inside a bigger job.
        on_done(ok) at the end. False when it could not start. The changes may be in the bar already (a program from
        the web, once it is downloaded) or not (the card of a program)."""
        if self.working() or not self._files_unchanged(actions):
            return False
        q = TxQueue(self.settings)
        with q.batch():
            for a in actions:
                q.add(a)
        steps = q.steps()
        if phase is not None:
            for st in steps:
                st.phase = phase
        else:
            self._queue_phases(steps, title=title, updates=False)
        waiting = [a for a in actions if any(a is b for b in self.queue.actions)]
        if waiting:
            self.prepared.set_doing(waiting)

        def done(ok):
            self._applied(ok, list(actions), steps)
            if phase is None:
                self.workstrip.clear_plan()
            if on_done is not None:
                on_done(ok)
            else:
                self.after_change()
        if self.run_as_said(said, (), steps, title, done) if said else self.run(steps, title, on_done=done):
            return True
        if waiting:
            self.prepared.set_doing(())
        if phase is None:
            self.workstrip.clear_plan()
        return False

    def _queue_phases(self, steps, title="", updates=False):
        """The boxes of the band for these steps, with what each one does in words ("Update kate", "Install
        vlc-codecs"); updates: what nothing needs any more goes at the end, in a run of its own."""
        from . import updatejob
        from .pages import workstrip
        names = []
        for st in steps:
            if getattr(st, "phase", None) is None and getattr(st, "actions", None):
                st.phase = updatejob.changes_name(st.actions)
            name = workstrip.phase_name(st)
            if name is None:
                continue
            st.phase = name
            if name not in names:
                names.append(name)
        if updates and self.settings.get("clean_unneeded", True):
            names.append(updatejob.clean_name())
        if len(names) > 1:
            self.workstrip.set_plan(names, title=title)
        else:
            self.workstrip.clear_plan()

    def _files_unchanged(self, actions):
        """Downloaded files must still be exactly the ones that were checked and accepted."""
        for a in actions:
            want = a.opts.get("sha256")
            if a.kind != "install" or not want:
                continue
            try:
                got = websources.sha256_of(a.target)
            except OSError as e:
                error_box(self, _("Do it now"), _("{file} cannot be read any more: {error}").format(file=a.target,
                                                                                                   error=e))
                return False
            if got != want:
                error_box(self, _("Do it now"), _("{file} changed after it was checked, so it is not installed. Take "
                                                  "it out of the prepared changes and download it again.").format(
                    file=a.target))
                return False
        return True

    def _queue_done(self, ok, actions, steps, updates):
        """The prepared changes were made (or some failed); after an update, what is no longer needed is removed, as at
        the end of the routine."""
        self._applied(ok, actions, steps)

        def end():
            self.workstrip.clear_plan()
            if not self.runner.busy:
                self.workstrip.end()
            self.after_change()
        page = self.pages.get("updates")
        if ok and updates and page is not None and not self.runner.stopped:
            page.clean_up(end)
        else:
            end()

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
        def look():
            from .pages.workstrip import enabled_repos
            repos = None if host.is_remote() else len(set(enabled_repos().values()))
            return backend.zypp_lock(), backend.run_c(["needs-rebooting"]).returncode, repos
        run_async(look, on_done=self._status_loaded)
        self.statusline.show_disk()
        # packages changed outside Zypp Desk (a terminal, a key imported): the list is read again now, in a
        # thread, so that the next run does not have to wait for it
        if not self.working() and self._pkgs_stamp != operations.rpmdb_stamp():
            self._refresh_pkgs()
            self._keep_web()

    def _status_loaded(self, res, err):
        if err or not res or self.working():
            return
        lock, nr, repos = res
        sl = self.statusline
        self._idle_status = (ORANGE if lock else GREEN,
                             _("Package manager in use by {proc}").format(proc=lock) if lock
                             else _("Package manager free"))
        sl.set_chip(self.status_lbl, *self._idle_status)
        sl.set_chip(sl.restart, RED if nr == 102 else GREEN,
                    _("Restart needed") if nr == 102 else _("No restart needed"))
        sl.set_chip(sl.repos, GREEN, ngettext("{n} repository enabled", "{n} repositories enabled", repos or 0)
                    .format(n=repos) if repos else "")
        sl.set_chip(sl.again, ORANGE, _("Open the window again for {version}").format(version=self._told_version)
                    if self._told_version else "")

    def _warn_lost_settings(self):
        """settings.json could not be read: said, as the protected programs and the way of updating were there."""
        QMessageBox.warning(self, APP_NAME, _("The settings of Zypp Desk could not be read (the file is damaged), so it "
                                              "starts with the usual ones: look at Settings again, and at the programs you "
                                              "had protected. The damaged file is kept as {path}.")
                            .format(path=self.settings.kept_as))

    def _warn_unsaved_settings(self, why):
        """settings.json could not be written (a full disk, a folder with no permission): said once, because the
        switch on the screen did change and the next window would start without it."""
        from .settings import _path
        QMessageBox.warning(self, APP_NAME, _("Zypp Desk could not save its settings ({error}). What you change now "
                                              "works in this window, but it will be forgotten when you close it. "
                                              "Check that the disk is not full and that you can write in {folder}.")
                            .format(error=why, folder=str(_path().parent)))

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

        self.apply_admin_mode(version or "")

    # ------------------------------------------------ the administrator session (adminsession.py)
    def setWindowTitle(self, text):
        """The title of the window, which also says that the administrator is open (seen from the task bar)."""
        self._title = text
        super().setWindowTitle(f"{text} — ROOT" if adminsession.is_open() else text)

    def apply_admin_mode(self, version=None):
        """What Settings says about the administrator password, when the helper knows it. version: the helper's, when
        already read (another computer's; until then the runner looks at it before the first change). A session that
        is open closes: the new way starts with the next change. While something runs it waits for its end: "Stop now"
        and the commands that are left go through that session."""
        if version is not None:
            self._helper_there = version
        version = self._helper_there
        if self.working():
            if not self._admin_mode_waits:
                self._admin_mode_waits = True
                QTimer.singleShot(400, self, self._admin_mode_again)
            return
        adminsession.STATE.computer = self.computer if self.remote_mode == "ssh" else None
        mode = self.settings.get("admin_session", "window")
        there = self.remote_mode == "ssh"
        if presence.traced():  # a debugger looks into this window: no root mode with it
            mode = "each"
        if (not there or version is not None) and not helper_at_least(helper_path(), SESSION_HELPER, version):
            mode = "each"
        changed = mode != adminsession.STATE.mode
        adminsession.set_mode(mode)
        if changed:
            self.runner.close_admin()

    def _admin_mode_again(self):
        self._admin_mode_waits = False
        self.apply_admin_mode()

    def close_admin(self):
        """The button of the red band."""
        if not self.working():
            self.runner.close_admin()

    def _screen_locked(self):
        """The screen is locked: nobody is here, and root mode closes; when something runs, at the end of all of it (an
        update goes on alone)."""
        self._close_admin_after = adminsession.is_open()
        self._close_admin_when_free()

    def _close_admin_when_free(self):
        if self._close_admin_after and not self.working():
            self._close_admin_after = False
            self.runner.close_admin()

    def _admin_changed(self):
        on = adminsession.is_open()
        self.admin_band.refresh()
        if on == self._admin_was:
            return
        if on:
            self.presence.granted()
        else:
            self._close_admin_after = False
        self._admin_was = on
        self.setWindowTitle(self._title)
        text = (_("From now on, {until}.").format(until=adminsession.until_words()) if on else
                _("Root mode closed: the next change asks for the password again."))
        self.terminal.view.note(text, "info")
        announce(self, text)
        for w in QApplication.topLevelWidgets():  # a question that is open says it as it is now
            for row in w.findChildren(question.PasswordRow):
                row.refresh()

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
            pw = remotepage.ask_password(self, prompt, self._root_commands(), self.computer, pkagent.identity(context))
        if self.pkagent is None:
            return
        if pw is None:
            self.pkagent.cancel()
        else:
            self.pkagent.answer(pw)

    def _remote_password(self, prompt):
        """Way 2: polkit on the other computer asks for the password of its administrator."""
        pw = remotepage.ask_password(self, prompt, self._root_commands(), self.computer, self.runner.password_user)
        if pw is None:
            self.runner.cancel_password()
        else:
            self.runner.answer_password(pw)

    def _close_anyway(self, text):
        """The question before closing with something still going: buttons that say what they do (as the routine
        editor's "Back to the usual routine"), and Enter or Esc keeps the window open."""
        box = QMessageBox(QMessageBox.Icon.Question, _("Close the window?"), text, QMessageBox.StandardButton.NoButton,
                          self)
        keep = box.addButton(_("Keep the window open"), QMessageBox.ButtonRole.RejectRole)
        close = box.addButton(_("Close the window"), QMessageBox.ButtonRole.AcceptRole)
        box.setDefaultButton(keep)
        box.setEscapeButton(keep)
        try:
            plain(box).exec()
            return box.clickedButton() is close
        finally:
            box.deleteLater()

    def _wait_for_record(self, most_s=5):
        """The last change is written down with the list of packages after it, which takes a second: closing at once would
        leave it without its "Undo…"."""
        if not self._recording:
            return
        loop, end = QEventLoop(), time.monotonic() + most_s
        timer = QTimer()
        timer.timeout.connect(lambda: loop.quit() if not self._recording or time.monotonic() > end else None)
        timer.start(50)
        loop.exec(QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents)
        timer.stop()

    def showEvent(self, ev):
        super().showEvent(ev)
        if self._side_buttons is None and self.windowHandle() is not None:
            self._side_buttons = _SideButtons(self)
            self.windowHandle().installEventFilter(self._side_buttons)
        self.presence.look_at(self.windowHandle())

    def closeEvent(self, ev):
        if self._held:
            QMessageBox.information(self, APP_NAME, _("The update has not ended yet. Wait until it ends, or stop it "
                                                      "with “Stop now”, before closing the window."))
            ev.ignore()
            return
        if self.working():
            # Stopping zypper half-way through installing could leave the system half updated.
            QMessageBox.information(self, APP_NAME, _("zypper is still working. Wait until it finishes before "
                                                      "closing the window."))
            ev.ignore()
            return
        web = self.pages.get("websources")
        if web is not None and web.downloading and not self._close_anyway(
                _("A program from the web is still downloading. Close anyway? The download stops and nothing is "
                  "prepared.")):
            ev.ignore()
            return
        if self.remote_mode == "ssh" and self.queue.actions and not self._close_anyway(
                _("There are prepared changes for {computer} that were not done. Close anyway? They are not "
                  "made.").format(computer=self.computer)):
            ev.ignore()
            return
        self.kept.keep()
        self._wait_for_record()
        self._agent_off = True
        self.runner.close_admin()
        if self.pkagent is not None:
            self.pkagent.stop()
        if self.remote_mode == "ssh":
            remotepage.end_shared_connection()
        super().closeEvent(ev)
