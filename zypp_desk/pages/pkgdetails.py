# SPDX-License-Identifier: GPL-3.0-or-later
"""The package card: name, state, actions and the tabs Information, Versions, Dependencies, Files, Changes.

The same card is used by the Packages and the Updates pages. The host page gives it:
  host.updates        {name: update} from 'zypper list-updates'
  host.locked_names   names with a lock
  host.pkg_icon(d)    the icon of a package
and it shows packages as the search returns them (backend.search: name, kind, summary, versions, installed…).
What is not an RPM package (a Flatpak app, a firmware, a site that did not answer) goes through show_simple():
Information and the host's own tabs, without the RPM ones.
"""

import html
import os
import re
from functools import cmp_to_key

from PySide6.QtCore import QEvent, QLocale, QObject, QSize, QStandardPaths, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QTextOption
from PySide6.QtWidgets import (QAbstractButton, QApplication, QFileDialog, QFrame, QHBoxLayout, QLabel, QMenu,
                               QMessageBox, QPlainTextEdit, QStackedWidget, QTabWidget, QTextBrowser, QToolButton,
                               QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from .. import appinfo, backend, contextmenu, question
from .. import host as system  # the computer the window looks after ('host' is the page here)
from ..i18n import _, dots, pgettext
from ..style import BLUE, GREEN, GREY, ORANGE, RED
from ..tasks import run_async
from ..txqueue import Action, TxQueue
from ..ui import tip_text  # noqa: I001
from ..ui import FlowLayout, button, error_box, focus_chain, heading, icon, info_box, middle_hint, mono, muted, plain
from .markbar import PREPARES_TEXT, amp, prepares_line

DEP_LABELS = {"Provides": _("Provides"), "Requires": _("Requires"), "Recommends": _("Recommends"),
              "Suggests": _("Suggests"), "Conflicts": _("Conflicts"), "Obsoletes": _("Obsoletes"),
              "Supplements": _("Supplements")}
# what zypper calls the installed packages that no repository carries
NO_REPO = ("(System Packages)", "@System")
LABEL_CSS = f"padding-right:14px;padding-bottom:3px;color:{GREY};vertical-align:top"
RPM_TABS = 4  # Versions, Dependencies, Files, Changes (after Information)
NAME_FITS = 14  # a longer name in a button label: "Remove it…" instead (the name is right above, in the title)


def repo_text(repo):
    """A repository as the card shows it: zypper's '(System Packages)' means no repository has that version."""
    if not repo or repo in NO_REPO:
        return _("not in any repository")
    return repo


def size_text(text):
    """zypper's size ('73.9 MiB', always with a dot) in the user's own format ('73,9 MiB')."""
    m = re.fullmatch(r"\s*([\d.]+)\s*([KMGT]?)i?B\s*", text or "")
    if not m:
        return text or ""
    try:
        value = float(m.group(1))
    except ValueError:
        return text
    n = int(value * 1024 ** {"": 0, "K": 1, "M": 2, "G": 3, "T": 4}[m.group(2)])
    return QLocale().formattedDataSize(n, 1)


ABOUT = "<!--about-->"  # where the full description of a program goes in the text of a card (show_simple)


def paragraphs(text):
    """zypper info cuts the description at 80 columns: join the lines of each paragraph again (a line that
    starts a list item starts a new paragraph)."""
    out, cur = [], []
    for line in (text or "").splitlines():
        s = line.strip()
        if not s:
            if cur:
                out.append(" ".join(cur))
                cur = []
            continue
        if cur and re.match(r"([-*•+]|\d+[.)])\s", s):
            out.append(" ".join(cur))
            cur = []
        cur.append(s)
    if cur:
        out.append(" ".join(cur))
    return out


def signature_state(name):
    """(state, key ID) of an installed package; state is 'checked' (signed with a key in rpm's keyring, so rpm
    checked it when it was installed), 'unsigned', 'unknown-key' or '' (unknown). Runs rpm (on the computer the
    window looks after): call it in a thread."""
    # rpm -qi as text that may not be UTF-8 (some packages use Latin-1): only the Signature line matters
    p = system.run(["rpm", "-qi", "--", name], capture_output=True, text=True, errors="replace", env=backend.ENV_C)
    line = next((x.split(":", 1)[1].strip() for x in p.stdout.splitlines() if x.startswith("Signature")), "")
    if not line:
        return "", ""
    if line.startswith("(none)"):
        return "unsigned", ""
    m = re.search(r"Key ID ([0-9a-fA-F]+)", line)
    if not m:
        return "", ""
    keyid = m.group(1).lower()
    # rpm 4 names keys gpg-pubkey-<short key ID>, rpm 6 gpg-pubkey-<fingerprint>: both end with the key ID
    keys = backend.rpm_query(["-q", "gpg-pubkey", "--qf", "%{VERSION}\n"]).lower().split()
    known = any(k.endswith(keyid[-8:]) for k in keys)
    return ("checked" if known else "unknown-key"), keyid


def plan_download(name, kind, source, info=None, best=None):
    """What "Download…" of the package card fetches (runs zypper: call it in a thread). source: the source package
    (.src.rpm) instead of the package. info: what zypper info said of it, when the card has it already; best: the
    newest edition in a repository (for a source package listed by the search, kind "srcpackage").

    Returns dict(target, what, repo) — target is what 'zypper download' takes, what is "name version" for people;
    or dict(other=True, …) when only another version of the source is there (with "wanted", the one that is not);
    or dict(problem=text) when there is nothing to download (no repository has it; no source repository)."""
    if kind == "srcpackage":
        if not source:
            return dict(problem=_("{name} is a source package: choose “The source (.src.rpm)…”.").format(name=name))
        edition = best or ""
        return dict(target=f"srcpackage:{name}={edition}" if edition else f"srcpackage:{name}",
                    what=f"{name} {backend.without_epoch(edition)}".strip(), repo="")
    info = info if isinstance(info, dict) and info.get("Version") else backend.info(name, kind)
    if not source:
        target = backend.binary_target(name, info)
        if not target:
            return dict(problem=_("No enabled repository has {name}: there is nothing to download.").format(
                name=name))
        return dict(target=target, what=f"{name} {info.get('Version', '')}".strip(), repo=info.get("Repository", ""))
    src = backend.source_package(info)
    if not src:
        return dict(problem=_("zypper does not say which source package {name} was built from.").format(name=name))
    sname, sedition = src
    editions = backend.source_editions(sname)
    exact = [e for e in editions if backend.without_epoch(e["edition"]) == sedition]
    if exact:
        return dict(target=f"srcpackage:{sname}={exact[0]['edition']}", what=f"{sname} {sedition}",
                    repo=exact[0]["repo"])
    if editions:
        e = editions[0]
        version = backend.without_epoch(e["edition"])
        return dict(target=f"srcpackage:{sname}={e['edition']}", what=f"{sname} {version}", repo=e["repo"],
                    other=True, wanted=f"{sname} {sedition}", version=version)
    off = backend.disabled_repos_like("source", "src")
    text = _("None of your enabled repositories has the source of {name} ({source}).").format(
        name=name, source=f"{sname} {sedition}")
    if off:
        text += " " + _("The sources are in a repository of their own, which is disabled: {names}. Enable it in "
                        "Sources, refresh it, and try again.").format(names=", ".join(off))
    else:
        text += " " + _("The sources are usually in a repository of their own (for openSUSE, repo-source): add or "
                        "enable it in Sources, refresh it, and try again.")
    return dict(problem=text)


def link_or_text(url):
    """A web address as a link only when it is http or https (never smb:, file: or a program's own scheme)."""
    e = html.escape(url or "", quote=True)
    if re.match(r"https?://[^\s]+$", url or "", re.I):
        return f'<a href="{e}">{e}</a>'
    return e


def table(rows):
    """(label, value html) rows as the card's two-column table; the labels are escaped here."""
    return "<table cellspacing='0'>" + "".join(
        f"<tr><td style='{LABEL_CSS}'>{html.escape(k)}</td><td style='padding-bottom:3px'>{v}</td></tr>"
        for k, v in rows if v) + "</table>"


class _Apart(QWidget):
    """A button that prepares nothing (Download…), with a line before it that sets it apart from those that do.
    The line shows only when something is before it on the same line: when the row of buttons wraps (a narrow card)
    it starts the next line, and a line there would point at nothing. Its room stays the same either way, so the
    row is never laid out again because of it."""

    def __init__(self, widget, parent=None):
        super().__init__(parent)
        h = QHBoxLayout(self)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(6)
        self.line = QFrame(self)
        self.line.setFrameShadow(QFrame.Shadow.Sunken)
        self.line.setFixedSize(3, max(12, widget.sizeHint().height() - 8))
        h.addWidget(self.line, 0, Qt.AlignmentFlag.AlignVCenter)
        h.addWidget(widget)
        self._draw()

    def _draw(self):
        self.line.setFrameShape(QFrame.Shape.VLine if self.x() > 0 else QFrame.Shape.NoFrame)

    def moveEvent(self, ev):
        super().moveEvent(ev)
        self._draw()


class CardTabs(QTabWidget):
    """The tabs of a card. In a card that scrolls inside its page (room_in()), a text that does not get enough room
    grows to its whole height, and only the card has a scroll bar: never two, one beside the other."""
    ENOUGH = 200  # with this height, a text scrolls on its own and the card does not have to

    def __init__(self, parent=None):
        super().__init__(parent)
        self._scroll = None
        self._rest = None  # () → the height that everything else of the card takes, at a width
        self._height = 0
        self._soon = QTimer(self)
        self._soon.setSingleShot(True)
        self._soon.setInterval(0)
        self._soon.timeout.connect(self._measure)

    def room_in(self, scroll, rest):
        """The card is in this QScrollArea; rest(width): the height of the rest of the card."""
        self._scroll, self._rest = scroll, rest
        scroll.viewport().installEventFilter(self)
        self.currentChanged.connect(lambda _i: self._soon.start())
        for i in range(self.count()):
            self.watch(self.widget(i))

    def watch(self, page):
        """A page of text: measured again when what it says changes."""
        if self._scroll is not None and isinstance(page, QTextBrowser):
            page.document().documentLayout().documentSizeChanged.connect(lambda _s: self._soon.start())

    def eventFilter(self, _obj, ev):
        if ev.type() == QEvent.Type.Resize:
            self._soon.start()
        return False

    def look(self):
        """Something else of the card changed."""
        if self._scroll is not None:
            self._soon.start()

    def _measure(self):
        page = self.currentWidget()
        if self._scroll is None or page is None:
            return
        height = grown = 0
        if isinstance(page, QTextBrowser):
            view = self._scroll.viewport()
            room = view.height() - self._rest(view.width())
            need = int(page.document().size().height()) + 2 * page.frameWidth() + self.height() - page.height() + 2
            grown = room < min(need, self.ENOUGH)
            height = need if grown else min(need, room)
            page.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff if grown else
                                            Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        if height != self._height:
            self._height = height
            self.updateGeometry()

    def hasHeightForWidth(self):
        return False if self._height else super().hasHeightForWidth()

    def sizeHint(self):
        s = super().sizeHint()
        return QSize(s.width(), self._height) if self._height else s


class FitTabs(QObject):
    """The tabs of a card, always all in sight (the review of 2.0, R-25: at 940 px, "Files" and "Changes" were only
    reached with two arrows of 16 px). When their names do not fit the card, shorter ones (pgettext "tab-short":
    "Info", "Deps."…; the whole name in the tab's tooltip and for screen readers); when not even those fit, the
    tabs that do not fit go into "More ▾" at the right of the tab bar, and the tab shown always stays in the bar.

    The card says what it wants with label() and want(); this class alone shows and hides the tabs (setTabVisible).
    Nothing is kept of the menu: it is filled each time it opens."""

    def __init__(self, tabs):
        super().__init__(tabs)
        self.tabs = tabs
        self.labels = {}  # tab page → (name, short name or "")
        self.off = set()  # tab pages the card does not want now (the RPM tabs of a Flatpak app…)
        self.level = "long"  # "long", "short" or "more": how the names fit now
        self._busy = False
        more = QToolButton(tabs)
        more.setObjectName("tabs_more")
        more.setText(pgettext("tab-short", "More") + " ▾")
        more.setAccessibleName(_("More tabs"))
        more.setToolTip(_("The tabs that do not fit this narrow card: choose one to see it."))
        more.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        more.setAutoRaise(True)
        more.setStyleSheet("QToolButton::menu-indicator { image: none; width: 0px; }")
        menu = QMenu(more)
        menu.aboutToShow.connect(self._fill_menu)
        more.setMenu(menu)
        tabs.setCornerWidget(more, Qt.Corner.TopRightCorner)
        more.hide()
        tabs.installEventFilter(self)
        tabs.currentChanged.connect(self._current_changed)

    @property
    def more(self):
        return self.tabs.cornerWidget(Qt.Corner.TopRightCorner)

    def label(self, page, name, short=""):
        """The name of a tab (and a shorter one for a narrow card)."""
        self.labels[page] = (name, short or "")
        self.fit()

    def want(self, page, on):
        if on:
            self.off.discard(page)
        else:
            self.off.add(page)

    def eventFilter(self, obj, ev):
        if obj is self.tabs and ev.type() in (QEvent.Type.Resize, QEvent.Type.Show):
            self.fit()
        return False

    def _texts(self, pages, short):
        t, bar = self.tabs, self.tabs.tabBar()
        for p in pages:
            i = t.indexOf(p)
            name, small = self.labels.get(p) or (t.tabText(i), "")
            text = small if short and small else name
            if t.tabText(i) != text:
                t.setTabText(i, text)
            t.setTabToolTip(i, name if text != name else "")
            bar.setAccessibleTabName(i, name)

    def _need(self, pages):
        bar = self.tabs.tabBar()
        return sum(bar.tabSizeHint(self.tabs.indexOf(p)).width() for p in pages)

    def fit(self):
        if self._busy:
            return
        self._busy = True
        try:
            t = self.tabs
            pages = [t.widget(i) for i in range(t.count())]
            wanted = [p for p in pages if p not in self.off]
            more = self.more
            room = t.width() - 6
            shown, level = wanted, "long"
            self._texts(wanted, False)
            if t.isVisible() and t.tabBar().isVisible() and room > 40 and self._need(wanted) > room:
                self._texts(wanted, True)
                level = "short"
                if self._need(wanted) > room:
                    level = "more"
                    room -= more.sizeHint().width() + 4
                    # the tab shown, then the others in their order while they fit: the last ones go into "More"
                    cur = t.currentWidget()
                    shown = [cur] if cur in wanted else []
                    used = self._need(shown)
                    for p in wanted:
                        if p in shown:
                            continue
                        if used + self._need([p]) > room:
                            break
                        shown.append(p)
                        used += self._need([p])
            for p in pages:
                i = t.indexOf(p)
                if t.isTabVisible(i) != (p in shown):
                    t.setTabVisible(i, p in shown)
            if more.isVisibleTo(t) != (level == "more"):
                more.setVisible(level == "more")
                QApplication.postEvent(t, QEvent(QEvent.Type.LayoutRequest))  # the bar makes room for it, or takes it
            self.level = level
        finally:
            self._busy = False

    def _current_changed(self, i):
        # a tab chosen from the code that is in "More ▾" now (Updates keeps the tab that was open): into the bar
        if i >= 0 and not self.tabs.isTabVisible(i) and self.tabs.widget(i) not in self.off:
            self.open(self.tabs.widget(i))

    def hidden(self):
        """The tabs the card wants that are in "More ▾" now."""
        t = self.tabs
        return [t.widget(i) for i in range(t.count()) if t.widget(i) not in self.off and not t.isTabVisible(i)]

    def _fill_menu(self):
        menu = self.more.menu()
        menu.clear()
        for p in self.hidden():
            name = (self.labels.get(p) or (self.tabs.tabText(self.tabs.indexOf(p)), ""))[0]
            menu.addAction(name, lambda p=p: self._from_menu(p))

    def _from_menu(self, page):
        self.open(page)
        self.tabs.tabBar().setFocus(Qt.FocusReason.ShortcutFocusReason)  # its text is the next stop

    def open(self, page):
        """Show a tab of "More ▾": it goes to the bar (another one may go into "More ▾" instead)."""
        i = self.tabs.indexOf(page)
        if i < 0:
            return
        self.tabs.setTabVisible(i, True)
        self.tabs.setCurrentIndex(i)
        self.fit()


def _browser(parent):
    b = QTextBrowser(parent)
    b.setOpenExternalLinks(True)
    # break lines between words only: "org.kde.Platform" or a package name is never cut in two
    b.setWordWrapMode(QTextOption.WrapMode.WordWrap)
    return b


class VersionList(QTreeWidget):
    """The versions of a package: Enter on one does what a double click does (it only prepares it)."""
    enter = Signal(object)

    def keyPressEvent(self, ev):
        if ev.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if self.currentItem() is not None:
                self.enter.emit(self.currentItem())
            ev.accept()
            return
        super().keyPressEvent(ev)


class PackageDetails(QWidget):
    def __init__(self, host, ctx, parent=None):
        super().__init__(parent)
        self.host = host
        self.ctx = ctx
        self.current = None
        self.overrides = {}
        self._info = None
        self._sig = None
        self._extra = []
        self._refocus_from = None  # (widget, its object name) that had the focus before the buttons changed
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.stack = QStackedWidget(self)
        outer.addWidget(self.stack)
        # nothing chosen yet: a hint instead of an empty card
        hint_page, self.hint = middle_hint("", self)
        self.stack.addWidget(hint_page)

        content = QWidget(self)
        v = QVBoxLayout(content)
        v.setContentsMargins(8, 0, 0, 0)
        self.d_name = heading("", 1.3)
        self.d_name.setTextFormat(Qt.TextFormat.PlainText)
        self.d_name.setWordWrap(True)
        self.d_summary = muted("")
        self.d_summary.setTextFormat(Qt.TextFormat.PlainText)
        self.d_state = QLabel("")
        self.d_state.setTextFormat(Qt.TextFormat.PlainText)
        self.d_state.setWordWrap(True)
        self.d_icon = QLabel(self)
        self.d_icon.setFixedSize(60, 60)
        top = QHBoxLayout()
        top.addWidget(self.d_icon, 0, Qt.AlignmentFlag.AlignTop)
        names = QVBoxLayout()
        names.addWidget(self.d_name)
        names.addWidget(self.d_summary)
        names.addWidget(self.d_state)
        top.addLayout(names, 1)
        v.addLayout(top)
        # the buttons wrap onto a second line when the card is narrow (German, a 1100 pixel window)
        btn_box = QWidget(self)
        btns = FlowLayout(btn_box)
        self.btn_box, self.btn_flow = btn_box, btns
        self.b_custom = button("", "download", None, primary=True)  # a host's own main action (web downloads)
        self.b_custom.hide()
        self._custom_slot = None
        self.b_custom.clicked.connect(lambda: self._custom_slot and self._custom_slot())
        # The buttons after b_custom only prepare a change (in the bar at the bottom): nothing happens to the
        # computer until it is confirmed there. They are never green (the green ones change the system now), and a
        # grey line under them says so once (prep_line).
        # a host's own button that only prepares a change (the firmware's Update)
        self.b_qcustom = button("", "system-software-update", None)
        self.b_qcustom.hide()
        self.b_qcustom.clicked.connect(self._qcustom_clicked)
        self._custom_queue = False
        self._flash = QTimer(self)  # "Prepared ✓" for a moment on the host's button that prepares
        self._flash.setSingleShot(True)
        self._flash.setInterval(1600)
        self._flash.timeout.connect(lambda: self.b_qcustom.setText(self._custom_label))
        self._custom_label = ""
        self.b_install = button(_("Install"), "list-add", lambda: self.install_current())
        self.b_update = button(_("Update"), "system-software-update", lambda: self.update_current())
        # (never the method itself: clicked(bool) would arrive as its argument)
        self.b_remove = button(_("Remove…"), "edit-delete", lambda: self.remove_current())
        self.b_keep = button(_("Leave as it is"), "edit-undo", self.unqueue_current)
        self.b_lock = button(_("Lock"), "object-locked", self.lock_current)
        # "Download…" acts at once and prepares nothing: after a line that sets it apart from the buttons that prepare
        self.b_download = button(_("Download it…"), "download")
        dl_menu = QMenu(self.b_download)
        dl_menu.setToolTipsVisible(True)
        dl_menu.addAction(icon("download"), _("The package (.rpm)…"), lambda: self.download_current(False))
        dl_menu.addAction(icon("text-x-script", "text-x-source"), _("The source (.src.rpm)…"),
                          lambda: self.download_current(True))
        self.b_download.setMenu(dl_menu)
        self.dl_box = _Apart(self.b_download, self)
        self.dl_sep = self.dl_box.line
        self._dl_busy = ""  # "Looking…" or "Downloading…" while a download is under way
        for b in (self.b_custom, self.b_qcustom, self.b_install, self.b_update, self.b_remove, self.b_keep,
                  self.b_lock, self.dl_box):
            btns.addWidget(b)
        self._queue_btns = (self.b_qcustom, self.b_install, self.b_update, self.b_remove, self.b_keep, self.b_lock)
        # one button, and "More ▾" with the others (compact): what each one does is the same, with the same words
        self.b_simulate = button("", "media-playback-start", lambda: self.install_current(simulated=True))
        self.b_tobar = button("", "list-add", self.to_bar)  # (its words: what it prepares, in _fold)
        self.b_more = button(_("More"), "application-menu")
        self.b_more.setToolTip(_("More about this: what else can be done with it."))
        self.b_more.setMenu(QMenu(self.b_more))
        self.b_more.menu().setToolTipsVisible(True)
        for b in (self.b_simulate, self.b_tobar, self.b_more):
            b.hide()
            btns.addWidget(b)
        self._offered = []  # what the card offers, in the order of the menus (None: a line)
        v.addWidget(btn_box)
        # every button that only prepares a change says so once, under the row of buttons (the rules of 2.0)
        self.prep_line = prepares_line(self)
        self.prep_line.setTextFormat(Qt.TextFormat.PlainText)
        v.addWidget(self.prep_line)
        self.tabs = CardTabs(self)
        self.tabs.setUsesScrollButtons(True)
        # it may get small (a 1100×700 window with the terminal open): the card must not make its page scroll
        self.tabs.setMinimumHeight(80)
        self.t_info = _browser(self)
        self.t_versions = VersionList(self)
        self.t_versions.setHeaderLabels([_("Version"), _("Architecture"), _("Repository"), _("Status")])
        self.t_versions.setRootIsDecorated(False)
        self.t_versions.itemDoubleClicked.connect(self.install_version)
        self.t_versions.enter.connect(lambda it: self.install_version(it, 0))
        vers = QWidget(self)
        vl = QVBoxLayout(vers)
        vl.setContentsMargins(0, 0, 0, 0)
        vl.addWidget(self.t_versions)
        vl.addWidget(muted(_("Double-click a version, or press Enter on it, to prepare exactly that one in the bar (it "
                               "may be older).")))
        self.t_deps = _browser(self)
        self.t_files = QPlainTextEdit(self)
        self.t_files.setReadOnly(True)
        self.t_files.setFont(mono())
        self.t_changes = QPlainTextEdit(self)
        self.t_changes.setReadOnly(True)
        self.t_changes.setFont(mono())
        self.tabs.addTab(self.t_info, _("Information"))
        self.tabs.addTab(vers, _("Versions"))
        self.tabs.addTab(self.t_deps, _("Dependencies"))
        self.tabs.addTab(self.t_files, _("Files"))
        self.tabs.addTab(self.t_changes, _("Changes"))
        # a narrow card (940 px, a card made narrower): shorter names, then "More ▾", never arrows (R-25)
        self.fit_tabs = FitTabs(self.tabs)
        for page, name, short in ((self.t_info, _("Information"), pgettext("tab-short", "Info")),
                                  (vers, _("Versions"), pgettext("tab-short", "Versions")),
                                  (self.t_deps, _("Dependencies"), pgettext("tab-short", "Deps.")),
                                  (self.t_files, _("Files"), pgettext("tab-short", "Files")),
                                  (self.t_changes, _("Changes"), pgettext("tab-short", "Changes"))):
            self.fit_tabs.label(page, name, short)
            if page is not vers:  # (its list has its own columns)
                page.setAccessibleName(name)
        v.addWidget(self.tabs, 1)
        self.stack.addWidget(content)
        self.set_buttons(None)
        self.clear()

    # ------------------------------------------------------------ state
    def updatable(self, d):
        # Qt hands back a copy of the dict stored in an item, so this is computed, never stored.
        return bool(d and d["installed"] and d["name"] in self.host.updates)

    def status_text(self, d):
        q = self.ctx.queue.state_of(d["name"])
        if q == "install":
            return (_("Will be updated") if d["installed"] else _("Will be installed")), GREEN, "list-add"
        if q == "remove":
            return _("Will be removed"), RED, "list-remove"
        if d["name"] in self.host.locked_names:
            return _("Locked"), None, "object-locked"
        if self.updatable(d):
            return _("Update available"), BLUE, "update-low"
        if d["installed"]:
            return _("Installed"), None, "checkmark"
        return _("Not installed"), None, ""

    # ------------------------------------------------------------ the entries of "Download it…"
    # Asked of the menu each time, never kept: with PySide6 6.12, deleting a program's own buttons on another card
    # (a Flatpak app's "Install", once its change is prepared) left the kept Python object of this entry dead while
    # the entry itself was still there, and every later refresh of this card stopped half way.
    @property
    def a_dl_rpm(self):
        return self.b_download.menu().actions()[0]

    @property
    def a_dl_src(self):
        return self.b_download.menu().actions()[1]

    # ------------------------------------------------------------ the keyboard focus on the buttons
    def offered(self):
        """What a compact card offers, its "More ▾" included, for the menu of the right button."""
        return list(self._offered)

    def card_buttons(self):
        """The buttons of the card in the order they show (the host's own ones of ProgramCard included)."""
        out = []
        for i in range(self.btn_flow.count()):
            w = self.btn_flow.itemAt(i).widget()
            if w is None:
                continue
            out.extend([w] if isinstance(w, QAbstractButton) else w.findChildren(QAbstractButton))
        return out

    def menu_buttons(self):
        """The card's buttons for the menu of the right button (contextmenu.from_buttons, which leaves out the hidden
        and the green ones): the ones that prepare a change, then, apart, "Download it…"."""
        return [self.b_qcustom, self.b_install, self.b_update, self.b_remove, self.b_keep, self.b_lock, None,
                self.b_download]

    def _note_focus(self):
        """Before the buttons change: remember the one that has the keyboard focus. A button whose change gets
        prepared hides, and a program's own buttons are made again: _refocus puts the focus back on the card."""
        f = QApplication.focusWidget()
        if self._refocus_from is not None or f is None or not self.btn_box.isAncestorOf(f):
            return
        self._refocus_from = (f, f.objectName())
        # twice: the buttons a layout gets show a moment later (a queued call), and this must come after that
        QTimer.singleShot(0, lambda: QTimer.singleShot(0, self._refocus))

    def _refocus(self):
        import shiboken6
        was, name = self._refocus_from or (None, "")
        self._refocus_from = None
        if not shiboken6.isValid(self) or not self.isVisible():
            return
        alive = was is not None and shiboken6.isValid(was)
        f = QApplication.focusWidget()
        if alive and f is was and was.isVisible():
            return  # it is still there
        shown = [b for b in self.card_buttons() if b.isVisible() and b.isEnabled()]
        keep = [b for b in shown if b is self.b_keep or b.objectName() == "prog_keep"]
        same = [b for b in shown if name and b.objectName() == name]
        rows = getattr(self.host, "focus_rows", None)
        if shown and rows and not (same or keep or alive and was in shown):
            rows()  # what was pressed is done: the buttons left do something else ("Remove VLC…" after "Install VLC…")
            return
        pick = (same or keep or ([was] if alive and was in shown else []) or shown or [None])[0]
        if pick is not None:
            pick.setFocus(Qt.FocusReason.OtherFocusReason)
        elif f is not None and not f.isVisible():
            # nothing on the card to go to, and the focus is on a button that hid: the next one that shows (a
            # widget with a focus proxy hands it on by itself; never focusProxy() from Python: see ui.focus_chain)
            chain = focus_chain(f.window())
            i = chain.index(f) if f in chain else 0
            for x in chain[i + 1:] + chain[:i]:
                if x.isVisible() and x.isEnabled() and x.focusPolicy() & Qt.FocusPolicy.TabFocus:
                    x.setFocus(Qt.FocusReason.TabFocusReason)
                    break

    def set_custom(self, label=None, slot=None, tip=None, queue=False, asks=False, install=False):
        """A main button of the host page (for example 'Download the new version'); None hides it. queue=True: a
        button that only prepares a change (the firmware's 'Update'): it goes with the other buttons that prepare,
        over the grey line, and is never green. asks: it opens the window that says what will happen and asks. tip: its
        tooltip (what it does, on what, and the command)."""
        self._note_focus()
        self._custom_slot = slot
        self._custom_queue = bool(queue and label)
        self._custom_label = label or ""
        self._flash.stop()
        main, other = (self.b_qcustom, self.b_custom) if self._custom_queue else (self.b_custom, self.b_qcustom)
        main.setText(label or "")
        main.setToolTip(tip or "")
        main.setProperty("asks", bool(asks))
        if self._custom_queue:  # (installing a Flatpak app: green and with its +, as any other program)
            main.setIcon(icon("list-add" if install else "system-software-update"))
            main.setProperty("primary", bool(install))
            main.style().unpolish(main)
            main.style().polish(main)
        main.setVisible(bool(label))
        other.setText("")
        other.setToolTip("")
        other.hide()
        self.set_buttons(self.current)

    def _qcustom_clicked(self):
        if self._custom_slot:
            self._custom_slot()
            if not self.b_qcustom.property("asks"):
                # the card of a firmware shows no state: the button says it happened
                self.b_qcustom.setText(_("Prepared ✓"))
                self._flash.start()

    def _queue_commands(self, action):
        """The command the queue runs for this change alone (the queue's own code and the user's settings)."""
        try:
            q = TxQueue(getattr(self.ctx.queue, "settings", None) or {})
            q.add(action)
            return "\n".join(st.display() for st in q.steps())
        except Exception:  # only a tooltip
            return ""

    def _tips(self, d):
        """What each button does to this package, and the exact command it becomes once confirmed."""
        name = d["name"]
        target = name if d["kind"] == "package" else f"{d['kind']}:{name}"
        after = _("Nothing changes until you confirm it; then it runs:")

        def tip(text, action):
            cmd = self._queue_commands(action)
            return text + ("\n" + after + "\n" + cmd if cmd else "")

        self.b_install.setToolTip(tip(_("Prepares the installation of {name} in the bar at the bottom.").format(
            name=name), Action("install", target, package=name)))
        self.b_update.setToolTip(tip(_("Prepares the update of {name} in the bar at the bottom.").format(name=name),
                                     Action("install", target, package=name)))
        self.b_remove.setToolTip(_("Asks first whether what only {name} needed goes too, then prepares its removal in "
                                   "the bar at the bottom (zypper remove, with --clean-deps if you choose it).").format(
            name=name))
        self.b_keep.setToolTip(_("Takes the change of {name} out of the prepared changes: nothing will be done to "
                                 "it.").format(name=name))
        if name in self.host.locked_names:
            self.b_lock.setToolTip(tip(_("Prepares the unlocking of {name} in the bar at the bottom: zypper may then "
                                         "install, update or remove it again.").format(name=name),
                                       Action("unlock", name)))
        else:
            self.b_lock.setToolTip(tip(_("Prepares a lock on {name} in the bar at the bottom: zypper will then leave "
                                         "it as it is (no install, update or removal).").format(name=name),
                                       Action("lock", name)))
        if self.compact:  # these three open the window that says what will happen
            opens = _("Opens a window that says what will happen, step by step, and asks you. Nothing changes until you "
                      "say yes.")
            self.b_install.setToolTip(opens)
            self.b_update.setToolTip(opens)
            self.b_remove.setToolTip(_("Asks whether what only {name} needed goes too, then removes it.").format(
                name=name))

    def _action_texts(self, name):
        """The words of Install and Update. In a compact card they open the window that asks: "Install VLC…", green,
        as everything that changes the computer."""
        install = _("Install {name}").format(name=name) if name else _("Install it")
        update = _("Update {name}").format(name=name) if name else _("Update it")
        self.b_install.setText(dots(install) if self.compact else install)
        self.b_update.setText(dots(update) if self.compact else update)
        for b in (self.b_install, self.b_remove, self.b_update):
            b.setProperty("asks", bool(self.compact))
        if bool(self.b_install.property("primary")) != bool(self.compact):
            self.b_install.setProperty("primary", bool(self.compact))
            self.b_install.style().unpolish(self.b_install)
            self.b_install.style().polish(self.b_install)

    def set_buttons(self, d):
        self._note_focus()
        state = self.ctx.queue.state_of(d["name"]) if d else None
        installed = bool(d and d["installed"])
        is_pkg = bool(d and d["kind"] == "package")
        custom = (self.b_custom.isVisibleTo(self) or self.b_qcustom.isVisibleTo(self) or bool(self._custom_slot))
        self.b_install.setVisible(bool(d) and not installed and state is None and d["kind"] != "srcpackage")
        self.b_update.setVisible(bool(d) and self.updatable(d) and state is None and not custom)
        self.b_remove.setVisible(installed and state is None and is_pkg)
        self.b_keep.setVisible(state is not None)
        self.b_lock.setVisible(bool(d) and is_pkg)
        if d:
            # each button says what it acts on (the name is right above when it is too long for a button)
            locked = d["name"] in self.host.locked_names
            name = self._short()
            if name:
                self.b_lock.setText((_("Unlock {name}") if locked else _("Lock {name}")).format(name=name))
            else:
                self.b_lock.setText(_("Unlock") if locked else _("Lock"))
            self._action_texts(name)
            self.b_remove.setText(_("Remove {name}…").format(name=name) if name
                                  else pgettext("program", "Remove it…"))
            self._tips(d)
        self._prep_line()
        # Download: a package of the repositories (not a host's own item, like a program from the web)
        can_dl = bool(d) and d["kind"] in ("package", "srcpackage") and not custom
        self.dl_box.setVisible(can_dl)
        if can_dl:
            self._download_state(d)
        if not getattr(self, "_ready", False):  # (a program's card has more buttons: ProgramCard)
            self._compact()

    # "": every button shows (Packages). "main": the main one (Install… or Remove…) and "More ▾" with the rest
    # (Programs, the search). "more": only "More ▾" (Updates, where the ticks and the green button update).
    # In a compact card the main buttons do it now, after the window that says what will happen (pages/donow.py).
    compact = ""

    def _compact(self):
        """Every button but the main one goes into "More ▾" (the same words, icons and tooltips)."""
        if not self.compact:
            return
        d = self.current
        mine = list(getattr(self, "_mode_btns", []))
        shown = [b for b in (self.b_qcustom, self.b_install, self.b_remove, self.b_update, self.b_lock)
                 if not b.isHidden()]
        main = None
        if self.compact == "main":
            main = next((b for b in (self.b_keep, self.b_qcustom, self.b_install, self.b_remove) if not b.isHidden()),
                        None) or (mine[0] if mine else None)
        down = [self.b_download] if not self.dl_box.isHidden() else []
        opens = [b for b in mine if b.objectName() == "prog_open" and b is not main]
        extra = []
        if main is self.b_install:
            name = self._short() or d["name"]
            self.b_simulate.setText(_("Simulate the installation of {name}…").format(name=name))
            self.b_simulate.setToolTip(_("zypper works out exactly what installing it would do (with the administrator "
                                         "password), and a window shows it. Nothing changes."))
            self.b_tobar.setText(_("Prepare the installation in the bar"))
            extra = [self.b_simulate, self.b_tobar]
        elif main is self.b_remove:
            self.b_tobar.setText(_("Prepare the removal in the bar…"))
            extra = [self.b_tobar]
        if extra:
            self.b_tobar.setToolTip(_("It waits in the bar at the bottom, to be done together with other changes. Nothing "
                                      "changes until you press “Do it now…”."))
        groups = [opens, extra, [b for b in shown if b is not main],
                  [b for b in mine if b not in opens and b is not main], down]
        for b in shown + mine + [self.dl_box, self.b_simulate, self.b_tobar]:
            if b is not main:
                b.hide()
        rest = []
        for g in groups:
            if g:
                rest += ([None] if rest else []) + g
        self._offered = ([main, None] if main is not None else []) + rest
        menu = self.b_more.menu()
        menu.clear()
        contextmenu.fill(menu, rest, hidden=True)
        self.b_more.setVisible(bool(menu.actions()))
        asks = main is not None and bool(main.property("asks"))
        self.prep_line.setText(_("Before it changes anything, it tells you what will happen and asks you.") if asks
                               else PREPARES_TEXT())
        self.prep_line.setVisible(asks or main is self.b_qcustom)
        self.btn_flow.invalidate()

    def set_thinking(self, on, text=""):
        """The solver is being asked what an installation or an update does (a second or two): the button says so, or
        the grey line under it (text), when what was pressed is in "More"."""
        # (it is not disabled: the keyboard would jump to "More". Pressing it again does nothing: donow.install)
        if on and text:
            self.prep_line.setText(text)
            self.prep_line.show()
        elif on:
            self.b_install.setText(_("Looking at what it needs…"))
        elif self.current:
            self.set_buttons(self.current)

    def _short(self):
        """The name for a button ('Remove vlc…'), when it fits; else None ('Remove it…')."""
        name = (getattr(self, "overrides", None) or {}).get("title") or (self.current or {}).get("name") or ""
        return amp(name) if name and len(name) <= NAME_FITS else None

    def _prepares(self):
        """Whether a button that only prepares a change is there (a host may add its own: ProgramCard)."""
        return any(not b.isHidden() for b in self._queue_btns)

    def _prep_line(self):
        """The grey line under the buttons, only when one of them prepares a change."""
        line = getattr(self, "prep_line", None)
        if line is not None:
            line.setVisible(self._prepares())

    # ------------------------------------------------------------ download (nothing prepared, no password)
    def _download_state(self, d):
        """Download…: what it does, and whether it can (busy, another computer, nothing in a repository)."""
        name = d["name"]
        if system.is_remote():
            # zypper would download on the other computer: the file would not be here. Not offered there.
            self.b_download.setText(_("Download it…"))
            self.b_download.setEnabled(False)
            self.b_download.setToolTip(tip_text(_("Not in a window that looks after another computer: zypper would download "
                                         "the file there, not on this one. Open Zypp Desk on {name} to download it "
                                         "there.").format(name=system.name() or "")))
            return
        if self._dl_busy:
            self.b_download.setText(self._dl_busy)
            self.b_download.setEnabled(False)
            return
        self.b_download.setText(_("Download it…"))
        self.b_download.setEnabled(True)
        self.b_download.setToolTip(_("Downloads {name} or its source to a folder you choose, without installing "
                                     "anything and without a password (zypper download, as you). It is not a "
                                     "prepared change.").format(name=name))
        in_repo = bool(d.get("best")) or not d.get("versions")  # not known yet (Updates): zypper info will tell
        self.a_dl_rpm.setEnabled(d["kind"] == "package" and in_repo)
        self.a_dl_rpm.setToolTip(_("The .rpm file of {name}, the version shown in Information, from its repository, "
                                   "to a folder you choose. Nothing is installed.").format(name=name)
                                 if d["kind"] == "package" and in_repo else
                                 _("No enabled repository has {name}.").format(name=name))
        self.a_dl_src.setToolTip(_("The source package (.src.rpm) of {name}: the code and the recipe it was built "
                                   "from. It needs a repository with sources (for openSUSE, repo-source), "
                                   "enabled.").format(name=name))

    def _set_dl_busy(self, text):
        self._dl_busy = text
        if self.current and not self.dl_box.isHidden():
            self._download_state(self.current)

    def download_current(self, source):
        """Download the package (or its source) shown: find what to fetch, ask where, then 'zypper download' as
        the user and move the file there. Nothing is installed, nothing is prepared."""
        d = self.current
        if not d or self._dl_busy or system.is_remote():
            return
        name, kind = d["name"], d["kind"]
        info = self._info if isinstance(self._info, dict) else None
        best = (d.get("best") or {}).get("edition")
        self._set_dl_busy(_("Looking…"))
        run_async(plan_download, name, kind, source, info, best,
                  on_done=lambda res, err: self._download_planned(name, source, res, err))

    def _download_planned(self, name, source, plan, err):
        title = _("Download the source") if source else _("Download the package")
        if err or not plan:
            self._set_dl_busy("")
            self._tell("error", title, _("It could not be looked up: {error}").format(error=str(err)[:400]))
            return
        if plan.get("problem"):
            self._set_dl_busy("")
            self._tell("info", title, plan["problem"])
            return
        if plan.get("other") and not self._ask_other_source(name, plan):
            self._set_dl_busy("")
            return
        folder = self._ask_folder(plan["what"])
        if not folder:
            self._set_dl_busy("")
            return
        self._set_dl_busy(_("Downloading…"))
        run_async(backend.download, [plan["target"]], folder,
                  on_done=lambda res, err: self._downloaded(title, plan, folder, res, err))

    def _ask_other_source(self, name, plan):
        """Only another version of the source is in the repositories: download that one?"""
        return question.confirm(
            self, _("Download the source of another version?"), _("Download version {version}").format(
                version=plan["version"]),
            window_title=_("Download the source"), icon_name="text-x-script|download",
            lead=_("The source of the version shown ({wanted}) is not in your enabled repositories. {repo} has "
                   "version {version}.").format(wanted=plan["wanted"], repo=plan["repo"], version=plan["version"]),
            means=_("It may differ from the code of the {name} you see here.").format(name=name),
            commands_=[f"zypper download {plan['target']}"], password=False, width=560,
            buttons=[("no", _("Not yet"), False),
                     ("yes", _("Download version {version}").format(version=plan["version"]), False,
                      _("Downloads {what} to a folder you choose. Nothing is installed.").format(what=plan["what"]))])

    def _ask_folder(self, what):
        """Where to save it: the folder chosen last time, else the user's Downloads folder. "" when cancelled."""
        settings = getattr(self.ctx, "settings", None)
        start = (settings or {}).get("download_folder") or ""
        if not start or not os.path.isdir(start):
            start = (QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DownloadLocation)
                     or os.path.expanduser("~"))
        folder = QFileDialog.getExistingDirectory(self, _("Where to save {what}?").format(what=what), start)
        if folder and settings is not None:
            settings["download_folder"] = folder
            try:
                settings.save()
            except (OSError, AttributeError):
                pass
        return folder

    def _downloaded(self, title, plan, folder, paths, err):
        self._set_dl_busy("")
        if err or not paths:
            self._tell("error", title, _("{what} could not be downloaded: {error}").format(
                what=plan["what"], error=str(err or _("zypper gave no file."))[:600]))
            return
        names = "\n".join(os.path.basename(p) for p in paths)
        self._tell("ok", title, _("Downloaded to {folder}:\n{files}").format(folder=folder, files=names), folder)

    def _tell(self, kind, title, text, folder=None):
        """The end of a download in a message (plain text); with "Open the folder" when it worked."""
        if kind == "error":
            error_box(self, title, text)
            return
        if kind == "info" or not folder:
            info_box(self, title, text)
            return
        box = QMessageBox(QMessageBox.Icon.Information, title, text, QMessageBox.StandardButton.Ok, self)
        opener = box.addButton(_("Open the folder"), QMessageBox.ButtonRole.ActionRole)
        opener.setToolTip(_("Opens {folder} in the file manager.").format(folder=folder))
        plain(box).exec()
        if box.clickedButton() is opener:
            QDesktopServices.openUrl(QUrl.fromLocalFile(folder))
        box.deleteLater()

    def show_state(self, d):
        """One short word under the name (the versions and where they come from are in the table)."""
        text, color, _ic = self.status_text(d)
        self.d_state.setText(text)
        self.d_state.setStyleSheet(f"color: {color}; font-weight: 600;" if color else "")

    def refresh(self):
        """After the queue or the locks changed."""
        if self.current:
            self.set_buttons(self.current)
            self.show_state(self.current)
            self._render_info()

    def refresh_icon(self):
        if self.current:
            self.d_icon.setPixmap(self.host.pkg_icon(self.current).pixmap(56, 56))

    # ------------------------------------------------------------ the tabs
    def scrolls_in(self, scroll):
        """The card is inside this QScrollArea (Programs): its text and the card never scroll both."""
        self.tabs.room_in(scroll, self._height_but_tabs)
        self.tabs.parentWidget().installEventFilter(self)

    def eventFilter(self, obj, ev):
        if ev.type() == QEvent.Type.LayoutRequest and obj is self.tabs.parentWidget():
            self.tabs.look()
        return super().eventFilter(obj, ev)

    def _height_but_tabs(self, width):
        lay = self.tabs.parentWidget().layout()
        m = lay.contentsMargins()
        width -= m.left() + m.right()
        items = [lay.itemAt(i) for i in range(lay.count())]
        shown = [it for it in items if not it.isEmpty()]
        return m.top() + m.bottom() + lay.spacing() * (len(shown) - 1) + sum(
            it.heightForWidth(width) if it.hasHeightForWidth() else it.sizeHint().height()
            for it in shown if it.widget() is not self.tabs)

    def _set_tabs(self, rpm, extra=()):
        """The RPM tabs only for RPM packages; extra = [(label, html)] after Information."""
        self.tabs.setVisible(True)
        fit = self.fit_tabs
        for i in range(1, 1 + RPM_TABS):
            fit.want(self.tabs.widget(i), rpm)
        while len(self._extra) < len(extra):
            b = _browser(self)
            self._extra.append(b)
            self.tabs.addTab(b, "")
            self.tabs.watch(b)
        for i, b in enumerate(self._extra):
            if i < len(extra):
                label, body = extra[i]
                fit.labels[b] = (label, "")
                b.setHtml(body)
                b.setAccessibleName(label)
                fit.want(b, True)
            else:
                b.setHtml("")
                fit.want(b, False)
        # a single tab needs no tab bar
        bar = rpm or bool(extra)
        self.tabs.tabBar().setVisible(bar)
        fit.fit()  # (shows the tabs wanted, as many as fit)
        # the hidden bar would still be the tab widget's focus proxy: Tab would stop on it and go nowhere
        self.tabs.setFocusPolicy(Qt.FocusPolicy.TabFocus if bar else Qt.FocusPolicy.NoFocus)

    # ------------------------------------------------------------ showing a package
    def _reset(self):
        self.current = None
        self.overrides = {}
        self._info = None
        self._sig = None
        self.d_name.setText("")
        self.d_icon.clear()
        self.d_summary.setText("")
        self.d_state.setText("")
        self.d_state.setStyleSheet("")
        self.t_versions.clear()
        for w in (self.t_info, self.t_deps):
            w.setHtml("")
        for w in (self.t_files, self.t_changes):
            w.setPlainText("")
        self.set_buttons(None)

    def clear(self, hint=None):
        """Nothing to show: a hint in the middle of the card."""
        self._reset()
        self.hint.setText(hint or _("Choose a package in the list to see what it is, its versions and what it "
                                    "needs."))
        self.stack.setCurrentIndex(0)

    def show_simple(self, title, summary, qicon, info_html, tabs=(), about=None):
        """Something that is not an RPM package (a Flatpak app, a firmware, a site that did not answer):
        Information, plus the host's own tabs [(label, html)]."""
        self._reset()
        self.stack.setCurrentIndex(1)
        self.d_name.setText(title)
        self.d_summary.setText(summary)
        if qicon is not None:
            self.d_icon.setPixmap(qicon.pixmap(56, 56))
        self.t_info.setHtml(info_html)
        self._set_tabs(False, tabs)
        self._about_of = about
        if about:  # (kind, id) of a program of the catalogues: its full description goes where ABOUT is
            run_async(appinfo.about, *about, on_done=lambda r, _e, a=about: self._about_of == a and r and
                      self.t_info.setHtml(info_html.replace(ABOUT, appinfo.about_html(r))))
        self.tabs.setCurrentIndex(0)
        if not info_html and not tabs:
            self.tabs.hide()  # nothing to say ("Everything is up to date."): no empty box under the title

    def load(self, d, overrides=None):
        """Show a package (a dict as backend.search returns it). overrides: what the host knows better than
        zypper, shown in the table: {"new": new version, "from": where it comes from, "title": the program's name
        for the title and the buttons ("Kdenlive" for kdenlive)}. In the list of a repository: "here", the version it
        has; "alias", to install it from there; "reader", what reads its information instead of zypper."""
        self.stack.setCurrentIndex(1)
        self._set_tabs(True)
        self.current = d
        self.overrides = dict(overrides or {})
        self._info = None
        self._about, self._about_of = (), ("rpm", d["name"])
        if d["kind"] == "package":
            run_async(appinfo.about, "rpm", d["name"], on_done=lambda r, _e, n=d["name"]: self._about_loaded(n, r))
        self._sig = None
        self.d_name.setText(self.overrides.get("title") or d["name"])
        self.d_icon.setPixmap(self.host.pkg_icon(d).pixmap(56, 56))
        self.d_summary.setText(d["summary"])
        self.show_state(d)
        self.set_buttons(d)
        self._fill_versions(d)
        self._render_info()
        self.t_deps.setHtml("")
        self.t_files.setPlainText("")
        self.t_changes.setPlainText("")
        name, kind = d["name"], d["kind"]
        # "reader": a package of a disabled repository, which zypper does not know (repocontents reads it)
        reader = d.get("reader") or self.overrides.get("reader") or backend.info
        run_async(reader, name, kind, on_done=lambda r, e, n=name: self._info_loaded(n, r, e))
        if not d.get("reader"):
            run_async(backend.info_deps, name, kind, on_done=lambda r, e, n=name: self._deps_loaded(n, r, e))
        if d["installed"] and kind == "package":
            run_async(backend.files_of, name, on_done=lambda r, e, n=name: self._text_loaded(n, self.t_files, r))
            run_async(backend.changelog_of, name,
                      on_done=lambda r, e, n=name: self._text_loaded(n, self.t_changes, r))
            run_async(signature_state, name, on_done=lambda r, e, n=name: self._sig_loaded(n, r))
        else:
            self.t_files.setPlainText(_("The file list is shown for installed packages."))
            self.t_changes.setPlainText(_("The changelog is shown for installed packages."))

    def _fill_versions(self, d):
        self.t_versions.clear()
        for v in sorted(d["versions"], key=cmp_to_key(lambda a, b: backend.vercmp(a["edition"], b["edition"])),
                        reverse=True):
            st = {"installed": _("installed"), "not-installed": "", "other-version": ""}.get(v["status"], v["status"])
            vi = QTreeWidgetItem(self.t_versions, [v["edition"], v["arch"], repo_text(v["repo"]), st])
            vi.setData(0, Qt.ItemDataRole.UserRole, v)
        for c in range(4):
            self.t_versions.resizeColumnToContents(c)

    def refine(self, d):
        """The full search result of the package shown (versions, summary) arrives later: complete the card
        without asking zypper for the rest again."""
        if not self.current or self.current["name"] != d["name"]:
            return
        self.current = d
        if d.get("summary"):
            self.d_summary.setText(d["summary"])
        self._fill_versions(d)
        self.show_state(d)
        self.set_buttons(d)
        self._render_info()

    def _render_info(self):
        """The Information tab: a clean table, then the description."""
        d = self.current
        if not d:
            return
        info = self._info if isinstance(self._info, dict) else {}
        o = self.overrides
        e = html.escape
        inst = d.get("installed")
        up = self.host.updates.get(d["name"]) if self.updatable(d) else None
        best = d.get("best") or {}
        rows = []
        if o.get("here"):  # a package of a disabled repository: what is there, then what you have
            rows.append((_("Repository"), e(o.get("from", ""))))
            rows.append((_("Version"), e(o["here"])))
        if inst:
            rows.append((_("You have"), e(inst["edition"]) + (e(" · " + _("from elsewhere")) if inst.get("repo", "")
                                                              is None else "")))
        new = o.get("new") or (up["edition"] if up else "")
        if new:
            rows.append((_("New version"), f"<b>{e(new)}</b>"))
        elif not inst and not o.get("here"):
            rows.append((_("Version"), e(info.get("Version") or best.get("edition", ""))))
        if o.get("from"):
            src = o["from"]
        elif up:
            # by the name Sources gives the repository (Updates sets repo_title), not its alias
            src = repo_text(up.get("repo_title") or up.get("repo_name") or up["repo"])
        elif inst:
            where = inst.get("repo")
            if not where or (where in NO_REPO and info.get("Repository") not in (None, "", *NO_REPO)):
                where = info.get("Repository") or where  # zypper info says which repository has this version
            # not known yet while zypper info is read: nothing, rather than "not in any repository" for a moment
            src = repo_text(where) if where or self._info is not None else ""
        else:
            src = info.get("Repository") or best.get("repo", "")
        if not o.get("here"):
            rows.append((_("Comes from"), e(src)))
        rows.append((_("Vendor"), e(info.get("Vendor", ""))))
        if info.get("Installed Size"):
            rows.append((_("Size on disk"), e(size_text(info["Installed Size"]))))
        rows.append((_("License"), e(info.get("License", ""))))
        if self._sig and not o.get("here"):  # (the signature of the one you have)
            state, keyid = self._sig
            if state == "checked":
                sig = (f"<span style='color:{GREEN}'>●&nbsp;{e(_('checked'))}</span> "
                       f"<span style='color:{GREY}'>· {e(_('key ID {id}').format(id=keyid[-8:]))}</span>")
            elif state == "unsigned":
                sig = f"<span style='color:{ORANGE}'>●&nbsp;{e(_('not signed'))}</span>"
            else:
                sig = (f"<span style='color:{ORANGE}'>●&nbsp;"
                       f"{e(_('signed with a key rpm does not know ({key})').format(key=keyid[-8:]))}</span>")
            rows.append((_("Signature"), sig))
        if info.get("Upstream URL"):
            rows.append((_("Web site"), link_or_text(info["Upstream URL"])))
        body = table(rows)
        if self._info is None:
            body += f"<p><i>{e(_('Loading…'))}</i></p>"
        elif isinstance(self._info, str):  # the error zypper gave
            body += f"<p>{e(self._info)}</p>"
        else:
            # the catalogue of programs usually tells much more than the package; the longer one
            said = paragraphs(info.get("Description", ""))
            if sum(len(t) for _k, t in self._about) > sum(map(len, said)):
                body += appinfo.about_html(self._about)
            else:
                body += "".join(f"<p>{e(p)}</p>" for p in said)
        bar = self.t_info.verticalScrollBar().value()
        self.t_info.setHtml(body)
        self.t_info.verticalScrollBar().setValue(bar)  # a late answer must not jump to the top

    def _about_loaded(self, name, parts):
        if parts and self.current and self.current["name"] == name:
            self._about = parts
            self._render_info()

    def _info_loaded(self, name, info, err):
        if not self.current or self.current["name"] != name:
            return
        self._info = info if (info and not err) else str(err or _("No information."))
        self._render_info()

    def _deps_loaded(self, name, info, err):
        if not self.current or self.current["name"] != name or err or not info:
            return
        out = []
        for key, items in info.get("deps", {}).items():
            if not items:
                continue
            out.append(f"<h4>{html.escape(DEP_LABELS.get(key, key))} ({len(items)})</h4><ul>"
                       + "".join(f"<li><code>{html.escape(x)}</code></li>" for x in items[:400]) + "</ul>")
        self.t_deps.setHtml("".join(out) or html.escape(_("No dependencies listed.")))

    def _text_loaded(self, name, widget, text):
        if self.current and self.current["name"] == name:
            widget.setPlainText(text or "")

    def _sig_loaded(self, name, sig):
        if self.current and self.current["name"] == name and sig and sig[0]:
            self._sig = sig
            self._render_info()

    # ------------------------------------------------------------ queue
    def queue_current(self, kind):
        d = self.current
        if not d:
            return
        # patterns, patches and products are installed as "pattern:name"
        target = d["name"] if d["kind"] == "package" else f"{d['kind']}:{d['name']}"
        self.ctx.queue.add(self._install() if kind == "install" else Action(kind, target, package=d["name"]))

    def _install(self):
        """Its installation: what zypper chooses, or the one of the repository whose list it is in."""
        d, alias = self.current, self.overrides.get("alias")
        if alias:
            return Action("install", f"{alias}:{d['name']}", package=d["name"], edition=self.overrides["here"])
        return Action("install", d["name"] if d["kind"] == "package" else f"{d['kind']}:{d['name']}", package=d["name"])

    def _title(self):
        """The name for people: the program's (with the package's when it is another word), else the package's."""
        from .donow import full_name
        name = (getattr(self, "entry", None) or {}).get("name") or self.overrides.get("title") or self.current["name"]
        return full_name(name, self.current["name"])

    def _source(self):
        """Where it would be installed from, in words, or ""."""
        if self.overrides.get("alias"):
            return self.overrides["from"]
        d, taken = self.current or {}, getattr(self.host, "_taken", None)  # the one zypper takes (Programs)
        repo = ((taken(d) if taken else d.get("best")) or {}).get("repo")
        pill = getattr(self.host, "repo_pill", None)  # "openSUSE" for its repositories, as the list says
        if repo:
            return pill(repo)[0] if pill else repo_text(repo)
        return (getattr(self, "entry", None) or {}).get("origin_name") or ""

    def install_current(self, simulated=False):
        """Install: at once after the window that says what will happen (a compact card), or prepared in the bar."""
        if not self.current:
            return
        if not self.compact:
            self.queue_current("install")
            return
        from . import donow
        donow.install(self.ctx, self, [self._install()], self._title(), self._source(), simulated=simulated,
                      app=bool(getattr(self, "entry", None)))

    def update_current(self):
        """Update: the window of Updates for this package alone (a compact card), or prepared in the bar."""
        page = self.ctx.pages.get("updates")
        if not self.current:
            return
        if self.compact and page is not None and hasattr(page, "update_only"):
            page.update_only([self.current["name"]], parent=self)
        else:
            self.queue_current("install")

    def to_bar(self):
        """"Prepare the installation (or the removal) in the bar": the main button's change, with the others."""
        if self.current and self.current["installed"]:
            self.remove_current(now=False)
        else:
            self.queue_current("install")

    def remove_current(self, now=None):
        """Remove asks first whether what only this package needed goes too (zypper remove --clean-deps). now: it is
        done at once (a compact card), not prepared."""
        d = self.current
        if not d:
            return
        if d["kind"] != "package":
            self.queue_current("remove")
            return
        from .removedlg import RemoveDialog
        dlg = RemoveDialog(self.ctx, d, self.host.pkg_icon(d), d["name"], self, title=self._title(),
                           now=bool(self.compact) if now is None else now)
        dlg.exec()
        dlg.deleteLater()

    def unqueue_current(self):
        if self.current:
            with self.ctx.queue.batch():
                for kind in ("install", "remove"):
                    for a in list(self.ctx.queue.of(kind)):
                        if (a.opts.get("package") or a.target.split("=")[0]) == self.current["name"]:
                            self.ctx.queue.discard_action(a)

    def lock_current(self):
        if not self.current:
            return
        name = self.current["name"]
        if name in self.host.locked_names:
            self.ctx.queue.add(Action("unlock", name))
        else:
            self.ctx.queue.add(Action("lock", name))

    def _alias_of(self, repo):
        """The alias of a repository as the list of versions names it, from the repositories Programs has read; ''
        when it is not known (then zypper chooses among the repositories that have that version)."""
        known = getattr(getattr(self.ctx, "pages", {}).get("programs"), "repos", None)
        if not isinstance(known, dict) or not repo:
            return ""
        r = known.get(repo) or next((x for x in known.values() if x.get("alias") == repo), None)
        alias = (r or {}).get("alias") or ""
        return alias if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._+@-]*", alias) else ""

    def install_version(self, item, _col):
        if not self.current:
            return
        v = item.data(0, Qt.ItemDataRole.UserRole)
        if v["status"] == "installed":
            return
        target = f"{self.current['name']}={v['edition']}"
        alias = self._alias_of(v["repo"])
        if alias:  # the version of the row chosen: two repositories may have the same one
            target = f"{alias}:{target}"
        old = bool(self.current["installed"] and backend.vercmp(v["edition"], self.current["installed"]["edition"]) < 0)
        self.ctx.queue.add(Action("install", target, oldpackage=old, repo=v["repo"], package=self.current["name"]))
