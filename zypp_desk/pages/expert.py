# SPDX-License-Identifier: GPL-3.0-or-later
"""Expert: every zypper command, on a form or typed as in a terminal.

For people who know zypper and want all of it without leaving the window. On the left, zypper's commands by
group; on the right, a line to type a command, the form of the chosen command (its options as zypper's help
gives them, in the user's language when zypper has it) and the exact command it will use.

The commands and their options come from zypper's own help (zyppcmds.py). The ones that only read run as the user,
with the output in the terminal panel. The ones that change the system go through the root helper, after the
question of question.py (Enter never starts a change), and always with -n: nobody can answer zypper here.
'remove' and 'verify' are simulated before that question: zypper takes away, without asking, every package that
needs what is removed (the command of the 26/11 incident, 'zypper -n remove --no-clean-deps', removed 341), so the
question shows everything that would go, as “Do it now…” does with the prepared changes.
"""

import fnmatch
import os
import re
import shlex
import time

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QGuiApplication, QPalette
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QFrame, QHBoxLayout, QLabel, QLineEdit, QListWidget,
                               QListWidgetItem, QScrollArea, QSizePolicy, QVBoxLayout, QWidget)

from .. import backend, question, zyppcmds
from ..i18n import _, ngettext, pgettext, user_lang
from ..runner import Step
from ..style import GREEN, ORANGE, RED, ROW_HOVER_CSS, ROW_SELECTED_CSS
from ..tasks import run_async
from ..terminal import BG, FG
from ..txqueue import Action, is_file_target
from ..ui import CappedLabel, Card, FlowLayout, PAGE_MARGINS, Page, button, heading, mono
from ..wheelguard import guard as wheel_guard

TOGGLE = "__all__"  # the "All commands" row of the list

LIST_STYLE = ("QListWidget#expertcmds { background: transparent; border: none; outline: 0; }"
              "QListWidget#expertcmds::item { padding: 4px 8px; margin: 1px 0px; border-radius: 7px; }"
              f"QListWidget#expertcmds::item:hover {{ background: {ROW_HOVER_CSS}; }}"
              f"QListWidget#expertcmds::item:selected {{ background: {ROW_SELECTED_CSS}; color: palette(text); }}"
              # a thin scroll bar, as the sidebar's
              "QListWidget#expertcmds QScrollBar:vertical { width: 8px; background: transparent; margin: 0; }"
              "QListWidget#expertcmds QScrollBar::handle:vertical { background: rgba(127, 140, 141, 0.45);"
              " border-radius: 4px; min-height: 30px; }"
              "QListWidget#expertcmds QScrollBar::add-line:vertical, QListWidget#expertcmds QScrollBar::sub-line:vertical"
              " { height: 0; }"
              "QListWidget#expertcmds QScrollBar::add-page:vertical, QListWidget#expertcmds QScrollBar::sub-page:vertical"
              " { background: transparent; }")
DARK_STYLE = (f"background: {BG}; color: {FG}; border: 1px solid rgba(127, 140, 141, 0.45); border-radius: 7px;"
              " padding: 7px 10px;")

# Global options that only change how zypper prints: the queue runs its own commands, so they are simply left out.
QUEUE_IGNORES_GLOBALS = {"-v", "--verbose", "-q", "--quiet", "--color", "--no-color", "-A", "--no-abbrev", "-t",
                         "--terse", "-x", "--xmlout", "-n", "--non-interactive"}
# The options of each command the queue can carry (txqueue.Action and its options); the others stay on the form.
QUEUE_CARRIES = {
    "install": {"--oldpackage", "--from", "--repo", "--type", "--details", "--no-confirm"},
    "remove": {"--clean-deps", "--no-clean-deps", "--type", "--details", "--no-confirm"},
    "addlock": {"--type", "--repo"},
    "removelock": {"--type", "--repo"},
    "addlocale": set(),
    "removelocale": set(),
    "addrepo": {"--name", "--priority", "--keep-packages", "--no-keep-packages", "--refresh", "--no-refresh",
                "--enable", "--disable", "--no-gpgcheck", "--gpgcheck-allow-unsigned-repo",
                "--gpgcheck-allow-unsigned-package", "--default-gpgcheck"},
    "removerepo": set(),
    "modifyrepo": {"--name", "--enable", "--disable", "--refresh", "--no-refresh", "--priority", "--keep-packages",
                   "--no-keep-packages", "-r", "-R"},
}
# Simulated before the question: they may remove packages that were not named (see the module's docstring; a dup, also
# the programs whose names openSUSE has retired: retired.py).
SIMULATE_FIRST = {"remove", "verify", "dist-upgrade"}
# The kinds a package name may be written with ('pattern:kde') and the version operators ('vlc>=3', 'vlc=3.0').
_KINDS = ("package", "patch", "pattern", "product", "srcpackage", "application")
_VERSION_OP = re.compile(r"\s*(<=|>=|=|<|>).*$")
# Shown first under "Options" when the command has them: the options people use most.
PROMOTED = ("--no-recommends", "--oldpackage", "--download-only")
OPPOSITES = [("--enable", "--disable"), ("--refresh", "--no-refresh"), ("--keep-packages", "--no-keep-packages"),
             ("--clean-deps", "--no-clean-deps")]
EFFECT_ICONS = {"packages": "system-software-install|package-x-generic", "sources": "folder-cloud|folder-network",
                "refresh": "view-refresh", "cache": "edit-clear-all|edit-clear", "locks": "object-locked",
                "languages": "preferences-desktop-locale|preferences-desktop-locale-symbolic",
                "download": "folder-download|download"}


def group_title(key):
    return {"packages": _("Packages"), "updates": _("Updates"), "search": pgettext("list", "Search"),
            "repositories": _("Repositories"), "services": _("Services"), "locks": _("Locks and languages"),
            "maintenance": _("Maintenance"), "other": _("Other")}.get(key, key)


def section_title(name):
    """zypper's sections of options, in the language of the window."""
    return {"Command options": _("Options"), "Solver options": _("Solver options"),
            "Expert options": _("Expert options"), "Legacy options": _("Legacy options"),
            "Advanced": _("Advanced options")}.get(name, name)


def arg_label(kind):
    return {"packages": _("Packages"), "search": _("Search for"), "locks": _("What to lock"),
            "unlock": _("Locks to remove (numbers or names)"), "languages": _("Languages (codes such as ca or de)"),
            "address": _("Address and alias"), "rename": _("Repository and its new alias"),
            "repositories": _("Repositories"), "services": _("Services"), "versions": _("Two versions"),
            "command": _("Command"), "patches": _("Patches"), "patterns": _("Patterns"), "products": _("Products"),
            }.get(kind, _("Arguments"))


def in_sentence(label):
    """A label inside a sentence: its first letter in lower case, except in German, where nouns keep theirs."""
    if user_lang().split("_")[0].split(".")[0] == "de":
        return label
    return label[:1].lower() + label[1:]


def means_text(cmd):
    """'What it means for you', for a command that changes the system."""
    text = {
        "packages": _("zypper installs, updates or removes packages as this command says. It cannot ask you "
                      "anything here (-n), so it takes its default answers and does not stop to ask."),
        "sources": _("zypper changes the repositories or services the computer gets its programs from. Nothing is "
                     "installed or removed now."),
        "refresh": _("zypper downloads its lists of packages again. Nothing installed changes."),
        "cache": _("zypper deletes files it keeps to work faster (lists of packages, downloaded packages). Nothing "
                   "installed changes: what is deleted is downloaded again when it is needed."),
        "locks": _("zypper changes which packages it may install, update or remove. Nothing is installed or removed "
                   "now."),
        "languages": _("zypper changes the languages the computer is set up for. Unless --no-packages is there, it "
                       "also installs or removes their translations."),
        "download": _("zypper only downloads packages. Nothing is installed."),
    }.get(cmd.effect, _("zypper changes the system as this command says, with its default answers (-n)."))
    if cmd.has_dry_run:
        text += " " + _("With --dry-run (Simulate) it only shows what it would do.")
    return text


def warnings_for(cmd, used):
    """Careful notes for a command and the options it carries."""
    longs = {o.long for o, _v in used}
    out = []
    if cmd.name == "dist-upgrade":
        out.append(_("A distribution upgrade can change hundreds of packages at once. The Updates page checks the "
                     "space and the problems first."))
    if cmd.name == "remove":  # also with --no-clean-deps (-U): it only keeps what nothing needs any more
        out.append(_("Programs that need what you remove are removed with it, without asking (-n)."))
    notes = {
        "--allow-unsigned-rpm": _("Packages without a signature are installed without asking."),
        "--force-resolution": _("The solver may remove packages to find a solution, without asking."),
        "--no-gpgcheck": _("Nothing from this repository is checked against a signature."),
        "--gpgcheck-allow-unsigned": _("What comes from this repository is not fully checked against a signature."),
        "--gpgcheck-allow-unsigned-repo": _("The list of packages of this repository is not checked against a "
                                            "signature."),
        "--gpgcheck-allow-unsigned-package": _("The packages of this repository are not checked against a "
                                               "signature."),
        "--replacefiles": _("Files of other installed packages may be overwritten."),
        "--allow-vendor-change": _("Packages may change to another vendor (for example from Packman to openSUSE)."),
        "--remove-orphaned": _("Installed packages that no repository has any more are removed."),
        "--clean-deps": _("What only these packages needed is removed too."),
        "--force": _("Packages are installed again even when they are already installed, older, or from another "
                     "vendor or architecture."),
        "--all": _("It applies to all of them."),
    }
    for flag, text in notes.items():
        if flag not in longs:
            continue
        if (flag == "--all" and cmd.effect != "sources") or (flag == "--force" and cmd.effect != "packages"):
            continue  # 'refresh --force' downloads the lists again; 'clean --all' is not about repositories
        out.append(text)
    return " ".join(out) or None


def dry_run_args(parsed):
    """zypper's arguments to simulate a parsed change: --xmlout first (the window reads the result) and --dry-run
    after the command."""
    args = list(parsed.args)
    at = parsed.at if parsed.at is not None else 0
    if "--dry-run" not in parsed.rest:
        args.insert(at + 1, "--dry-run")
    return ["--xmlout", *args] if "--xmlout" not in args[:at] else args


def _name_patterns(plain):
    """What each argument of 'zypper remove' names, as a name or a pattern of names: 'pattern:kde' → 'kde',
    'vlc>=3' → 'vlc', 'vlc.x86_64' → 'vlc.x86_64' and 'vlc'."""
    out = []
    for a in plain:
        head, sep, rest = a.partition(":")
        base = rest if sep and head in _KINDS else a
        base = _VERSION_OP.sub("", base).strip()
        if not base:
            continue
        out.append(base)
        stem, dot, arch = base.rpartition(".")
        if dot and stem and arch in ("x86_64", "noarch", "i586", "i686", "aarch64", "ppc64le", "s390x", "armv7hl",
                                     "riscv64"):
            out.append(stem)
    return out


def unasked_removals(cmd_name, plain, removed):
    """The names of the packages a simulation removes that the command did not name: for 'remove', what needs a
    package you remove (zypper takes it away with it); for 'verify', every removal (it names nothing)."""
    if cmd_name != "remove":
        return sorted(set(removed))
    pats = _name_patterns(plain)

    def named(name):
        for p in pats:
            if name == p or fnmatch.fnmatchcase(name, p):
                return True
            # 'vlc-3.0.21-1.1': a name written with its version
            if p.startswith(name + "-") and p[len(name) + 1:2 + len(name)].isdigit():
                return True
        return False
    return sorted({n for n in removed if not named(n)})


def simulation_items(res, unasked=()):
    """The changes of a simulation as question items, in the words of the queue's simulation window."""
    from .updates import _line
    words = {"to-install": ("list-add", lambda n: ngettext("Install {n} package", "Install {n} packages", n)),
             "to-remove": ("list-remove", lambda n: ngettext("Remove {n} package", "Remove {n} packages", n)),
             "to-upgrade": ("system-software-update", lambda n: ngettext("Update {n} package", "Update {n} packages",
                                                                          n)),
             "to-reinstall": ("view-refresh", lambda n: ngettext("Reinstall {n} package", "Reinstall {n} packages",
                                                                  n))}
    out = []
    for key, items in res.get("groups", {}).items():
        if not items:
            continue
        ic, title = words.get(key, ("package-x-generic", None))
        n = len(items)
        t = title(n).format(n=n) if title else f"{key}: {n}"
        names = [it["name"] for it in items]
        detail = (ngettext("{names} and {n} more.", "{names} and {n} more.", n - 4).format(
            names=", ".join(names[:4]), n=n - 4) if n > 4 else ", ".join(names) + ".")
        lines = [_("{name}  (you did not name it)").format(name=_line(it))
                 if key == "to-remove" and it["name"] in unasked else _line(it) for it in items]
        out.append((ic, t, detail, lines))
    return out


class _TypedLine(QLineEdit):
    """The line to type a command, with the lines run before under ↑ and ↓, as in a terminal."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.history = []
        self._pos = 0
        self._draft = ""

    def remember(self, text):
        if text and (not self.history or self.history[-1] != text):
            self.history.append(text)
        self._pos = len(self.history)

    def keyPressEvent(self, ev):
        if ev.key() == Qt.Key.Key_Up and self.history:
            if self._pos == len(self.history):
                self._draft = self.text()
            self._pos = max(0, self._pos - 1)
            self.setText(self.history[self._pos])
            return
        if ev.key() == Qt.Key.Key_Down and self.history:
            self._pos = min(len(self.history), self._pos + 1)
            self.setText(self.history[self._pos] if self._pos < len(self.history) else self._draft)
            return
        super().keyPressEvent(ev)


def _fold(text, target):
    """'▸ Global options (-v, --no-refresh…)': a click shows what is under it, a second one hides it. The same fold
    as everywhere else (question.More)."""
    target.setVisible(False)
    fold = question.More("▸ " + text, "▾ " + text, target)
    fold.setToolTip(_("Show or hide these options"))
    return fold


def _plain(text, *, muted=False, small=False, wrap=True, font=None, color=None):
    lbl = CappedLabel(text)
    lbl.setTextFormat(Qt.TextFormat.PlainText)  # zypper's help has <TYPE>, names come from the network
    lbl.setWordWrap(wrap)
    if font is not None:
        lbl.setFont(font)
    if small:
        f = lbl.font()
        f.setPointSizeF(f.pointSizeF() * 0.92)
        lbl.setFont(f)
    if color:
        lbl.setStyleSheet(f"color: {color};")
    elif muted:
        lbl.setStyleSheet("color: palette(placeholder-text);")
    return lbl


def _bold(text):
    lbl = _plain(text)
    f = lbl.font()
    f.setBold(True)
    lbl.setFont(f)
    return lbl


class ExpertPage(Page):
    key = "expert"
    title = _("Expert")
    icon_name = "utilities-terminal"

    def __init__(self, ctx, parent=None):
        super().__init__(ctx, parent)
        self.catalog = None
        self.repos = []
        self.cmd = None
        self.parsed = None  # the form's command, checked (zyppcmds.Parsed), or None
        self.show_all = False
        self.arg_edit = self.repo_combo = None
        self.opt_widgets, self.glob_widgets = [], []
        # the area used last ("line" or "form"): its Run button is the green one, never both at once
        self._focus = "form"

        outer = QHBoxLayout(self)
        outer.setContentsMargins(*PAGE_MARGINS)
        outer.setSpacing(12)

        # ---------------------------------------------- the commands
        left = QFrame(self)
        left.setObjectName("card")
        left.setFixedWidth(236)
        lv = QVBoxLayout(left)
        lv.setContentsMargins(8, 10, 8, 10)
        self.list = QListWidget(left)
        self.list.setObjectName("expertcmds")
        self.list.setStyleSheet(LIST_STYLE)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.currentItemChanged.connect(self._picked)
        self.list.itemClicked.connect(self._clicked)
        self.list.itemActivated.connect(self._activated)
        self._last_click = (None, 0.0)
        lv.addWidget(self.list)
        outer.addWidget(left)

        right = QVBoxLayout()
        right.setSpacing(12)
        outer.addLayout(right, 1)

        # ---------------------------------------------- "Or type it"
        tc = Card(parent=self)
        tc.lay.setSpacing(6)
        tc.lay.addWidget(_bold(_("Or type it:")))
        row = QHBoxLayout()
        self.line = _TypedLine(self)
        self.line.setFont(mono())
        self.line.setStyleSheet(f"QLineEdit {{ {DARK_STYLE} }}")
        self.line.setPlaceholderText("zypper se vlc")
        self.line.setAccessibleName(_("Or type it:").rstrip(" :\u00a0\u202f"))
        self.line.setClearButtonEnabled(True)
        self.line.returnPressed.connect(self.run_typed)  # a change still asks first, and there Enter is "Not yet"
        self.line.textChanged.connect(lambda _t: self._line_edited())  # also ↑ and ↓, which write it
        row.addWidget(self.line, 1)
        self.line_run = button(_("Run this line"), "system-run", self.run_typed)
        self.line_run.setAutoDefault(False)
        row.addWidget(self.line_run)
        tc.lay.addLayout(row)
        self.line_info = _plain("", muted=True, small=True)
        self.line_info.setMaximumWidth(800)  # short lines, as in Settings
        tc.lay.addWidget(self.line_info)
        self._line_note()
        self._update_line_button()
        right.addWidget(tc)

        # ---------------------------------------------- the form of the command
        fc = Card(parent=self)
        fc.lay.setContentsMargins(4, 6, 4, 6)
        self.form_scroll = QScrollArea(fc)
        self.form_scroll.setWidgetResizable(True)
        self.form_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.form_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.form_scroll.setMinimumHeight(60)  # a low window with the terminal open: the buttons stay in sight
        self.form_scroll.setStyleSheet("QScrollArea { background: transparent; }")
        fc.lay.addWidget(self.form_scroll, 1)
        right.addWidget(fc, 1)
        self._set_form(self._message_form(_("Reading zypper's help…")))

        # ---------------------------------------------- the command it will use
        cc = Card(parent=self)
        cc.lay.setSpacing(6)
        cc.lay.addWidget(_plain(_("The command it will use:"), muted=True))
        self.cmd_view = QLabel(self)
        self.cmd_view.setTextFormat(Qt.TextFormat.PlainText)
        self.cmd_view.setWordWrap(True)
        self.cmd_view.setFont(mono())
        self.cmd_view.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.cmd_view.setStyleSheet(f"QLabel {{ {DARK_STYLE} }}")
        self.cmd_view.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        cc.lay.addWidget(self.cmd_view)
        self.cmd_info = _plain("", muted=True, small=True)
        cc.lay.addWidget(self.cmd_info)
        self.b_copy = button(_("Copy this command"), "edit-copy", self.copy_command)
        self.copied = _plain("", muted=True, small=True)
        self.b_sim = button(_("Simulate this command"), "media-playback-start", self.simulate)
        self.b_queue = button(_("Prepare this command"), "list-add", self.put_in_queue)  # never green
        self.b_run = button(_("Run this command"), "system-run", self.run_form, primary=True)
        # one line when there is room; else they wrap and the green one stays on the right, in sight (the four
        # need about 750 px, and the column has 400 at 940 px)
        brow = FlowLayout(right=True)
        for b in (self.b_copy, self.b_sim, self.b_queue, self.b_run):
            b.setAutoDefault(False)
            brow.addWidget(b)
        cc.lay.addLayout(brow)
        cc.lay.addWidget(self.copied)  # "Copied.", "1 change prepared in the bar at the bottom.": under the buttons
        right.addWidget(cc)
        self._refresh_command()

    # ------------------------------------------------------------------ loading
    def reload(self):
        """The first time, zypper's commands (from the cache, or zypper's help); after a change (after_change), only
        the repositories: what is written on the form stays, unless zypper itself was updated."""
        if self.catalog is None:
            self.list.clear()
            it = QListWidgetItem(_("Reading zypper's help…"))
            it.setFlags(Qt.ItemFlag.NoItemFlags)
            self.list.addItem(it)
        run_async(zyppcmds.load, on_done=self._loaded)
        run_async(backend.repos, on_done=self._repos_loaded)

    def _loaded(self, catalog, err):
        if err is not None or catalog is None:
            if self.catalog is not None:
                return  # keep the commands already shown
            self.list.clear()
            self.list.setWordWrap(True)  # (the only row: whole, in two lines, where it was cut with "…")
            it = QListWidgetItem(_("It could not be read."))
            it.setFlags(Qt.ItemFlag.NoItemFlags)
            self.list.addItem(it)
            self._set_form(self._message_form(_("zypper's help could not be read: {error}").format(
                error=err or "?"), color=RED))
            return
        if self.catalog is not None and catalog.version == self.catalog.version:
            return
        name = self.cmd.name if self.cmd else "install"
        self.cmd = None  # the form is made again with the new zypper's options
        self.catalog = catalog
        self.list.setWordWrap(False)
        self._fill_list()
        self.select(name)
        self._line_note()
        self._update_line_button()  # the line can be read now: its button names the command

    def _repos_loaded(self, repos, err):
        if err is not None or not repos:
            return
        self.repos = sorted((r for r in repos if r.get("enabled")),
                            key=lambda r: (r.get("priority", 99), (r.get("name") or r["alias"]).lower()))
        if self.repo_combo is not None:
            keep = self.repo_combo.currentData()
            self._fill_repos(self.repo_combo, keep)

    # ------------------------------------------------------------------ the list
    def _fill_list(self):
        self.list.blockSignals(True)
        current = self.cmd.name if self.cmd else None
        self.list.clear()
        groups = self.catalog.grouped()
        total = sum(len(cmds) for _k, cmds in groups)
        for key, cmds in groups:
            shown = [c for c in cmds if self.show_all or c.common or c.name == current]
            if not shown:
                continue
            hdr = QListWidgetItem(group_title(key).upper())
            hdr.setFlags(Qt.ItemFlag.NoItemFlags)
            f = hdr.font()
            f.setBold(True)
            f.setPointSizeF(f.pointSizeF() * 0.85)
            hdr.setFont(f)
            hdr.setForeground(self.list.palette().brush(QPalette.ColorRole.Text))  # the text colour, not greyed out
            self.list.addItem(hdr)
            for c in shown:
                it = QListWidgetItem(c.title)
                it.setData(Qt.ItemDataRole.UserRole, c.name)
                tip = c.summary or c.name
                if c.mode == "none":
                    tip += "\n" + zyppcmds.reason_text(c)
                it.setToolTip(tip)
                self.list.addItem(it)
        tog = QListWidgetItem(_("▾ Fewer commands") if self.show_all else
                              ngettext("▸ All ({n})", "▸ All ({n})", total).format(n=total))
        tog.setData(Qt.ItemDataRole.UserRole, TOGGLE)
        tog.setFlags(Qt.ItemFlag.ItemIsEnabled)
        tog.setToolTip(_("Every zypper command") if not self.show_all else "")
        self.list.addItem(tog)
        self.list.blockSignals(False)
        if current:
            self._select_row(current)

    def _select_row(self, name):
        for i in range(self.list.count()):
            it = self.list.item(i)
            if it.data(Qt.ItemDataRole.UserRole) == name:
                self.list.blockSignals(True)
                self.list.setCurrentItem(it)
                self.list.blockSignals(False)
                return True
        return False

    def _clicked(self, item):
        """A click on "All (N)" / "Fewer commands". The second click of a double click does nothing more."""
        key = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
        last, at = self._last_click  # (the list is filled again after a toggle: rows are compared by what they hold)
        now = time.monotonic()
        self._last_click = (key, now)
        if key == last and now - at < QApplication.doubleClickInterval() / 1000:
            return
        self._toggle(item)

    def _activated(self, item):
        """Enter on a row. A click activates too (the second click of a double click, or Plasma's single click
        setting): that click already did it."""
        key = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
        last, at = self._last_click
        if key == last and time.monotonic() - at < QApplication.doubleClickInterval() / 1000:
            return
        self._toggle(item)

    def _toggle(self, item):
        if item is not None and item.data(Qt.ItemDataRole.UserRole) == TOGGLE:
            self.show_all = not self.show_all
            self._fill_list()

    def _picked(self, cur, _prev=None):
        name = cur.data(Qt.ItemDataRole.UserRole) if cur is not None else None
        if name and name != TOGGLE:
            self.select(name)

    def select(self, name):
        """Show the form of a command (its name or an alias)."""
        if self.catalog is None:
            return False
        cmd = self.catalog.find(name)
        if cmd is None:
            return False
        if not self._select_row(cmd.name):
            self.show_all = True  # a command that is not among the common ones
            self._fill_list()
            self._select_row(cmd.name)
        if cmd is not self.cmd:
            self.cmd = cmd
            self._set_form(self._build_form(cmd))
        self._refresh_command()
        return True

    # ------------------------------------------------------------------ the form
    def _set_form(self, w):
        self.form_scroll.setWidget(w)  # the old form is deleted with it

    def _message_form(self, text, color=None):
        self.cmd = None
        self.arg_edit = self.repo_combo = None
        self.opt_widgets, self.glob_widgets = [], []
        w = QWidget()
        w.setObjectName("expertform")
        w.setStyleSheet("QWidget#expertform { background: transparent; }")
        v = QVBoxLayout(w)
        v.setContentsMargins(12, 8, 12, 8)
        v.addWidget(_plain(text, muted=color is None, color=color))
        v.addStretch(1)
        return w

    def _build_form(self, cmd):
        self.arg_edit = self.repo_combo = None
        self.opt_widgets, self.glob_widgets = [], []
        w = QWidget()
        w.setObjectName("expertform")
        w.setStyleSheet("QWidget#expertform { background: transparent; }")
        v = QVBoxLayout(w)
        v.setContentsMargins(12, 6, 12, 10)
        v.setSpacing(6)

        title = heading(cmd.name, 1.35)
        title.setTextFormat(Qt.TextFormat.PlainText)
        v.addWidget(title)
        summary = cmd.summary or (_("A zypper subcommand (a program of its own).") if cmd.external else "")
        if summary:
            v.addWidget(_plain(summary))
        for u in cmd.usage:
            v.addWidget(_plain(u, muted=True, small=True, font=mono()))
        if cmd.description and cmd.description.rstrip(".") != cmd.summary.rstrip("."):
            v.addWidget(_plain(cmd.description, muted=True, small=True))
        if cmd.mode == "user":
            v.addWidget(_plain("● " + _("It only reads: it runs as you, without the password."), small=True,
                               color=GREEN))
        elif cmd.mode == "root":
            v.addWidget(_plain("● " + _("It changes the system: it asks you first, and it needs the administrator "
                                       "password."),
                               small=True, color=ORANGE))
        else:
            v.addWidget(question.box("warn", zyppcmds.reason_text(cmd)))
        if cmd.external:
            v.addWidget(_plain(_("It is a program of its own: its options are in its manual (man zypper-{name}). "
                                 "Write them in the field below.").format(name=cmd.name), muted=True, small=True))

        # arguments
        if cmd.args:
            v.addSpacing(4)
            v.addWidget(_bold(arg_label(cmd.args_kind)))
            self.arg_edit = QLineEdit()
            self.arg_edit.setFont(mono())
            self.arg_edit.setPlaceholderText(cmd.args)
            self.arg_edit.setAccessibleName(arg_label(cmd.args_kind))
            self.arg_edit.setClearButtonEnabled(True)
            self.arg_edit.textChanged.connect(self._refresh_command)
            v.addWidget(self.arg_edit)
            hint = cmd.args_help or (_("Several are separated by spaces; quote a name that has spaces.")
                                     if cmd.args.rstrip().endswith("...") else "")
            if hint:
                v.addWidget(_plain(hint, muted=True, small=True))

        # from the repository
        ro = cmd.repo_option()
        if ro is not None:
            v.addSpacing(4)
            v.addWidget(_bold(_("From the repository")))
            self.repo_combo = QComboBox()
            # the wheel scrolls the form: in passing it left "--from" a repository in the command
            wheel_guard(self.repo_combo)
            self.repo_combo.setAccessibleName(_("From the repository"))
            # as wide as the form, not as the longest repository name (it made the form wider than the column)
            self.repo_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            self.repo_combo.setMinimumContentsLength(12)
            self.repo_combo.setToolTip(f"{ro.label} {ro.value}: {ro.help}")
            self._fill_repos(self.repo_combo, None)
            self.repo_combo.currentIndexChanged.connect(self._refresh_command)
            v.addWidget(self.repo_combo)
            v.addWidget(_plain(f"{ro.cli} — {ro.help}", muted=True, small=True))

        # the command's options, by zypper's sections: the first one open, the others folded. The ones people use
        # most go first (zypper lists --no-recommends among the solver options)
        first = [o for f in PROMOTED if (o := cmd.option(f)) is not None and o is not ro]
        sections = [("Command options", list(first))] if first else []
        for o in cmd.options:
            if o is ro or any(o is x for x in first):
                continue
            if not sections or sections[-1][0] != o.section:
                sections.append((o.section, []))
            sections[-1][1].append(o)
        for i, (name, opts) in enumerate(sections):
            v.addSpacing(4)
            box = QWidget()
            bv = QVBoxLayout(box)
            bv.setContentsMargins(0, 0, 0, 0)
            bv.setSpacing(4)
            for o in opts:
                bv.addWidget(self._option_row(o, self.opt_widgets))
            if i == 0 and name == "Command options":
                v.addWidget(_bold(section_title(name)))
                v.addWidget(box)
            else:
                v.addWidget(_fold(ngettext("{section} ({n})", "{section} ({n})", len(opts)).format(
                    section=section_title(name), n=len(opts)), box), 0, Qt.AlignmentFlag.AlignLeft)
                v.addWidget(box)

        # global options, folded
        if not cmd.external and cmd.mode != "none" and self.catalog is not None:
            box = QWidget()
            bv = QVBoxLayout(box)
            bv.setContentsMargins(0, 0, 0, 0)
            bv.setSpacing(4)
            for o in self.catalog.globals:
                if o.meta or o.forbidden:
                    continue
                if o.long == "--non-interactive":
                    bv.addWidget(self._option_row(o, self.glob_widgets, checked=True, enabled=False, extra=_(
                        "Always on here: nobody can answer zypper's questions, so it takes its default answers.")))
                elif cmd.mode == "root" and not o.helper_allows:
                    bv.addWidget(self._option_row(o, self.glob_widgets, enabled=False, extra=_(
                        "Not with a command that changes the system: the helper that runs zypper as administrator "
                        "refuses it.")))
                else:
                    on = cmd.mode == "root" and o.long == "--verbose"  # as the rest of Zypp Desk runs changes
                    bv.addWidget(self._option_row(o, self.glob_widgets, checked=on))
            bv.addWidget(_plain(_("Not offered: the options that point zypper at another root, configuration, cache "
                                  "or repository folder, or that add repositories or trust keys on their own "
                                  "(--root, --config, --plus-repo, --gpg-auto-import-keys…)."), muted=True,
                                small=True))
            v.addSpacing(4)
            v.addWidget(_fold(_("Global options (-v, --no-refresh…)"), box), 0, Qt.AlignmentFlag.AlignLeft)
            v.addWidget(box)
        v.addStretch(1)
        return w

    def _option_row(self, o, into, checked=False, enabled=True, extra=""):
        row = QWidget()
        rv = QVBoxLayout(row)
        rv.setContentsMargins(0, 0, 0, 2)
        rv.setSpacing(0)
        if o.takes_value:
            h = QHBoxLayout()
            h.setSpacing(8)
            h.addWidget(_plain(f"{o.label} {o.value}".strip(), wrap=False, font=mono()))
            if o.choices:
                field = QComboBox()
                field.setEditable(True)
                field.addItem("")
                field.addItems(o.choices)
                field.lineEdit().setPlaceholderText(o.value)
                field.currentTextChanged.connect(self._refresh_command)
                wheel_guard(field)
            else:
                field = QLineEdit()
                field.setPlaceholderText(o.value)
                field.textChanged.connect(self._refresh_command)
            field.setAccessibleName(f"{o.label} {o.value}".strip())
            field.setMinimumWidth(160)
            field.setMaximumWidth(340)
            h.addWidget(field, 1)
            h.addStretch(0)
            rv.addLayout(h)
            indent = 0
        else:
            field = QCheckBox(o.label)
            field.setFont(mono())
            field.setChecked(checked)
            field.toggled.connect(self._refresh_command)
            rv.addWidget(field)
            indent = 24
        field.setEnabled(enabled)
        text = o.help + (("\n" + extra) if extra else "")
        if text.strip():
            hl = _plain(text.strip(), muted=True, small=True)
            hl.setContentsMargins(indent, 0, 0, 0)
            rv.addWidget(hl)
        if extra:
            field.setToolTip(extra)
        into.append((o, field))
        return row

    def _fill_repos(self, combo, keep):
        combo.blockSignals(True)
        combo.clear()
        combo.addItem(_("(any)"), None)
        for r in self.repos:
            name = r.get("name") or r["alias"]
            combo.addItem(name if name == r["alias"] else f"{name} ({r['alias']})", r["alias"])
        if keep:
            i = combo.findData(keep)
            combo.setCurrentIndex(max(0, i))
        combo.blockSignals(False)

    # ------------------------------------------------------------------ the command of the form
    @staticmethod
    def _value(field):
        if isinstance(field, QCheckBox):
            return True if field.isChecked() else None
        text = field.currentText() if isinstance(field, QComboBox) else field.text()
        text = text.strip()
        return text or None

    def form_state(self):
        """(globals on, options on, arguments, repository) of the form. Raises ValueError for arguments that cannot
        be read (a quote not closed)."""
        globs = [(o, val) for o, f in self.glob_widgets if f.isEnabled() and (val := self._value(f)) is not None]
        opts = [(o, val) for o, f in self.opt_widgets if (val := self._value(f)) is not None]
        args = []
        if self.arg_edit is not None and self.arg_edit.text().strip():
            args = [os.path.expanduser(a) if a.startswith("~/") else a for a in shlex.split(self.arg_edit.text())]
        repo = self.repo_combo.currentData() if self.repo_combo is not None else None
        return globs, opts, args, repo

    def form_args(self, dry_run=False):
        """zypper's arguments for the form, or raises LineError / ValueError."""
        globs, opts, args, repo = self.form_state()
        return zyppcmds.compose(self.cmd, globs, opts, args, repo, dry_run=dry_run)

    def _refresh_command(self, *_a):
        cmd = self.cmd
        self.copied.setText("")
        self.parsed = None
        problem = None
        if cmd is None:
            self.cmd_view.setText("zypper …")
        elif cmd.mode == "none":  # the form says why, in a box under the title
            self.cmd_view.setText("zypper " + cmd.name)
        else:
            try:
                args = self.form_args()
                self.parsed = zyppcmds.analyse(args, self.catalog, add_n=False)
            except ValueError as e:  # LineError too
                problem = str(e)
                self.cmd_view.setText("zypper " + cmd.name + " …")
            else:
                self.cmd_view.setText(self._step(self.parsed).display())
        missing = self.parsed is not None and self._missing_arguments()
        if problem:
            self.cmd_info.setStyleSheet(f"color: {RED};")
            self.cmd_info.setText(problem)
        elif missing:  # zypper would only say "too few arguments" (after the password, for a change)
            self.cmd_info.setStyleSheet(f"color: {ORANGE};")
            self.cmd_info.setText(_("Write first what it works on ({what}).").format(
                what=in_sentence(arg_label(cmd.args_kind))))
        else:
            self.cmd_info.setStyleSheet("color: palette(placeholder-text);")
            self.cmd_info.setText(self._command_note(cmd))
        ok = self.parsed is not None and cmd is not None and cmd.mode != "none" and not missing
        shown = self._step(self.parsed).display() if self.parsed is not None else ""
        self.b_copy.setEnabled(self.parsed is not None)
        self.b_copy.setToolTip(_("Copy the command to the clipboard: {command}").format(command=shown) if shown else
                               _("Fill in the form first."))
        self.b_run.setEnabled(ok)
        # it names the command it runs; "…" when the question comes first (a change)
        change = cmd is not None and cmd.mode == "root" and not (self.parsed is not None and self.parsed.dry_run)
        if cmd is None:
            self.b_run.setText(_("Run this command"))
        elif change:
            self.b_run.setText(_("Run “zypper {command}”…").format(command=cmd.name))
        else:
            self.b_run.setText(_("Run “zypper {command}”").format(command=cmd.name))
        if cmd is not None and cmd.mode == "none":
            self.b_run.setToolTip(zyppcmds.reason_text(cmd))
        elif problem:
            self.b_run.setToolTip(problem)
        elif missing:
            self.b_run.setToolTip(_("Write first what it works on ({what}).").format(
                what=in_sentence(arg_label(cmd.args_kind))))
        elif change:
            self.b_run.setToolTip(_("Asks first, then runs it at once as administrator, with the password (it is "
                                    "not a prepared change): {command}").format(command=shown or "zypper " + cmd.name))
        elif cmd is not None and cmd.mode == "root":  # with --dry-run: it changes nothing, but needs the password
            self.b_run.setToolTip(_("Runs it at once with --dry-run, as administrator: zypper shows what it would do "
                                    "and changes nothing. It needs the administrator password: {command}. The "
                                    "output goes to the terminal below.").format(command=shown or "zypper " + cmd.name))
        elif cmd is not None:
            self.b_run.setToolTip(_("Runs it at once, as you, without the password: {command}. The output goes to "
                                    "the terminal below.").format(command=shown or "zypper " + cmd.name))
        else:
            self.b_run.setToolTip(_("Choose a command in the list first."))
        self.b_sim.setVisible(cmd is not None and cmd.has_dry_run)
        self.b_sim.setEnabled(ok)
        self.b_sim.setToolTip(_("Runs it with --dry-run at once: zypper shows what it would do and changes nothing. "
                                "It still needs the administrator password when the command needs it."))
        # disabled, it says why, as the Run button does (missing arguments, a quote not closed, no command)
        plan, why = self.queue_plan() if ok else (None, problem or self.b_run.toolTip())
        self.b_queue.setText(_("Prepare this command"))
        self.b_queue.setEnabled(bool(plan))
        self.b_queue.setToolTip(ngettext(
            "Prepares its change in the bar at the bottom, to look at, simulate and do with the rest. Nothing changes "
            "now.",
            "Prepares its {n} changes in the bar at the bottom, to look at, simulate and do with the rest. Nothing "
            "changes now.",
            len(plan)).format(n=len(plan)) if plan else (why or ""))
        self._focus = "form"
        self._update_primary()

    # ------------------------------------------------------------------ one green button at a time
    def _update_primary(self):
        """The Run button of the area used last is the green one: the typed line's when you are typing a command
        there, the form's otherwise."""
        if not hasattr(self, "b_run"):
            return  # still building the page
        line_on = self._focus == "line" and bool(self.line.text().strip())
        for b, on in ((self.line_run, line_on), (self.b_run, not line_on)):
            if bool(b.property("primary")) != on:
                b.setProperty("primary", on)
                b.style().unpolish(b)
                b.style().polish(b)

    def _line_edited(self):
        self._focus = "line"
        self._line_note()
        self._update_line_button()

    @staticmethod
    def _typed_words(text):
        """The typed line as it would be shown in a button: 'zypper se vlc' (sudo left out), or None."""
        try:
            tokens = shlex.split(text)
        except ValueError:
            return None
        if tokens and tokens[0] == "sudo":
            tokens = tokens[1:]
        if tokens and tokens[0] in ("zypper", zyppcmds.ZYPPER):
            tokens = tokens[1:]
        return tokens or None

    def _update_line_button(self):
        """“Run “zypper se vlc””: the button names what was typed (only the command, when the line is long), with
        “…” when a question comes first."""
        text = self.line.text().strip()
        parsed = None
        if text and self.catalog is not None:
            try:
                parsed = zyppcmds.parse_line(text, self.catalog)
            except ValueError:  # LineError: the button stays generic; pressing it says what is wrong
                parsed = None
        if not text:
            label, tip = _("Run this line"), _("Type a zypper command first, for example: zypper se vlc")
        elif parsed is None or parsed.command is None:
            label, tip = _("Run this line"), _("Runs the typed line, or says what is wrong with it.")
        else:
            words = self._typed_words(text) or []
            shown = "zypper " + " ".join(words)
            if len(shown) > 24 and parsed.at is not None:
                shown = "zypper " + parsed.args[parsed.at]
            change = parsed.root and not parsed.dry_run
            label = (_("Run “{command}”…") if change else _("Run “{command}”")).format(command=shown)
            if change:
                tip = _("Asks first, then runs it at once as administrator, with the password (it is not a "
                        "prepared change): {command}").format(command=parsed.display())
            elif parsed.root:
                tip = _("Runs it at once with --dry-run, as administrator: zypper shows what it would do and changes "
                        "nothing. It needs the administrator password: {command}. The output goes to the terminal "
                        "below.").format(command=parsed.display())
            else:
                tip = _("Runs it at once, as you, without the password: {command}. The output goes to the terminal "
                        "below.").format(command=parsed.display())
        self.line_run.setText(label)
        self.line_run.setToolTip(tip)
        self.line_run.setEnabled(bool(text))
        self._update_primary()

    def _missing_arguments(self):
        """zypper's usage asks for an argument (<…>) and the field is empty, and no option takes its place ('--all',
        a .repo file with 'addrepo --repo')."""
        cmd = self.cmd
        if cmd is None or not cmd.args_required or cmd.external:
            return False
        used, plain = zyppcmds.split_rest(cmd, self.parsed.rest)
        if plain:
            return False
        instead = {"--all", "--local", "--remote", "--medium-type"} | ({"--repo"} if cmd.name == "addrepo" else set())
        return not any(o.long in instead for o, _v in used)

    @staticmethod
    def _command_note(cmd):
        if cmd is None:
            return ""
        if cmd.mode == "none":
            return _("It cannot run from here.")
        if cmd.external:
            return _("It runs as you, as it is: a program of its own takes no global options.")
        if cmd.mode == "user":
            return _("-n is always added: zypper cannot ask you anything here. It runs as you, without the password.")
        return _("-n is always added: zypper cannot ask you anything here, so it takes its default answers. It runs "
                 "as administrator, after a question.")

    @staticmethod
    def _step(parsed):
        # a command written by hand goes through the helper's trust mode: the password every time
        return Step("zypper", parsed.args, root=parsed.root, trust=True)

    # ------------------------------------------------------------------ the queue
    @staticmethod
    def _run_label(cmd):
        """The label of the form's Run button for this command (the messages below name it)."""
        if cmd is None:
            return _("Run this command")
        return (_("Run “zypper {command}”…") if cmd.mode == "root" else _("Run “zypper {command}”")).format(
            command=cmd.name)

    def queue_plan(self):
        """The prepared changes of the form: ([Action], None), or (None, why it cannot be prepared)."""
        cmd = self.cmd
        run = self._run_label(cmd)
        if cmd is None or not cmd.queue_kind:
            return None, _("Installs, removals, locks, languages and repository changes can be prepared. For this "
                           "one, use the button {button}.").format(button=run)
        try:
            globs, opts, args, repo = self.form_state()
        except ValueError as e:
            return None, str(e)
        extra = [o.label for o, _v in globs if not (set(o.flags) & QUEUE_IGNORES_GLOBALS)]
        if extra:
            return None, _("The prepared changes run their own commands: these global options do not go with them: "
                           "{opts}. Use the button {button}.").format(opts=", ".join(extra), button=run)
        carried = QUEUE_CARRIES[cmd.name]
        names = {}
        for o, val in opts:
            if (o.long or o.short) not in carried:
                return None, _("A prepared change cannot carry {option}. Use the button {button}, or leave it "
                               "out.").format(
                    option=o.cli, button=run)
            names[o.long or o.short] = val
        for a, b in OPPOSITES:
            if a in names and b in names:
                return None, _("{a} and {b} go against each other.").format(a=a, b=b)
        if not args:
            return None, _("Write first what it works on ({what}).").format(what=in_sentence(arg_label(cmd.args_kind)))
        k = cmd.queue_kind
        typ = names.get("--type") or "package"
        where = repo or names.get("--from") or names.get("--repo") or ""
        if k in ("install", "remove"):
            out = []
            for n in args:
                if is_file_target(n):
                    return None, _("A downloaded file is prepared from the file itself (open it with Zypp Desk), "
                                   "which checks it first. Use the button {button} to install it as it "
                                   "is.").format(button=run)
                t = n if typ == "package" else f"{typ}:{n}"
                if k == "install":
                    if where and typ != "package":
                        return None, _("From one repository, only packages can be prepared. Use the button "
                                       "{button}.").format(button=run)
                    if where:
                        t = f"{where}:{t}"
                    out.append(Action("install", t, oldpackage=bool(names.get("--oldpackage"))))
                else:
                    out.append(Action("remove", t, **({"clean_deps": True} if names.get("--clean-deps") else {})))
            return out, None
        if k in ("lock", "unlock"):  # "From the repository" sets --repo (it is not among the options then)
            return [Action(k, n, type=typ, repo=repo or names.get("--repo") or "") for n in args], None
        if k in ("locale-add", "locale-remove"):
            return [Action(k, n) for n in args], None
        if k == "repo-remove":
            return [Action(k, n) for n in args], None
        prio = names.get("--priority")
        if prio is not None:
            if not (str(prio).isascii() and str(prio).isdigit() and int(prio) >= 1):
                return None, _("The priority must be a whole number, 1 or more.")
            prio = int(prio)
        if k == "repo-add":
            if len(args) != 2:
                return None, _("A repository is prepared from its address and an alias (two words). A .repo file "
                               "goes through the button {button} or the Sources page.").format(button=run)
            url, alias = args
            o = dict(url=url, name=names.get("--name") or alias, autorefresh=bool(names.get("--refresh")))
            if names.get("--disable"):
                o["enabled"] = False
            if names.get("--keep-packages"):
                o["keeppackages"] = True
            if prio is not None:
                o["priority"] = prio
            gpg = ("off" if names.get("--no-gpgcheck") else
                   "allow-unsigned-repo" if names.get("--gpgcheck-allow-unsigned-repo") else
                   "allow-unsigned-package" if names.get("--gpgcheck-allow-unsigned-package") else "default")
            o["gpg"] = gpg
            return [Action("repo-add", alias, **o)], None
        # repo-modify
        o = {}
        if names.get("--enable"):
            o["enabled"] = True
        if names.get("--disable"):
            o["enabled"] = False
        if names.get("--refresh") or names.get("-r"):
            o["autorefresh"] = True
        if names.get("--no-refresh") or names.get("-R"):
            o["autorefresh"] = False
        if names.get("--keep-packages"):
            o["keeppackages"] = True
        if names.get("--no-keep-packages"):
            o["keeppackages"] = False
        if prio is not None:
            o["priority"] = prio
        if names.get("--name"):
            o["name"] = names["--name"]
        if not o:
            return None, _("Choose first what to change.")
        return [Action("repo-modify", n, **dict(o)) for n in args], None

    def put_in_queue(self):
        plan, why = self.queue_plan()
        if not plan:
            self.copied.setText(why or "")
            return
        with self.ctx.queue.batch():
            for a in plan:
                self.ctx.queue.add(a)
        self.copied.setText(ngettext("{n} change prepared in the bar at the bottom.",
                                     "{n} changes prepared in the bar at the bottom.", len(plan)).format(n=len(plan)))
        # the button shows it too, for a moment
        self.b_queue.setText(_("Prepared ✓"))
        QTimer.singleShot(2500, lambda: self.b_queue.setText(_("Prepare this command")))

    # ------------------------------------------------------------------ copy, simulate, run
    def copy_command(self):
        if self.parsed is not None:
            QGuiApplication.clipboard().setText(self._step(self.parsed).display())
            self.copied.setText(_("Copied."))

    def simulate(self):
        if self.cmd is None or not self.cmd.has_dry_run:
            return
        try:
            parsed = zyppcmds.analyse(self.form_args(dry_run=True), self.catalog, add_n=False)
        except ValueError as e:
            self.cmd_info.setText(str(e))
            return
        self._run(parsed, _("Simulate: zypper {command}").format(command=self.cmd.name))

    def run_form(self):
        if self.parsed is None or self.cmd is None or self.cmd.mode == "none":
            return
        self._run(self.parsed, _("zypper {command}").format(command=self.cmd.name))

    def run_typed(self):
        text = self.line.text()
        if self.catalog is None:
            return
        try:
            parsed = zyppcmds.parse_line(text, self.catalog)
        except zyppcmds.LineError as e:
            self._line_note(str(e), error=True)
            return
        self.line.remember(text.strip())
        self._line_note(" ".join(parsed.notes))
        name = parsed.command.name if parsed.command is not None else ""
        self._run(parsed, _("zypper {command}").format(command=name).strip())

    def _line_note(self, text="", error=False):
        if not text:
            text = _("All of zypper, with the output in the terminal below. Commands that change the system go "
                     "through the same question and the password; the options that change zypper's root or its "
                     "configuration are not accepted (--root, --config…).")
        self.line_info.setStyleSheet(f"color: {RED};" if error else "color: palette(placeholder-text);")
        self.line_info.setText(text)

    def _run(self, parsed, title):
        """Read-only commands and simulations at once; a change after the question. Always through ctx.run, so the
        output goes to the terminal panel. 'remove' and 'verify' are simulated before the question."""
        step = self._step(parsed)
        change = parsed.root and not parsed.dry_run
        if change and self._simulate_first(parsed):
            return self._simulate_then_ask(parsed, step, title)
        if change and not self._ask(parsed, step):
            return False
        on_done = (lambda ok: self._changed()) if change else None
        return self.ctx.run([step], title, on_done=on_done)

    @staticmethod
    def _simulate_first(parsed):
        cmd = parsed.command
        return cmd is not None and cmd.name in SIMULATE_FIRST and cmd.has_dry_run and not cmd.external

    def _terminal_note(self, text, kind="info"):
        view = getattr(getattr(self.ctx, "terminal", None), "view", None)
        if view is not None:
            view.note(text, kind)

    def _simulate_then_ask(self, parsed, step, title):
        """The same command with --dry-run first (it asks for the password, as any simulation of a change); then
        the question, with everything it would remove."""
        sim = Step("zypper", dry_run_args(parsed), root=True, lang="C", capture=True, cond="always", trust=True)
        self._terminal_note(_("“zypper {command}” can also take away packages you did not name: it is simulated "
                              "first, so that you see everything it would remove.").format(
            command=parsed.command.name))
        return self.ctx.run([sim], _("Simulate: zypper {command}").format(command=parsed.command.name),
                            on_done=lambda ok: self._simulated(sim, parsed, step, title))

    def _simulated(self, sim, parsed, step, title):
        from ..simulation import parse_dry_run, summary_lines
        if sim.code in (126, 127):
            return False  # the password was not given: nothing was simulated, nothing to ask
        res = parse_dry_run(sim.output, source="zypper " + parsed.command.name, code=sim.code)
        for line in summary_lines(res):
            self._terminal_note(line, "ok" if res["ok"] else "error")
        if not res["ok"]:
            question.ask_change(
                self, _("zypper found a problem. Nothing has been changed."), window_title=_("Expert"),
                icon_name="dialog-warning", password=False, help_topic="expert",
                extra=[question.box("warn", "\n\n".join(res["problems"][:3]) + "\n\n" + _(
                    "It does not run: zypper would stop on it too, as it cannot ask you anything here (-n). Change "
                    "the command and try again."), _("Problems"))],
                commands_=[sim.display()], commands_title=_("The simulation:"),
                buttons=[("no", _("Close"), False)])
            return False
        if not res["groups"]:
            question.ask_change(
                self, _("Nothing to do."), window_title=_("Expert"), icon_name="dialog-information",
                password=False, help_topic="expert",
                lead=_("The simulation says zypper would change nothing, so it does not run."),
                commands_=[sim.display()], commands_title=_("The simulation:"),
                buttons=[("no", _("Close"), False)])
            return False
        _used, plain = zyppcmds.split_rest(parsed.command, parsed.rest)
        removed = [it["name"] for it in res["groups"].get("to-remove", [])]
        unasked = unasked_removals(parsed.command.name, plain, removed)
        if not self._ask(parsed, step, sim=res, unasked=unasked):
            return False
        return self.ctx.run([step], title, on_done=lambda ok: self._changed())

    def _changed(self):
        after = getattr(self.ctx, "after_change", None)
        if after is not None:
            after()

    def _ask(self, parsed, step, sim=None, unasked=()):
        """The question before a change: what it is in zypper's words, what it means, careful notes, the exact
        command and the password. 'Not yet' is the default: Enter never starts it. sim: the result of its
        simulation (simulation.parse_dry_run), shown as the changes it would make; unasked: what it would remove
        that was not named, in a red box (then the yes says it removes them too)."""
        cmd = parsed.command
        used, plain = zyppcmds.split_rest(cmd, parsed.rest)
        what = cmd.summary or cmd.name
        detail = cmd.description.split("\n\n")[0] if cmd.description else ""
        if detail.rstrip(".") == what.rstrip("."):
            detail = ""
        items = [(EFFECT_ICONS.get(cmd.effect, "utilities-terminal"), what, detail)]
        if plain:
            shown = " ".join(plain[:12]) + (" …" if len(plain) > 12 else "")
            items.append(("document-edit|edit-entry", _("On: {names}").format(names=shown), "",
                          plain if len(plain) > 12 else None))
        extra = []
        yes = _("Yes, run it")
        if sim is not None:
            items += simulation_items(sim, unasked)
            n = len(unasked)
            if n:
                names = ", ".join(unasked[:15]) + (" …" if n > 15 else "")
                if cmd.name == "remove":
                    text = _("They need a package you are removing, so zypper would take them away with it: {names}. "
                             "Nothing has been removed. Usually the right thing is not to go ahead: something you "
                             "use still needs it.").format(names=names)
                    head = ngettext("{n} package you did not choose would be removed too",
                                    "{n} packages you did not choose would be removed too", n).format(n=n)
                    yes = ngettext("Yes, remove it too", "Yes, remove these {n} too", n).format(n=n)
                elif cmd.name == "dist-upgrade":
                    text = _("With this upgrade, zypper would remove: {names}. Nothing has been removed yet. Some may be "
                             "programs of yours: openSUSE has a list of names it has retired, and the upgrade takes them "
                             "away wherever they came from. The Updates page keeps the ones that did not come from "
                             "openSUSE.").format(names=names)
                    head = ngettext("{n} package would be removed", "{n} packages would be removed", n).format(n=n)
                else:
                    text = _("To fix the dependencies, zypper would remove: {names}. Nothing has been removed yet. "
                             "Make sure you do not use them.").format(names=names)
                    head = ngettext("{n} package would be removed", "{n} packages would be removed", n).format(n=n)
                extra.append(question.box("error", text, head))
        return question.confirm(
            self, _("Run “zypper {command}”?").format(command=cmd.name), yes,
            window_title=_("Expert"), icon_name="utilities-terminal", items=items, extra=extra,
            means=means_text(cmd), help_topic="expert",
            warning=warnings_for(cmd, used), commands_=[step.display()])

    def header_actions(self):
        return []
