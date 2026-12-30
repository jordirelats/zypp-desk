# SPDX-License-Identifier: GPL-3.0-or-later
"""Programs (the redesign of 2.0): one list of what you have or look for, and the card of what is chosen.

Without a search, the list is what you have, in groups: the programs of your repositories (with their icons), the
Flatpak apps, the programs from the web, the web apps of your browsers and the AppImages. With a search, two groups:
PROGRAMS (the applications that match, installed or not, from the repositories and from Flatpak) and PACKAGES
(zypper search, with the options of "Search in ▾"), and at the end "Also online", which opens Find software on line.
The filters are pills in the header (All, Applications, Packages, Flatpak, From the web, AppImage) with "More lists
▾": the orphaned, unneeded, recommended, suggested and retracted packages, and the programs with an update.

The card on the right (programlist.ProgramCard) is the package card of Packages for a package or a program that is
one; a Flatpak app shows its details and its permissions; an AppImage or a web app, what the Applications page says
of it, with its buttons. Every button that changes the system prepares the change in the bar at the bottom (the
prepared changes); nothing changes until it is confirmed there.

The pages this one takes the place of (Applications, Packages, Flatpak, Own installers) stay in the window: what is
not here (the themes of Discover, Flatpak runtimes and remotes, installers of their own) opens them, from the
header's "More ▾". Everything is read in threads when the page opens (reload); a zypper search waits for the typing
to pause, and only one runs at a time; the card asks zypper only once the selection stops moving."""

import html
import time

from PySide6.QtCore import QDateTime, QEvent, QLocale, QPoint, QProcess, Qt, QTimer
from PySide6.QtGui import QActionGroup
from PySide6.QtWidgets import (QApplication, QButtonGroup, QFrame, QHBoxLayout, QLineEdit, QListWidget, QListWidgetItem,
                               QMenu, QPushButton, QScrollArea, QToolButton, QVBoxLayout)

from .. import (apps, appicons, backend, contextmenu, finder, finished, flatpak, flatpakperms, host, protect, repocontents, webapps,
               websources)
from ..i18n import _, dots, ngettext
from ..runner import Step
from ..style import BLUE, GREEN, GREY, ORANGE
from ..tasks import run_async
from ..txqueue import Action, flatpak_installation, installation_label
from ..ui import Card, Chip, ElidedLabel, PAGE_MARGINS, Page, RoomSplitter, announce, button, icon, rich_tip, see_through
from .apps import matches
from . import donow
from .flatpak import INFO_ROWS, nice_size
from .markbar import amp
from .packages import KIND_LABELS, STATUS_LABELS, OptionsButton, PackagesPage
from .pkgdetails import ABOUT, NO_REPO, table
from .sources_data import origin_color, origin_kind
from .tickedline import TickedLine
from .updates import names_text
from .onlinepill import OnlinePill
from .programlist import (APP, HEAD, HINT, LINK, NAME_FITS, ONLINE, PKG, ROW_ROLE, CardAdapter, ProgramCard,
                          ProgramDelegate, ProgramList, speak)

MAX_REPO = 500  # packages of a repository shown at once (openSUSE has more than 50,000)
MAX_PROGRAMS = 40  # programs shown for a search; "write more of the name" for the rest
MAX_CLOSE = 8  # programs that are only nearly what was searched for
ICONS_AT_ONCE = 400  # the icons of so many installed packages are looked for after a search (one rpm call)

FILTERS = (("all", _("All")), ("apps", _("Applications")), ("packages", _("Packages")), ("flatpak", "Flatpak"),
           ("web", _("From the web")), ("appimage", "AppImage"))
FILTER_TIPS = {
    "all": _("Show the programs and the packages"),
    "apps": _("Show only the programs: from the repositories, Flatpak, the web, web apps and AppImages"),
    "packages": _("Show only the packages of the search"),
    "flatpak": _("Show only the Flatpak apps"),
    "web": _("Show only the programs that come from no repository you have now: files downloaded from the web, a "
             "local folder, or a repository that is gone; and the web apps of your browsers"),
    "appimage": _("Show only the AppImages"),
}
# "More lists ▾": the lists of zypper (as the tabs of Packages had them), and the programs with an update
LISTS = (("orphaned", _("Orphaned")), ("unneeded", _("Unneeded")), ("recommended", _("Recommended")),
         ("suggested", _("Suggested")), ("retracted", _("Retracted")), ("updates", _("With updates")))
LIST_TIPS = {
    "orphaned": _("Show the orphaned packages: installed, but in no repository (zypper packages --orphaned). It only "
                  "shows them."),
    "unneeded": _("Show the unneeded packages: nothing requires them any more (zypper packages --unneeded). It only "
                  "shows them."),
    "recommended": _("Show the recommended packages that are not installed (zypper packages --recommended). It only "
                     "shows them."),
    "suggested": _("Show the suggested packages that are not installed (zypper packages --suggested). It only shows "
                   "them."),
    "retracted": _("Show the installed packages that their vendor retracted: an update that turned out to be bad "
                   "(zypper search marks them with an R). It only shows them."),
    "updates": _("Show only the programs with a new version waiting"),
}
LIST_WHAT = {
    "orphaned": _("Orphaned packages (installed, but in no repository)"),
    "unneeded": _("Unneeded packages (nothing requires them any more)"),
    "recommended": _("Recommended packages that are not installed"),
    "suggested": _("Suggested packages that are not installed"),
    "retracted": _("Retracted packages (their vendor withdrew the version you have)"),
    "updates": _("Programs with updates"),
}
SEARCH_OPTIONS = (
    ("descriptions", _("Summary and description"), _("Also look in the summary and the description, not only the name")),
    ("provides", _("Provides"), _("Packages that provide this name (a library, a command, a capability)")),
    ("requires", _("Requires"), _("Packages that need this name")),
    ("recommends", _("Recommends"), _("Packages that recommend this name")),
    ("files", _("Files"), _("Packages that contain a file with this name or path")),
    ("exact", _("Exact match"), _("Only the exact name, not names that contain it")),
    ("case", _("Case-sensitive"), _("Tell capitals and small letters apart")),
)


def _read_updates():
    """The updates waiting: (zypper list-updates, flatpak's). Runs zypper and flatpak: call it in a thread."""
    try:
        rpm = backend.list_updates()
    except Exception:  # noqa: BLE001 (no repository is on, or zypper did not answer: Flatpak still counts)
        rpm = []
    try:
        fp = flatpak.updates() if flatpak.available() else []
    except Exception:  # noqa: BLE001 (flatpak that does not answer: no Flatpak updates shown)
        fp = []
    return rpm, fp


class ProgramsPage(Page):
    key = "programs"
    title = _("Programs")
    icon_name = "system-software-install"

    def __init__(self, ctx, parent=None):
        super().__init__(ctx, parent)
        # False in a window that looks after another computer (host.py): the web apps of the browsers and the
        # AppImages are this user's files on this computer (as on the Applications page)
        self.local = not host.is_remote()
        self.installed = None  # apps.installed(): None until it is read
        self.load_error = ""
        self.repos = {}  # repository name → its dict (backend.repos)
        self.updates_known = False  # that list has been read: what is not in it is not updated
        self.updates = {}  # package → its update (zypper list-updates): the package card reads it as its host's
        self.fp_updates = set()  # (installation, app ID) with an update waiting
        self.web_new = {}  # program from the web → its new version (where Web sources looks)
        self.locked_names = set()
        self.catalogue = None  # the programs of the catalogues (apps.catalogue), read at the first search
        self.catalogue_loading = False
        self.catalogue_raw = None
        self._by_appstream = {}  # AppStream id → its entries in the catalogues ("also on Flathub")
        self._appstream_of = {}  # (kind, package) → its AppStream id
        self.rpm_names, self.flatpak_ids = set(), set()
        self._names_dict = (None, {})
        self._twins = {}  # (kind, package) of a row of the search → the same program, which you have (finder.twin_of)
        self.results, self.results_key, self.search_error = [], None, ""
        self._by_name = {}  # the packages of the search, by name
        self._searching = None  # the key of the search running now
        self._search_again = False
        self.search_id = 0
        self.filter = "all"
        self.list_key = None  # a list of "More lists ▾" shown instead of the search
        self.list_results, self.list_error, self.list_needed = None, "", {}
        self.list_id = 0
        self.rows = []
        self.marking = True  # the rows have a box (not in the lists that only show)
        self.marks = {}  # key (_mark_key) → what is ticked (_mark_info); a package's key is its name
        self._mark_from = None  # the row ticked or unticked last: Shift+click goes from it (toggle_mark)
        self._marks_of = None  # the place they belong to (_place)
        self._put_by = {}  # place → its ticks while another one shows: they come back with it
        self._main = None  # what the main button of the ticked ones does ("install", "remove"), as you ticked them
        self._text_before = ""  # the search, while a list shows
        self._view = None  # what the list was last filled with (_view_key)
        self._hold = None  # the row that stays chosen while the list is filled again (_key); None: the first one
        self._thinking = False  # the solver is working out what the ticked ones do
        self.desktop = {}  # installed package → its icon (appicons.desktop_icons)
        self._icons_asked = set()  # (asked once: a package without a .desktop file has none the next time either)
        self._icons = {}  # (PackagesPage.pkg_icon's cache)
        self._open_words = {}  # package or app ID → the command that opens it ([] when nothing does)
        self._shown_key, self._shown_obj, self._card_sig = None, None, None
        self._seen_lists = None
        self._stale_states = False

        # ------------------------------------------------ the left: the search, the list
        self.term = QLineEdit(self)
        self.term.setPlaceholderText(_("Search programs and packages"))
        self.term.setAccessibleName(_("Search programs and packages"))
        self.term.setClearButtonEnabled(True)
        self.term.addAction(icon("edit-find"), QLineEdit.ActionPosition.LeadingPosition)
        self.term.setMinimumWidth(120)
        self.term.setToolTip(_("Programs show as you type; the packages of your repositories when you stop typing "
                               "or press Enter (zypper search). It only shows: nothing is installed or removed."))
        self.term.textChanged.connect(self._text_changed)
        self.term.returnPressed.connect(lambda: self._start_search(now=True))
        self.opts_btn = OptionsButton(self)
        self.opts_btn.setIcon(icon("view-filter", "edit-find"))
        self._build_options()

        self.info = ElidedLabel("", self)
        self.info.setStyleSheet("color: palette(placeholder-text);")
        self.ticked_line = TickedLine(self.mark_action, self)  # what the boxes are for; then what to do with the ticked

        self.list = ProgramList(self, self)
        self.list.setAccessibleName(_("Programs"))
        self.list.setItemDelegate(ProgramDelegate(self))
        self.list.setMouseTracking(True)
        self.list.setFrameShape(QFrame.Shape.NoFrame)
        self.list.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        self.list.setStyleSheet("QListWidget { background: palette(base); } QListWidget::item { border: none; }")
        self.list.currentItemChanged.connect(lambda _c, _p: self._row_chosen())
        self.list.itemClicked.connect(self._clicked)
        self.list.itemActivated.connect(self._activated)
        self.list.installEventFilter(self)  # (the keyboard leaves it: _hurry_card)
        self._last_click = (None, 0.0)

        left = Card(None, self)
        left.lay.setContentsMargins(10, 10, 10, 10)
        left.lay.setSpacing(6)
        top = QHBoxLayout()
        top.setSpacing(6)
        top.addWidget(self.term, 1)
        top.addWidget(self.opts_btn)
        self.opts_btn.keep_room_for(self.term)
        left.lay.addLayout(top)
        left.lay.addWidget(self.ticked_line)
        left.lay.addWidget(self.info)
        left.lay.addWidget(self.list, 1)
        left.setMinimumWidth(280)

        # ------------------------------------------------ the right: the card
        self.card = ProgramCard(self, ctx, self)
        right = Card(None, self)
        right.lay.setContentsMargins(12, 12, 12, 10)
        # the card scrolls inside its own frame, as the list does, when it does not fit (the terminal open, the
        # screenshots of a program): never the whole page, whose search field and filters would go out of sight
        # (the review of 2.0, R-24: two scroll bars, and the wheel on the card moved the page)
        self.card_scroll = QScrollArea(right)
        self.card_scroll.setObjectName("card_scroll")
        self.card_scroll.setWidgetResizable(True)
        self.card_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.card_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.card_scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)  # not a stop of Tab: the card's buttons are
        self.card_scroll.setWidget(self.card)
        see_through(self.card_scroll)
        self.card.scrolls_in(self.card_scroll)
        right.lay.addWidget(self.card_scroll, 1)
        right.setMinimumWidth(340)

        split = RoomSplitter(Qt.Orientation.Horizontal, self)
        split.addWidget(left)
        split.addWidget(right)
        split.setStretchFactor(0, 2)
        split.setStretchFactor(1, 3)
        split.setSizes([440, 820])
        split.setChildrenCollapsible(False)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(*PAGE_MARGINS)
        self.online = OnlinePill(self, split, self._online_left)
        lay.addWidget(self.online.stack, 1)

        # ------------------------------------------------ the header: the filters and "More ▾"
        self._build_filters()
        self._build_more()

        # ------------------------------------------------ timers
        self._fill_timer = QTimer(self)  # programs as you type
        self._fill_timer.setSingleShot(True)
        self._fill_timer.setInterval(150)
        self._fill_timer.timeout.connect(self._fill)
        self._search_timer = QTimer(self)  # zypper only when the typing pauses
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(700)
        self._search_timer.timeout.connect(self._start_search)
        self._card_timer = QTimer(self)  # the card asks zypper only when the selection stops moving
        self._card_timer.setSingleShot(True)
        self._card_timer.setInterval(250)
        self._card_timer.timeout.connect(self._show_current)
        self._queue_timer = QTimer(self)
        self._queue_timer.setSingleShot(True)
        self._queue_timer.timeout.connect(self._queue_redraw)
        # what the Applications page does to AppImages and web apps (look for a new version, put in the menu…)
        # happens there, in threads: while this page is in front, it looks every moment whether its lists or the
        # AppImage on the card changed (a few comparisons, nothing is read)
        self._watch_timer = QTimer(self)
        self._watch_timer.setInterval(700)
        self._watch_timer.timeout.connect(self._watch)
        ctx.queue.changed.connect(self._queue_changed)
        self._fill()

    # ------------------------------------------------------------ the header
    def _build_filters(self):
        """The pills of the list, made once without a parent: the window takes them away and puts them back with
        the page (never show() or hide() them while they have no parent)."""
        from .frame import SECTION_STYLE
        self.filter_group = QButtonGroup(self)
        self.filter_group.setExclusive(True)
        self.chips = {}

        def pill(c):
            # the look of the pills of Sources and History: they change under the mouse and show the hand
            c.setProperty("chip", False)
            c.setStyleSheet(SECTION_STYLE)
            c.setCursor(Qt.CursorShape.PointingHandCursor)
            return c

        for key, label in FILTERS:
            if key == "appimage" and not self.local:
                continue  # the AppImages are this computer's (see __init__)
            c = pill(Chip(label, key == "all"))
            c.setObjectName(f"filter_{key}")
            c.setToolTip(FILTER_TIPS[key])
            self.filter_group.addButton(c)
            c.toggled.connect(lambda on, k=key: on and self._filter_chosen(k))
            self.chips[key] = c
        self.lists_btn = pill(Chip(_("More lists") + " ▾"))
        self.lists_btn.setAccessibleName(_("More lists"))  # (without the ▾)
        self.lists_btn.setObjectName("filter_lists")
        self.lists_btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.lists_btn.setStyleSheet(SECTION_STYLE + "QToolButton::menu-indicator { image: none; width: 0px; }")
        self.lists_btn.setToolTip(_("Other lists of packages: orphaned, unneeded, recommended, suggested and "
                                    "retracted; and the programs with an update. They only show."))
        self.filter_group.addButton(self.lists_btn)
        menu = QMenu(self.lists_btn)
        menu.setToolTipsVisible(True)
        self.list_actions = {}
        for key, label in LISTS:
            if key == "updates":
                menu.addSeparator()
            a = menu.addAction(label, lambda k=key: self.open_list(k))
            a.setToolTip(LIST_TIPS[key])
            self.list_actions[key] = a
        self.lists_btn.setMenu(menu)
        menu.aboutToHide.connect(lambda: QTimer.singleShot(0, self, self._mark_filter))
        self.repo_btn = pill(Chip(_("By repository") + " ▾"))
        self.repo_btn.setAccessibleName(_("By repository"))
        self.repo_btn.setObjectName("filter_repo")
        self.repo_btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.repo_btn.setStyleSheet(SECTION_STYLE + "QToolButton::menu-indicator { image: none; width: 0px; }")
        self.repo_btn.setToolTip(_("Everything a repository has, also the disabled ones. It only shows: nothing is "
                                   "enabled or installed."))
        self.filter_group.addButton(self.repo_btn)
        self.repo_btn.setMenu(QMenu(self.repo_btn))
        self.repo_btn.menu().aboutToHide.connect(lambda: QTimer.singleShot(0, self, self._mark_filter))
        self.filter_group.addButton(self.online.button)

    def _mark_filter(self):
        """The pill of what the list shows is the marked one: a menu that closes without choosing left its own marked.
        What each menu button shows is in its name, for a screen reader."""
        now = (self.online.button if self.online.on else self.repo_btn if self.list_key == "repo" else self.lists_btn if self.list_key else
               self.chips.get(self.filter))
        if now is not None and not now.isChecked():
            now.blockSignals(True)  # (nothing was chosen: the list stays as it is)
            now.setChecked(True)
            now.blockSignals(False)
        for b, name in ((self.lists_btn, _("More lists")), (self.repo_btn, _("By repository"))):
            b.setAccessibleName(f"{name}: {b.text().removesuffix(' ▾')}" if b is now else name)

    def header_filters(self):
        return list(self.chips.values()) + [self.lists_btn, self.repo_btn, self.online.button]

    def _fill_repo_btn(self, repos):
        menu = self.repo_btn.menu()
        menu.clear()
        by_name = sorted(repos, key=lambda r: r["name"].lower())
        off = [r for r in by_name if not r["enabled"]]
        if off:  # first: a long menu would leave them out of sight
            sub = menu.addMenu(_("Disabled ({n})").format(n=len(off)))
            menu.addSeparator()
        for r in by_name:
            (menu if r["enabled"] else sub).addAction(
                icon("folder" if r["url"].startswith(("dir:", "file:", "/")) else "repository"), r["name"],
                lambda r=r: self.open_repo(r))

    def open_repo(self, r, name=""):
        """Every package of a repository in the list, enabled or not; the field above looks in it (for name)."""
        self.list_repo = r
        self._put_text(name)
        self.open_list("repo")

    def _put_text(self, text):
        """The field for a list that opens: the search you had written comes back when you leave the list."""
        if self.list_key is None:
            self._text_before = self.term.text()
        self._search_timer.stop()
        self.term.blockSignals(True)
        self.term.setText(text)
        self.term.blockSignals(False)

    def _build_more(self):
        """"More ▾": what the pages of before did that has no place on this one (Discover by theme, Flatpak runtimes
        and remotes, installers of their own…). Made once, without a parent (as the filters)."""
        more = QToolButton()
        more.setText(_("More"))
        more.setIcon(icon("application-menu", "overflow-menu", "open-menu-symbolic"))
        more.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        more.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        more.setObjectName("programs_more")
        more.setToolTip(_("Less common things to do with programs and packages"))
        m = QMenu(more)
        m.setToolTipsVisible(True)
        self.more_actions = {}

        def add(key, text, icon_name, slot, tip):
            a = m.addAction(icon(icon_name), text, slot)
            a.setToolTip(tip)
            self.more_actions[key] = a
            return a

        add("discover", _("Discover by theme"), "applications-all", self.discover,
            _("Programs to install, by theme, from the openSUSE repositories and your Flatpak remotes"))
        if self.local:
            m.addSeparator()
            add("appimage", _("Add an AppImage…"), "list-add", self.add_appimage,
                _("Choose an AppImage file: Zypp Desk asks, then puts it in your AppImage folder and in the menu at "
                  "once. AppImages are your own files: this is not a prepared change."))
            add("scripts", _("Own installers"), "application-x-shellscript", lambda: self.ctx.go("scripts"),
                _("Programs that are not RPM packages or Flatpaks: they install with their own installer. Opens their "
                  "page: where they are, how much room they take, and removing them."))
            add("run_installer", _("Run an installer…"), "system-run", self.run_installer,
                _("Opens the page of own installers and chooses the installer of a program you downloaded; Zypp "
                  "Desk asks first, then runs it at once, as you, in a terminal window."))
        m.addSeparator()
        if flatpak.available():
            add("flatpak", _("Flatpak runtimes and remotes…"), "flatpak-discover", lambda: self.ctx.go("flatpak"),
                _("Opens the Flatpak page: the apps with their runtimes, the search of flatpak and the remotes."))
            add("unused", _("Remove unused runtimes…"), "edit-clear",
                lambda: self.ctx.pages["flatpak"].remove_unused(),
                _("Asks first, then uninstalls at once the runtimes and extensions no app uses any more (flatpak "
                  "uninstall --unused). It is not a prepared change."))
            add("fp_catalogue", _("Refresh the Flatpak catalogue"), "view-refresh", self.refresh_flatpak_catalogue,
                _("Downloads again the list of apps of every remote now (flatpak update --appstream). Nothing is "
                  "installed or updated."))
            add("fp_updates", _("Prepare every Flatpak update"), "system-software-update",
                lambda: self.ctx.queue.add(Action("flatpak-update", "*")),
                _("Prepares “flatpak update” in the bar at the bottom: every app and runtime with an update waiting. "
                  "Nothing changes until you confirm it."))
        else:
            add("fp_install", _("Prepare the installation of Flatpak"), "list-add",
                lambda: self.ctx.queue.add(Action("install", "flatpak")),
                _("Prepares the installation of the flatpak package in the bar at the bottom (zypper install "
                  "flatpak). Flatpak apps run isolated from the system and come from their own repositories, such "
                  "as Flathub."))
        m.addSeparator()
        add("devel", _("Prepare the -devel packages of what you have…"), "applications-development",
            lambda: self.ctx.pages["packages"].queue_extras("devel"),
            _("Looks in your repositories for the -devel package of every package you have (for example glibc-devel "
              "for glibc): the files to build programs that use it. A question says how many first."))
        add("debuginfo", _("Prepare the -debuginfo packages of what you have…"), "tools-report-bug",
            lambda: self.ctx.pages["packages"].queue_extras("debuginfo"),
            _("Looks in your repositories for the -debuginfo package of the same version of every package you have: "
              "what a debugger (gdb) or a crash report needs. A question says how many first."))
        more.setMenu(m)
        self.b_more = more

    def header_actions(self):
        return [self.b_more]

    # ------------------------------------------------------------ the options of the search ("Search in ▾")
    def _build_options(self):
        menu = QMenu(self.opts_btn)
        menu.setToolTipsVisible(True)
        always = menu.addAction(_("Name (always)"))
        always.setCheckable(True)
        always.setChecked(True)
        always.setEnabled(False)
        self.opts = {}
        for key, label, tip in SEARCH_OPTIONS:
            if key == "exact":
                menu.addSeparator()
            a = menu.addAction(label)
            a.setCheckable(True)
            a.setToolTip(tip)
            a.toggled.connect(self._options_changed)
            self.opts[key] = a
        menu.addSeparator()

        def radio(title, items, default):
            sub = menu.addMenu(title)
            group = QActionGroup(sub)
            group.setExclusive(True)
            for value, label in items:
                a = sub.addAction(label)
                a.setCheckable(True)
                a.setData(value)
                a.setChecked(value == default)
                group.addAction(a)
            group.triggered.connect(self._options_changed)
            return sub, group

        self.kind_menu, self.kind_group = radio(_("Kind"), KIND_LABELS, "package")
        self.status_menu, self.status_group = radio(_("Status"), STATUS_LABELS, "all")
        self.opts_btn.setMenu(menu)
        self._show_options()

    @staticmethod
    def _chosen(group, default):
        a = group.checkedAction()
        return a.data() if a is not None and a.data() is not None else default

    def _kind(self):
        return self._chosen(self.kind_group, "package")

    def _status(self):
        return self._chosen(self.status_group, "all")

    def _show_options(self):
        """The button says where it looks; its tooltip, everything chosen (as on the Packages page)."""
        on = [k for k, a in self.opts.items() if a.isChecked()]
        extra = [g.checkedAction().text() for g, default in ((self.kind_group, "package"), (self.status_group, "all"))
                 if g.checkedAction() is not None and g.checkedAction().data() != default]
        n = len(on) + len(extra)
        if not n:
            text = _("Search in: name")
        elif on == ["descriptions"] and not extra:
            text = _("Search in: name and description")
        else:
            text = _("Search in: name + {n}").format(n=n)
        self.opts_btn.setText(text)
        chosen = [_("Name (always)")] + [self.opts[k].text() for k in on] + extra
        self.opts_btn.setAccessibleDescription(", ".join(chosen) + ".")  # (it would read the HTML of the tooltip)
        self.opts_btn.setToolTip(rich_tip(_("Where and how the search looks"), ", ".join(chosen) + ".",
                                          notes=[_("Changing an option looks again at once.")]))

    def _options_changed(self, *_args):
        self._show_options()
        self.results_key = None
        self._fill()
        if self.term.text().strip():
            self._start_search(now=True)

    def _search_key(self):
        term = self.term.text().strip()
        return (term, self._kind(), self._status(),
                tuple(sorted(k for k, a in self.opts.items() if a.isChecked())))

    # ------------------------------------------------------------ loading
    def reload(self):
        self.load_error = ""
        run_async(apps.installed, on_done=self._installed_loaded)
        run_async(backend.repos, on_done=self._repos_loaded)
        run_async(backend.locks, on_done=self._locks_loaded)
        run_async(_read_updates, on_done=self._updates_loaded)
        ap = self.ctx.pages.get("apps")
        if self.local and ap is not None:
            # the AppImages and the web apps are read by the Applications page, whose buttons act on them: one list
            ap._scan_appimages()
            run_async(webapps.scan, on_done=ap._webapps_loaded)
            if websources.load():
                run_async(apps.web_updates, on_done=self._web_updates_loaded)
        if self.catalogue is not None:
            run_async(apps.installed_names, on_done=self._names_loaded)
        # the same list or search again: what was just installed or removed shows as it is (what there was stays until
        # the answer comes: the rows do not go and come back)
        if self.list_key and self.list_key != "updates":
            self._read_list()
        elif self.term.text().strip():
            self._start_search(now=True)
        self._look_marks()
        self._fill()

    def showEvent(self, ev):
        super().showEvent(ev)
        self._watch_timer.start()
        if self._stale_states:
            self._stale_states = False
            self._queue_timer.start(0)

    def hideEvent(self, ev):
        super().hideEvent(ev)
        self._watch_timer.stop()

    def _installed_loaded(self, res, err):
        if err:
            self.load_error = str(err)
        self.installed = res or []
        self._fill()

    def have_read(self, res):
        """What you have, read for the search of the start before this page was opened: it reads it again when it
        opens."""
        if self.installed is None and res is not None:
            self.installed = list(res)
            self._fill()

    def _repos_loaded(self, res, err):
        if err or res is None:
            return
        self.repos = {r["name"]: r for r in res}
        self._fill_repo_btn(res)
        if self.list_key == "repo":  # enabled, disabled or removed since: the list says so
            now = next((r for r in res if r["alias"] == self.list_repo["alias"]), None)
            if now is None:
                self.chips["all"].setChecked(True)  # (leaves the list)
            elif now != self.list_repo:
                self.list_repo = now
                if not now["enabled"]:
                    self.marks.clear()  # nothing can be installed from it now
                self._read_list()
        self.list.viewport().update()

    def _locks_loaded(self, res, err):
        if err or res is None:
            return
        self.locked_names = {lk["name"] for lk in res}
        self._queue_redraw()

    def _updates_loaded(self, res, err):
        if err or not res:
            return
        rpm, fp = res
        self.updates = {u["name"]: u for u in rpm}
        self.updates_known = True
        self.fp_updates = {(flatpak_installation(u.get("installation")), u.get("application") or "") for u in fp}
        self.list.viewport().update()
        if self.list_key == "updates":
            self._fill()
        self._queue_redraw()

    def _web_updates_loaded(self, res, err):
        if res:
            self.web_new = dict(res)
            self.list.viewport().update()
            self._respeak()

    def _load_catalogue(self):
        if self.catalogue is not None or self.catalogue_loading:
            return
        self.catalogue_loading = True
        run_async(apps.installed_names, on_done=self._names_loaded)
        ap = self._apps_page()
        if ap is not None and ap.catalogue:
            self._catalogue_loaded(ap.catalogue, None)  # Discover read them already: the same entries, not twice
            return
        run_async(apps.catalogue, on_done=self._catalogue_loaded)

    def _catalogue_loaded(self, res, err):
        self.catalogue_loading = False
        self.catalogue_raw = res or []  # as apps.catalogue() gives it (a program in both places: one entry, "alts")
        entries = []
        for a in res or []:
            a["catalogue"] = True
            entries.append(a)
            for alt in a.get("alts") or ():
                alt["catalogue"] = True
                entries.append(alt)
        self.catalogue = entries
        self._by_appstream, self._appstream_of = {}, {}
        for a in entries:
            if a.get("appstream"):
                self._by_appstream.setdefault(a["appstream"], []).append(a)
                self._appstream_of.setdefault((a["kind"], a["package"]), a["appstream"])
        if self.term.text().strip():
            self._fill()
        if self.card.mode == "package" and self.card.current and self.card.entry:
            self.card.show_state(self.card.current)  # "also on Flathub (3.0.21)", now that the catalogues say it

    def _names_loaded(self, res, err):
        if res:
            self.rpm_names, self.flatpak_ids = res
            self._queue_redraw()  # (what is installed: the rows and the card)

    # ------------------------------------------------------------ the filters, the lists
    def _place(self):
        """Where the ticks belong: the search and the programs you have (None), a list, or a repository."""
        return ("repo", self.list_repo["alias"]) if self.list_key == "repo" else self.list_key

    def _change_marks(self):
        """Another place shows: its own ticks, the ones it had when you left it."""
        place = self._place()
        if place == self._marks_of:
            return
        self._shown_key = self._shown_obj = None  # (the card of the same package may say something else here)
        if self.marks:
            self._put_by[self._marks_of] = self.marks
        self.marks, self._marks_of = self._put_by.pop(place, {}), place
        self._main = None
        self._look_marks()  # what has been installed or removed meanwhile is done

    def online_term(self):
        """What the search on line starts with: what is written in the field."""
        return "" if self.list_key else self.term.text()

    def _online_left(self):
        self._mark_filter()

    def _filter_chosen(self, key):
        self.filter = key
        self.online.leave()
        if self.list_key:
            self.list_key = None
            self.list_results = None  # (a repository's: tens of thousands of packages)
            self.lists_btn.setText(_("More lists") + " ▾")
            self.repo_btn.setText(_("By repository") + " ▾")
            self._show_placeholder()
            self._mark_filter()
            self.marking = True
            self._change_marks()
            text, self._text_before = self._text_before, ""
            if text and not self.term.text():
                self.term.setText(text)  # the search there was
            elif self.term.text().strip():  # what was written for a repository: now everywhere
                self._search_timer.start()
        self._fill()

    def open_list(self, key):
        """One of "More lists ▾" in the list (only shows; the boxes tick several to do the same with them). The text
        of the search is put away meanwhile: it does not look in these lists (it does in a repository's)."""
        if key != "repo":
            self._put_text("")
        self.list_key = key
        self.online.leave()
        if key == "repo":
            self.lists_btn.setText(_("More lists") + " ▾")
            self.repo_btn.setText(self.list_repo["name"] + " ▾")
            self.repo_btn.setChecked(True)
        else:
            self.lists_btn.setText(dict(LISTS)[key] + " ▾")
            self.lists_btn.setChecked(True)
            self.repo_btn.setText(_("By repository") + " ▾")
        self._mark_filter()
        self._show_placeholder()
        self._change_marks()
        self._view = None
        self.list_results, self.list_error, self.list_needed = None, "", {}
        self._read_list()

    def _read_list(self):
        """Asks for what the list shows (again after a change: what it showed stays until the answer comes)."""
        key = self.list_key
        self.marking = key != "updates"  # (that list is not for updating: Updates is)
        self.list_id += 1
        lid = self.list_id
        self.repo_when = None
        if key == "repo":
            self.marking = bool(self.list_repo["enabled"])  # nothing can be installed from a disabled one
            run_async(repocontents.packages, self.list_repo,
                      on_done=lambda res, err: self._repo_listed(lid, res, err))
        elif key == "retracted":
            run_async(backend.retracted, repo=None,
                      on_done=lambda res, err: self._list_loaded(lid, key, res, err))
        elif key != "updates":
            run_async(backend.search, "", special=key, repo=None,
                      on_done=lambda res, err: self._list_loaded(lid, key, res, err))
        self._fill()

    def _show_placeholder(self):
        text = (_("Search in {repo}").format(repo=self.list_repo["name"]) if self.list_key == "repo" else
                _("Search programs and packages"))
        self.term.setPlaceholderText(text)
        self.term.setAccessibleName(text)

    def _repo_listed(self, lid, res, err):
        if lid != self.list_id or self.list_key != "repo":
            return
        if res is None and not err:  # no list of it here: downloaded to your folder, the repository stays as it is
            run_async(lambda r=self.list_repo: repocontents.download(r) and repocontents.packages(r),
                      on_done=lambda r, e: self._repo_listed(lid, r, e or (None if r else "?")))
            return
        self.repo_when = res and res["when"]
        self._list_loaded(lid, "repo", res and res["packages"], err)

    def _list_loaded(self, lid, key, res, err):
        if lid != self.list_id or self.list_key != key:
            return
        self.list_results = res or []
        self.list_error = str(err)[:200] if err else ""
        if not err:  # what is not in it any more loses its tick
            here = {self._key_of(d["kind"], d["name"]) for d in self.list_results}
            self._drop_marks([k for k in self.marks if k not in here])
        self._want_icons(self.list_results)
        if key == "orphaned" and self.list_results:
            # "orphaned" only means that no repository has it any more: something installed may still need it
            # (removing it would take that away too), so those cannot be ticked (as on the Packages page)
            self.list_needed = None
            run_async(backend.needed_by, [d["name"] for d in self.list_results if d["installed"]],
                      on_done=lambda r, e, i=lid: self._needed_loaded(i, r or {}))
        self._fill()

    def _needed_loaded(self, lid, needed):
        if lid != self.list_id:
            return
        self.list_needed = needed
        for name in needed:
            self.marks.pop(name, None)
        self._fill()

    # ------------------------------------------------------------ the search
    def _text_changed(self, text):
        if self.list_key == "repo":  # looks in it: its list is all here
            self._fill_timer.start()
            return
        if self.list_key:
            self.chips["all"].setChecked(True)  # (leaves the list)
        if text.strip():
            self._load_catalogue()
        self._fill_timer.start()
        if len(text.strip()) >= 2:
            self._search_timer.start()
        else:
            self._search_timer.stop()

    def search(self, text):
        """Show Programs with this search ("What do you want to do?" opens it so): the programs at once, the
        packages of the repositories a moment later."""
        text = (text or "").strip()
        self.online.leave()
        if self.filter not in ("all", "apps", "packages") or self.list_key:
            self.chips["all"].setChecked(True)
        self.term.setText(text)
        self._view = None  # (from the top, also when it is the search there was)
        self._fill()
        if text:
            self._start_search(now=True)

    def focus_search(self):
        if self.online.on:
            self.online.focus()
            return
        self.term.setFocus(Qt.FocusReason.ShortcutFocusReason)
        self.term.selectAll()

    def _start_search(self, now=False):
        self._search_timer.stop()
        if self.list_key == "repo":
            self._fill()
            return
        key = self._search_key()
        if not key[0]:
            return
        if key == self._searching or (key == self.results_key and not now):
            return
        if self._searching is not None:  # one at a time: this one when the one running ends
            self._search_again = True
            return
        self._searching = key
        self.search_id += 1
        sid = self.search_id
        term, kind, status, on = key
        opts = {k: (k in on) for k in self.opts}
        self._fill()
        run_async(backend.search, term, kind=kind, status=status, **opts,
                  on_done=lambda res, err: self._searched(sid, key, res, err))

    def _searched(self, sid, key, res, err):
        self._searching = None
        if self._search_again:
            self._search_again = False
            QTimer.singleShot(0, self._start_search)
        if sid != self.search_id:
            return
        self.results = res or []
        self.results_key = key
        self.search_error = str(err)[:200] if err else ""
        term = key[0].lower()

        def rank(d):
            # the name you typed first, then the names that start with it, then what you have; the debugging
            # packages last ("vlc", "vlc-codecs", "libvlc5"… "libvlc5-debuginfo")
            n = d["name"].lower()
            debug = n.endswith(("-debuginfo", "-debugsource"))
            return n != term, debug, not n.startswith(term), not d.get("installed"), n
        self.results.sort(key=rank)
        self._by_name = {d["name"]: d for d in self.results if d["kind"] == "package"}
        self._drop_done_marks(self.results)
        self._want_icons(self.results)
        self._fill()
        cur = self.card.current
        if self.card.mode == "package" and cur and self._by_name.get(cur["name"]) not in (None, cur):
            self.card.refine(self._by_name[cur["name"]])  # its versions, now that the search knows them

    def _want_icons(self, results):
        names = [d["name"] for d in results if d.get("installed") and d["name"] not in self._icons_asked]
        names = names[:ICONS_AT_ONCE]
        if names:
            self._icons_asked.update(names)
            run_async(appicons.desktop_icons, names, on_done=self._desktop_icons_loaded)

    def _desktop_icons_loaded(self, icons, err):
        if icons:
            self.desktop.update(icons)
            self.list.viewport().update()
            self.card.refresh_icon()

    def refresh_icons(self):
        """The icons of the packages, once the window has read the catalogue of icons (MainWindow._catalog_loaded)."""
        self.list.viewport().update()
        self.card.refresh_icon()

    def search_online(self):
        self.online.open(self.online_term())

    # ------------------------------------------------------------ the rows
    def row(self, i):
        return self.rows[i] if isinstance(i, int) and 0 <= i < len(self.rows) else None

    def _apps_page(self):
        return self.ctx.pages.get("apps")

    def _have_apps(self):
        """The programs you have: of the repositories and Flatpak (read here), the web apps and the AppImages (read
        by the Applications page)."""
        ap = self._apps_page()
        extra = (list(ap.webapps) + list(ap.appimages)) if (ap is not None and self.local) else []
        return list(self.installed or []) + extra

    def _wanted(self, a):
        """Whether a program shows with the filter chosen."""
        f = self.filter
        if f in ("all", "apps"):
            return True
        if f == "flatpak":
            return a["kind"] == "flatpak"
        if f == "web":
            return a.get("origin") in ("web", "webapp")
        if f == "appimage":
            return a["kind"] == "appimage"
        return False

    def _build_rows(self):
        term = self.term.text().strip()
        if self.list_key:
            return self._list_rows()
        if term:
            return self._search_rows(term)
        return self._mine_rows()

    def _mine_rows(self):
        rows = []
        if self.filter == "packages":
            return [dict(t=HINT, text=_("Write in the field above what you are looking for: the packages of your "
                                        "repositories show here. “More lists ▾” shows the orphaned, unneeded… "
                                        "packages."))]
        if self.installed is None:
            return [dict(t=HINT, text=_("Looking at what is installed… it takes a few seconds the first time."))]
        if self.load_error:
            rows.append(dict(t=HINT, text=_("Could not read the installed programs: {error}").format(
                error=self.load_error)))
        have = self._have_apps()
        groups = (("repo", _("From the repositories"), [a for a in have if a["kind"] == "rpm" and
                                                         a["origin"] == "repo"]),
                  ("flatpak", "Flatpak", [a for a in have if a["kind"] == "flatpak"]),
                  ("web", _("From the web"), [a for a in have if a["kind"] == "rpm" and a["origin"] == "web"]),
                  ("webapp", _("Web apps"), [a for a in have if a["kind"] == "webapp"]),
                  ("appimage", "AppImage", [a for a in have if a["kind"] == "appimage"]))
        for _key, title, items in groups:
            items = [a for a in items if self._wanted(a)]
            if not items:
                continue
            rows.append(dict(t=HEAD, text=title, count=len(items)))
            rows += [dict(t=APP, a=a) for a in items]
        if not any(r["t"] == APP for r in rows):
            rows.append(dict(t=HINT, text=_("Nothing here.")))
        if self.local and self.filter in ("all", "apps"):
            rows.append(dict(t=LINK, title=_("Own installers"), icon="application-x-shellscript",
                             line=_("Programs installed with an installer of their own (a .sh, a .run…)"),
                             go=lambda: self.ctx.go("scripts")))
        return rows

    def _installed_app(self, a):
        if a["kind"] == "rpm":
            return not a.get("catalogue") or a["package"] in self.rpm_names
        if a["kind"] == "flatpak":
            return not a.get("catalogue") or a["package"] in self.flatpak_ids
        return True

    def _programs(self, term):
        """The programs that match a search: what you have, then the catalogues (each place on a row of its own). A
        program is found as in the search of the start (finder.how_found: its name, what it is for, its summary), or
        with the text anywhere in its name. A program of a catalogue that is the same as one you have (finder.twin_of)
        goes right after yours, and its row says it (self._twins)."""
        t = term.lower()
        q, whole = finder.words_of(term), finder.fold(term)
        short = len("".join(q)) < finder.MIN_LETTERS

        def how(a):
            found = None if short or not q else finder.how_found(q, *finder.entry_words(a))
            return found or ((1, 0) if matches(a, t) else None)
        ranks = {}
        have = []
        for a in self._have_apps():
            h = how(a)
            if h:
                ranks[id(a)] = h
                have.append(a)
        seen = {(a["kind"], a["package"]) for a in have}
        found = []
        for a in self.catalogue or ():
            k = (a["kind"], a["package"])
            if k in seen:
                continue
            h = how(a)
            if h:
                seen.add(k)
                ranks[id(a)] = h
                found.append(a)
        status = self._status()
        if self._names_dict[0] is not self.rpm_names:  # (one dict per answer of rpm: finder keeps what it works out)
            self._names_dict = (self.rpm_names, dict.fromkeys(self.rpm_names, "installed"))
        mine = finder._mine(self.ctx, self.catalogue_raw or [], self._names_dict[1],
                            dict.fromkeys(self.flatpak_ids, "system"))
        self._twins = {}

        def rank(a):
            name, pkg = a["name"].lower(), a["package"].lower()
            cls = -1 if t in (pkg, pkg.rsplit(".", 1)[-1]) else ranks[id(a)][0]
            return (finder.fold(a["name"]) != whole, finder._tier(cls, bool(self._installed_app(a))), cls,
                    not name.startswith(t), name)
        out = []
        for a in sorted(have + found, key=rank):
            if status == "installed" and not self._installed_app(a):
                continue
            if status == "not-installed" and self._installed_app(a):
                continue
            twin = None if a["kind"] not in ("rpm", "flatpak") or self._installed_app(a) else finder.twin_of(mine, a)
            if twin:
                self._twins[a["kind"], a["package"]] = twin
                mate = twin.get("entry")
                if status == "all" and mate is not None and not any(x is mate for x in out):
                    k = (twin["kind"], twin["package"])
                    mate = next((x for x in have + found if (x["kind"], x["package"]) == k), mate)
                    if not any(x is mate for x in out):
                        out.append(mate)  # yours first, also when the words did not find it
            if not any(x is a for x in out):
                out.append(a)
        return out

    def _search_rows(self, term):
        rows = []
        f = self.filter
        programs_too = self._kind() == "package"
        shown_pkgs = set()
        if f != "packages" and programs_too:
            progs = [a for a in self._programs(term) if self._wanted(a)]
            more = max(0, len(progs) - MAX_PROGRAMS)
            progs = progs[:MAX_PROGRAMS]
            names = {}
            for a in progs:
                names[a["name"].lower()] = names.get(a["name"].lower(), 0) + 1
            rows.append(dict(t=HEAD, text=_("Programs"), count=len(progs) + more))
            for a in progs:
                rows.append(dict(t=APP, a=a, dup=a["kind"] == "flatpak" and names[a["name"].lower()] > 1))
                if a["kind"] == "rpm":
                    shown_pkgs.add(a["package"])
            if more:
                rows.append(dict(t=HINT, text=ngettext("And {n} more program: write more of the name to find it.",
                                                       "And {n} more programs: write more of the name to find them.",
                                                       more).format(n=more)))
            if not progs:
                rows.append(dict(t=HINT, text=_("Reading the catalogues of the repositories and of your Flatpak "
                                                "remotes…") if self.catalogue is None else
                                 _("No program has this name.")))
        if f in ("all", "packages"):
            if f == "packages":
                shown_pkgs = set()
            if self.results_key == self._search_key():
                pkgs = [d for d in self.results if d["name"] not in shown_pkgs or d["kind"] != "package"]
                rows.append(dict(t=HEAD, text=_("Packages"), count=len(pkgs)))
                rows += [dict(t=PKG, d=d) for d in pkgs]
                if self.search_error:
                    rows.append(dict(t=HINT, text=_("The search failed: {error}").format(error=self.search_error)))
                elif not pkgs:
                    rows.append(dict(t=HINT, text=_("Nothing was found.") if not self.results else
                                     _("No other package has this name.")))
            else:
                rows.append(dict(t=HEAD, text=_("Packages"), count=None))
                rows.append(dict(t=HINT, text=_("Searching the packages of your repositories…") if len(term) >= 2
                                 else _("Write one more letter, or press Enter, to search the packages.")))
            if not any(r["t"] in (APP, PKG) for r in rows) and self.catalogue is not None:
                rows += self._close_rows(term)
        rows.append(dict(t=ONLINE, title=_("Also online: {term}").format(term=term),
                         line=_("OBS, Fedora COPR, Flathub and the web sites of the authors, with what is good and "
                                "not so good about each place")))
        return rows

    def _close_rows(self, term):
        """Nothing has all the words: the programs of the catalogues that have some of them, or nearly."""
        found = [p["entry"] for p in finder.close_programs(self.ctx, term, limit=MAX_CLOSE, cat=self.catalogue_raw)]
        status = self._status()
        found = [a for a in found if self._wanted(a) and (
            status == "all" or (status == "installed") == bool(self._installed_app(a)))]
        names = [a["name"].lower() for a in found]
        return [dict(t=HEAD, text=_("Perhaps you are looking for"), count=len(found))] * bool(found) + [
            dict(t=APP, a=a, dup=a["kind"] == "flatpak" and names.count(a["name"].lower()) > 1) for a in found]

    def _repo_rows(self):
        what = self.list_repo["name"]
        if self.list_results is None:
            return [dict(t=HEAD, text=what, count=None), dict(t=HINT, text=_("Reading what it has…"))]
        t = self.term.text().strip().lower()
        found = [d for d in self.list_results if not t or t in d["name"].lower() or t in d["summary"].lower()]
        if t:
            found.sort(key=lambda d: (d["name"].lower() != t, not d["name"].lower().startswith(t),
                                      t not in d["name"].lower()))
        rows = [dict(t=HEAD, text=what, count=len(found))]
        if not self.list_repo["enabled"]:
            for d in found[:MAX_REPO]:
                d["reader"] = lambda name, _kind, r=self.list_repo: repocontents.info(r, name)
        rows += [dict(t=PKG, d=d, line=d["best"]["edition"] + " · " + d["summary"], checkable=self.list_repo["enabled"])
                 for d in found[:MAX_REPO]]
        if len(found) > MAX_REPO:
            rows.append(dict(t=HINT, text=_("And {n} more: write part of the name above to find them.").format(
                n=len(found) - MAX_REPO)))
        if self.list_error:
            rows.append(dict(t=HINT, text=_("Its list could not be read: {error}").format(error=self.list_error)))
        elif not found:
            rows.append(dict(t=HINT, text=_("Nothing was found.")))
        return rows

    def _list_rows(self):
        key = self.list_key
        if key == "repo":
            return self._repo_rows()
        what = LIST_WHAT[key]
        if key == "updates":
            have = [a for a in self._have_apps() if self._app_update(a)]
            rows = [dict(t=HEAD, text=what, count=len(have))]
            rows += [dict(t=APP, a=a) for a in have]
            if not have:
                rows.append(dict(t=HINT, text=_("No program has a new version waiting.")))
            return rows
        if self.list_results is None:
            return [dict(t=HEAD, text=what, count=None), dict(t=HINT, text=_("Searching…"))]
        rows = [dict(t=HEAD, text=what, count=len(self.list_results))]
        for d in self.list_results:
            e = dict(t=PKG, d=d)
            who = (self.list_needed or {}).get(d["name"])
            if who:
                more = len(who) - 3
                shown = (ngettext("{names} and {n} more", "{names} and {n} more", more).format(
                    names=", ".join(who[:3]), n=more) if more > 0 else
                    _("{list} and {last}").format(list=", ".join(who[:-1]), last=who[-1]) if len(who) > 1 else who[0])
                e.update(checkable=False, line=_("Still needed by {names}").format(names=shown), line_color=ORANGE)
            elif key == "orphaned" and self.list_needed is None and d["installed"]:
                e["checkable"] = False  # not until it is known which of them other packages still need
            rows.append(e)
        if self.list_error:
            rows.append(dict(t=HINT, text=_("The search failed: {error}").format(error=self.list_error)))
        elif not self.list_results:
            rows.append(dict(t=HINT, text=_("No retracted packages: the vendor of every package you have still "
                                            "stands by the version you have.") if key == "retracted" else
                             _("Nothing was found.")))
        return rows

    @staticmethod
    def _key(e):
        if e["t"] == APP:
            a = e["a"]
            return (APP, a["kind"], a["package"], a.get("installation") or "", bool(a.get("catalogue")))
        if e["t"] == PKG:
            return (PKG, e["d"]["kind"], e["d"]["name"])
        return None

    def _current_entry(self):
        it = self.list.currentItem()
        return self.row(it.data(ROW_ROLE)) if it is not None else None

    @staticmethod
    def _which(key):
        """The program or the package of a key (_key): installing it changes its row (it is not one of the catalogue any
        more, or it is a program now), but it is still that one."""
        return key and ("package" if key[1] == "rpm" else key[1], key[2])

    def _coming(self):
        """Whether some of the rows of what is searched for (or of the list) have not come yet."""
        if self.list_key:
            return self.list_key != "updates" and self.list_results is None
        if self.installed is None:
            return True
        term = self.term.text().strip()
        if not term:
            return False
        return self.catalogue_loading or self._searching is not None or (
            self.filter in ("all", "packages") and len(term) >= 2 and self.results_key != self._search_key())

    def _row_chosen(self):
        """You chose another row: it stays chosen while the list is filled again. Its card comes when the selection
        stops moving; until then the buttons there are of the row before, and a click on them does nothing."""
        e = self._current_entry()
        if e is not None and e["t"] in (APP, PKG):
            self._hold = self._key(e)
        self._ask_card()

    def _ask_card(self):
        e = self._current_entry()
        if e is not None and self._key(e) != self._shown_key:
            self.card.btn_box.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._card_timer.start()

    def _hurry_card(self):
        """The card of the row chosen, now: a click on the row, or the keyboard going on to the card."""
        if self._card_timer.isActive():
            self._card_timer.stop()
            self._show_current()

    def eventFilter(self, obj, ev):
        if obj is getattr(self, "list", None) and ev.type() == QEvent.Type.FocusOut:
            self._hurry_card()
        return super().eventFilter(obj, ev)

    def focus_rows(self):
        """The keyboard to the row chosen."""
        self.list.setFocus(Qt.FocusReason.OtherFocusReason)

    def _where(self):
        """The rows in sight, from the top: [(key, where its top is)]; [] when the list is at its top."""
        if not self.list.verticalScrollBar().value():
            return []
        out, h = [], self.list.viewport().height()
        first = self.list.itemAt(QPoint(8, 0))
        for i in range(max(0, self.list.row(first) if first is not None else 0), self.list.count()):
            it = self.list.item(i)
            top = self.list.visualItemRect(it).top()
            if top > h:
                break
            e = self.row(it.data(ROW_ROLE))
            if e and self._key(e) is not None:
                out.append((self._key(e), top))
        return out

    def _back_to(self, where, value):
        """The same rows in sight as before (_where)."""
        bar = self.list.verticalScrollBar()
        self.list.doItemsLayout()
        at = {}
        for i, e in enumerate(self.rows):
            at.setdefault(self._which(self._key(e)), i)
        for key, top in where:
            i = at.get(self._which(key))
            if i is not None:
                bar.setValue(bar.value() + self.list.visualItemRect(self.list.item(i)).top() - top)
                return
        bar.setValue(value)

    def _in_sight(self, it):
        return it is not None and self.list.viewport().rect().intersects(self.list.visualItemRect(it))

    def _fill(self):
        """Builds the rows again. In the same search or list, the row chosen, what is in sight and the keyboard stay as
        they were, as long as the program is still there; a new one begins at the top, with its first row chosen."""
        self._fill_timer.stop()
        view = (self._place(), self.term.text().strip())
        new, filtered = self._view is None or view != self._view[:2], (*view, self.filter) != self._view
        self._view = (*view, self.filter)
        where, value = ([], 0) if new else (self._where(), self.list.verticalScrollBar().value())
        seen = self._in_sight(self.list.currentItem())
        was = [k for k in map(self._key, self.rows) if k is not None]
        if new:
            self._hold = None
        keep = self._hold
        self.rows = self._build_rows()
        self.list.setUpdatesEnabled(False)
        self.list.blockSignals(True)
        self.list.setAutoScroll(False)  # (choosing a row would scroll to it, now or when the page shows)
        try:
            self.list.clear()
            pick = first = near = None
            for i, e in enumerate(self.rows):
                it = QListWidgetItem()
                it.setData(ROW_ROLE, i)
                speak(it, self._spoken(e))
                t = e["t"]
                if t in (APP, PKG):
                    it.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
                    title, line = self.row_texts(e)
                    pkg = e["a"]["package"] if t == APP else e["d"]["name"]
                    it.setToolTip(rich_tip(title, line, "", [pkg] if pkg != title and t == APP and
                                           e["a"]["kind"] in ("rpm", "flatpak") else []))
                    first = first or it
                    if keep is not None and self._key(e) == keep:
                        pick = it
                    elif near is None and keep is not None and self._which(self._key(e)) == self._which(keep):
                        near = it
                    it.setText(title)  # (typing on the list finds a row; screen readers read it)
                elif t in (ONLINE, LINK):
                    it.setFlags(Qt.ItemFlag.ItemIsEnabled)
                    it.setText(self.row_texts(e)[0])
                    it.setToolTip(e.get("line", ""))
                else:
                    it.setFlags(Qt.ItemFlag.NoItemFlags)
                    it.setText(e.get("text") or "")  # a group title: read by screen readers
                self.list.addItem(it)
            pick = pick or near
            coming = self._coming()
            gone = keep is not None and pick is None and not coming
            if gone and not filtered and keep in was:  # it is not there any more: the one that took its place
                now = [i for i, e in enumerate(self.rows) if self._key(e) is not None]
                pick = self.list.item(now[min(was.index(keep), len(now) - 1)]) if now else None
            # (while the rest of the rows come, the row you chose may be one of them: no other is chosen meanwhile)
            target = pick or (first if keep is None or gone else None)
            if target is not None:
                self.list.setCurrentItem(target)
                if not coming:
                    self._hold = self._key(self.row(target.data(ROW_ROLE)))
            if filtered and pick is None:
                where, value = [], 0
            self._back_to(where, value)
            if pick is not None and (seen or filtered) and not self._in_sight(pick):
                self.list.scrollToItem(pick)
        finally:
            self.list.setAutoScroll(True)
            self.list.blockSignals(False)
            self.list.setUpdatesEnabled(True)
        if target is not None:
            if gone and self.card.isAncestorOf(QApplication.focusWidget() or self):
                self.focus_rows()  # the buttons of the card are of another program now
            self._ask_card()
        elif keep is None or gone:
            self._hold = self._shown_key = self._shown_obj = None
            self.card.clear(_("Choose a program from the list."))
        self._show_info()
        self._show_marking()
        ap = self._apps_page()
        if ap is not None:
            self._seen_lists = (id(ap.webapps), id(ap.appimages))

    def _show_info(self):
        """The grey line over a list or the packages of a repository: what it is, and how many there are."""
        term = self.term.text().strip()
        text = ""
        if self.list_key == "repo":
            r, res = self.list_repo, self.list_results
            bits = [] if r["enabled"] else [_("Disabled")]
            if res is not None:
                n = sum(1 for d in res if d.get("from_here"))
                bits.append(ngettext("you have {n} from here", "you have {n} from here", n).format(n=n) if n else
                            _("you have none from here"))
            if self.repo_when:
                bits.append(_("list of {date}").format(date=QLocale().toString(QDateTime.fromSecsSinceEpoch(
                    int(self.repo_when)).date(), QLocale.FormatType.ShortFormat)))
            text = " · ".join(bits)
        elif self.list_key and self.list_key != "updates":
            if self.list_results is None:
                text = _("Searching…")
            else:
                n = len(self.list_results)
                text = LIST_WHAT[self.list_key] + " · " + ngettext("{n} found", "{n} found", n).format(n=n)
                if self.list_key == "orphaned" and self.list_needed is None and any(
                        d["installed"] for d in self.list_results):
                    text += " · " + _("Looking which of them other packages still need…")
                elif self.list_needed:
                    k = len(self.list_needed)
                    text += " · " + ngettext("{n} is still needed by other packages: it cannot be ticked",
                                             "{n} are still needed by other packages: they cannot be ticked",
                                             k).format(n=k)
        elif term and self._searching is not None:
            text = _("Searching the packages of your repositories…")
        elif term and self.results_key == self._search_key() and not self.results and not self.search_error:
            text = _("Not found in your repositories. “Search online…” looks for it in the openSUSE Build Service, "
                     "in Fedora COPR and on Flathub.")
        self.info.set_full_text(text)
        self.info.setToolTip(text)
        self.info.setVisible(bool(self.list_key and text))  # (the rows of a search say the same)

    # ------------------------------------------------------------ what a row says (ProgramDelegate)
    def _respeak(self):
        """The words of every row for a screen reader again, after the prepared changes, what is installed, the
        locks or the ticks changed (the rows themselves only repaint)."""
        if getattr(self, "list", None) is None:
            return
        for i in range(self.list.count()):
            it = self.list.item(i)
            speak(it, self._spoken(self.row(it.data(ROW_ROLE))))

    def _spoken(self, e):
        """What a screen reader says of a row: its name and what it is, then where it comes from, its state (prepared,
        installed…) and whether it is ticked; the words the row shows, without its dots and arrows."""
        if not e:
            return None
        t = e["t"]
        if t in (ONLINE, LINK):
            title, line = self.row_texts(e)
            return title, line
        if t not in (APP, PKG):
            return (e.get("text") or "", "") if t == HEAD else None
        title, line = self.row_texts(e)
        said = []
        pill = self.row_pill(e)
        if pill and pill[0]:
            said.append(_("comes from {where}").format(where=pill[0]))
        state = self.row_state(e)
        if state and state[0]:
            said.append(state[0])
        if self.markable(e):
            said.append(_("ticked") if self.is_marked(e) else _("not ticked"))
        return ", ".join(x for x in (title, line) if x), ", ".join(said)

    def row_texts(self, e):
        t = e["t"]
        if t == APP:
            a = e["a"]
            name = a["name"] + (" (Flatpak)" if e.get("dup") else "")
            if a["kind"] == "appimage":
                return name, self._apps_page().appimage_line(a)
            if a["kind"] == "webapp":
                return name, a.get("summary") or a.get("host") or _("Web app of {browser}").format(
                    browser=a["origin_name"])
            if a.get("catalogue") and self.term.text().strip() and (a["kind"], a["package"]) in self._twins:
                return name, finder.twin_text(self._twins[a["kind"], a["package"]])
            return name, a.get("summary") or a["package"]
        if t == PKG:
            return e["d"]["name"], e.get("line") or e["d"].get("summary") or ""
        return e.get("title", ""), e.get("line", "")

    def row_icon(self, e):
        t = e["t"]
        if t == APP:
            return self._apps_page().app_icon(e["a"])
        if t == PKG:
            return PackagesPage.pkg_icon(self, e["d"])
        if t == ONLINE:
            return icon("internet-services", "applications-internet", "globe")
        if t == LINK:
            return icon(e.get("icon") or "go-next")
        return None

    def pkg_icon(self, d):
        """(The package card asks its host for this.)"""
        a = self.card.entry if self.card.entry and self.card.entry.get("package") == d.get("name") else None
        if a is not None:
            return self._apps_page().app_icon(a)
        return PackagesPage.pkg_icon(self, d)

    def repo_pill(self, name):
        """Where a package comes from, as a pill: openSUSE (green), another repository (purple, by its name), a
        local folder (grey) or none (orange). The colours are the same on every page (sources_data.origin_color)."""
        if not name or name in NO_REPO:
            return _("No repository"), origin_color("none")
        r = self.repos.get(name)
        kind = origin_kind(r) if r is not None else "repo"
        return ("openSUSE" if kind == "opensuse" else name), origin_color(kind)

    def _taken(self, d):
        """The version zypper would install: of the repository with the lowest priority number, then the newest one."""
        def order(v):
            try:
                return int((self.repos.get(v["repo"]) or {}).get("priority") or 99)
            except ValueError:
                return 99
        there = [v for v in d.get("versions") or () if v["status"] != "installed" and v["repo"] in self.repos]
        first = min(map(order, there), default=0)
        return backend.best_version([v for v in there if order(v) == first]) or d.get("best") or next(
            iter(d.get("versions") or ()), None)

    def row_pill(self, e):
        t = e["t"]
        if t == PKG and self.list_key == "repo":
            return None  # (all of them are from it)
        if t == PKG:
            d = e["d"]
            ref = d.get("installed") or self._taken(d)
            return self.repo_pill(ref["repo"] if ref else "")
        if t != APP:
            return None
        a = e["a"]
        k = a["kind"]
        if k == "rpm":
            if a.get("catalogue"):
                return "openSUSE", origin_color("opensuse")
            if a["origin"] == "web":
                return self._apps_page().origin_badge(a)
            return self.repo_pill(a.get("origin_name"))
        if k == "flatpak":
            name = a.get("origin_name") or a.get("remote") or "Flatpak"
            return (name.capitalize() if name == "flathub" else name), origin_color("flatpak")
        return self._apps_page().origin_badge(a)

    def prepared_text(self, name, installed):
        """What the prepared changes will do to this package, in words, or None."""
        q = self.ctx.queue
        st = q.state_of(name)
        if st == "install":
            return (_("Prepared: to be updated") if installed else _("Prepared")), BLUE
        if st == "remove":
            return _("Prepared: to be removed"), BLUE
        for a in q.of("lock", "unlock"):
            if a.target == name:
                return (_("Prepared: to be locked") if a.kind == "lock" else _("Prepared: to be unlocked")), BLUE
        return None

    def plain_state(self, name, installed, newer=False):
        if name in self.locked_names:
            return _("Locked"), GREY
        if installed and (newer or name in self.updates):
            return _("Update available"), GREEN
        if installed:
            return _("Installed"), GREEN
        return None

    def _fp_update(self, a):
        return (flatpak_installation(a.get("installation")), a["package"]) in self.fp_updates

    def _app_update(self, a):
        """The new version waiting for a program you have, or None."""
        k = a["kind"]
        if k == "rpm":
            if not self._installed_app(a):
                return None
            if a.get("origin") == "web":
                found = getattr(self.ctx.pages.get("websources"), "found", {}).get(a["package"]) or {}
                if found.get("newer"):
                    return found.get("version") or "?"
                return self.web_new.get(a["package"])
            up = self.updates.get(a["package"])
            return up["edition"] if up else None
        if k == "flatpak":
            return "?" if self._installed_app(a) and self._fp_update(a) else None
        if k == "appimage":
            return self._apps_page().update_of(a)
        return None

    def row_state(self, e):
        t = e["t"]
        if t == PKG:
            d = e["d"]
            inst = bool(d.get("installed"))
            if self.list_key == "repo" and inst and not d["from_here"]:
                return self.prepared_text(d["name"], inst) or (_("Yours is from elsewhere"), GREY)
            return self.prepared_text(d["name"], inst) or self.plain_state(d["name"], inst)
        if t != APP:
            return None
        a = e["a"]
        k = a["kind"]
        if k == "rpm":
            inst = self._installed_app(a)
            return (self.prepared_text(a["package"], inst) or
                    self.plain_state(a["package"], inst, newer=bool(self._app_update(a))))
        if k == "flatpak":
            inst = self._installed_app(a)
            st = self.ctx.queue.flatpak_state(a["package"], flatpak_installation(a.get("installation"))
                                              if inst else None)
            if st == "flatpak-uninstall" and inst:
                return _("Prepared: to be removed"), BLUE
            if st == "flatpak-install" and not inst:
                return _("Prepared"), BLUE
            if st == "flatpak-update" and inst and self._fp_update(a):
                return _("Prepared: to be updated"), BLUE
            if inst and self._fp_update(a):
                return _("Update available"), GREEN
            return (_("Installed"), GREEN) if inst else None
        if a.get("orphan"):
            return _("Not working"), ORANGE
        if k == "appimage" and self._app_update(a):
            return _("Update available"), GREEN
        return None

    def also_on(self, a):
        """The other places that have this program ("Flathub (3.0.21)"), from the catalogues; '' when none."""
        if not a or not self._by_appstream:
            return ""
        sid = a.get("appstream") or self._appstream_of.get((a["kind"], a["package"])) or ""
        out = []
        for s in self._by_appstream.get(sid, ()):
            if s["kind"] == a["kind"] and (s["kind"] == "rpm" or s["package"] == a["package"]):
                continue
            place = "openSUSE" if s["kind"] == "rpm" else (s.get("origin_name") or s.get("remote") or "Flatpak")
            out.append(f"{place} ({s['release']})" if s.get("release") else place)
        return ", ".join(dict.fromkeys(out))

    # ------------------------------------------------------------ ticking several (pages/tickedline.py)
    @staticmethod
    def _key_of(kind, name, installation=""):
        """A package's key is its name; a pattern, a Flatpak app… may have the same one."""
        return name if kind == "package" else ":".join(x for x in (kind, installation, name) if x)

    def _mark_key(self, e):
        d = self._mark_info(e)
        return self._key_of(d["kind"], d["name"], d.get("installation") or "")

    def _mark_info(self, e):
        """What the page keeps of a ticked row: name (the package, the app ID), kind ("package", "pattern"…, "flatpak"),
        installed, title (its name for people), app (it is a program with an entry in the menu) and source (where it
        comes from); of a Flatpak app also its remote and, when it is installed, its installation."""
        if e["t"] == PKG:
            d = e["d"]
            info = dict(name=d["name"], kind=d["kind"], installed=bool(d.get("installed")), title=d["name"], app=False,
                        source=self.list_repo["name"] if self.list_key == "repo" else (self.row_pill(e) or ("",))[0])
            if self.list_key == "repo" and not info["installed"]:  # that one, not the one zypper would choose
                info.update(alias=self.list_repo["alias"], edition=d["best"]["edition"])
            return info
        a = e["a"]
        inst = self._installed_app(a)
        if a["kind"] == "flatpak":
            return dict(name=a["package"], kind="flatpak", installed=inst, title=a["name"], app=True,
                        remote=a.get("remote") or a.get("origin_name") or "flathub",
                        source=a.get("origin_name") or a.get("remote") or "Flathub",
                        # (installed: where it is; else where its remote is, which may be only the user's)
                        installation=flatpak_installation(a.get("installation")) if inst else
                        apps.install_where(a) if a.get("installations") else "")
        return dict(name=a["package"], kind="package", installed=inst, title=a["name"], app=True,
                    source=a.get("origin_name") or "")

    def markable(self, e):
        if not self.marking or not e or e.get("checkable") is False:
            return False
        return e["t"] == PKG or (e["t"] == APP and e["a"]["kind"] in ("rpm", "flatpak"))

    def is_marked(self, e):
        return self._mark_key(e) in self.marks

    def _marks_changed(self, yours=True):
        """yours: you ticked or unticked, so the main button may do something else from now on (_main)."""
        if yours or not self.marks:
            self._main = None
        self.list.viewport().update()
        self._show_marking()

    def toggle_mark(self, e, to_here=False):
        """Tick or untick a row. to_here (Shift+click): the same for every row from the last one that was clicked."""
        key = self._mark_key(e)
        on = key not in self.marks
        rows = [e]
        if to_here and self._mark_from is not None:
            keys = [self._mark_key(r) if self.markable(r) else None for r in self.rows]
            if key in keys and self._mark_from in keys:
                a, b = sorted((keys.index(self._mark_from), keys.index(key)))
                rows = [r for r in self.rows[a:b + 1] if self.markable(r)]
        for r in rows:
            k = self._mark_key(r)
            if on:
                self.marks.setdefault(k, self._mark_info(r))
            else:
                self.marks.pop(k, None)
        self._mark_from = key
        self._marks_changed()
        n = len(self.marks)
        announce(self.list, self._count_text() if n else _("Nothing is ticked"))

    def _count_text(self):
        n = len(self.marks)
        return ngettext("{n} ticked", "{n} ticked", n).format(n=n)

    def _markable_rows(self):
        return [e for e in self.rows if self.markable(e)]

    def mark_all(self):
        """Every row that has a box, besides what is ticked already (from another search)."""
        for e in self._markable_rows():
            self.marks.setdefault(self._mark_key(e), self._mark_info(e))
        self._marks_changed()

    def unmark_all(self):
        self.marks.clear()
        self._marks_changed()

    def _look_marks(self):
        """After a change: what was ticked and has been installed or removed since is done, and loses its tick (the
        line kept offering to remove a program that was gone). What is still as it was stays ticked."""
        asked = {k: d for k, d in self.marks.items() if d["kind"] == "package"}
        if asked:
            run_async(backend.installed_versions, [d["name"] for d in asked.values()],
                      on_done=lambda res, err: self._marks_looked(asked, res, err))
        apps_too = {k: d for k, d in self.marks.items() if d["kind"] == "flatpak"}
        if apps_too:
            run_async(flatpak.installed, on_done=lambda res, err: self._flatpak_marks_looked(apps_too, res, err))

    def _marks_looked(self, asked, there, err):
        if err or there is None:  # rpm does not answer: they stay
            return
        self._drop_marks([k for k, d in asked.items() if d["installed"] != bool(there.get(d["name"]))], asked)

    def _flatpak_marks_looked(self, asked, there, err):
        if err or there is None:
            return
        have = {(r.get("application"), flatpak_installation(r.get("installation"))) for r in there}
        ids = {app for app, _inst in have}
        self._drop_marks([k for k, d in asked.items() if d["installed"] != (
            (d["name"], d["installation"]) in have if d["installed"] else d["name"] in ids)], asked)

    def _drop_marks(self, keys, asked=None):
        """These are done. asked: the ticks they were (one ticked again meanwhile stays)."""
        gone = [k for k in keys if k in self.marks and (asked is None or self.marks[k] is asked.get(k))]
        for k in gone:
            del self.marks[k]
        if gone:
            self._marks_changed(yours=False)

    def _drop_done_marks(self, results):
        """The same for the patterns and the rest that rpm does not know by their name: from a new search."""
        for d in results:
            key = self._key_of(d["kind"], d["name"])
            m = self.marks.get(key)
            if m and d["kind"] != "package" and m["installed"] != bool(d.get("installed")):
                del self.marks[key]

    def _ticked_groups(self):
        """The ticked ones: (to install, to remove, to lock, protected: they are not removed)."""
        marked = list(self.marks.values())
        have = [d for d in marked if d["installed"]]
        kept = [d for d in have if d["kind"] in ("package", "flatpak") and protect.is_protected(
            self.ctx.settings, "rpm" if d["kind"] == "package" else "flatpak", d["name"])]
        return ([d for d in marked if not d["installed"]], [d for d in have if d not in kept],
                [d for d in marked if d["kind"] == "package" and d["name"] not in self.locked_names], kept)

    def _hint_texts(self):
        """What the boxes are for, from the longest to the shortest: in a list of what you have, to remove."""
        rows = self._markable_rows()
        if self.list_key in ("orphaned", "unneeded", "retracted") or self.filter == "web" and not self.list_key or (
                rows and self.term.text().strip() and all(self._mark_info(e)["installed"] for e in rows)):
            return [_("<b>To remove several,</b> tick their boxes"), _("<b>Several?</b> Tick their boxes")]
        if not self.list_key and not self.term.text().strip():
            return [_("<b>To install several,</b> search for each one and tick it"),
                    _("<b>Several?</b> Search for them and tick them"), _("<b>Several?</b> Tick their boxes")]
        return [_("<b>To install several,</b> tick their boxes"), _("<b>Several?</b> Tick their boxes")]

    def _show_marking(self):
        self._respeak()  # "ticked", "not ticked"
        self.opts_btn.setVisible(self.list_key != "repo")  # (it looks in the names and in what they are)
        line = self.ticked_line
        n = len(self.marks)
        if not n:
            if not self.marking or (not self._markable_rows() if self.list_key in LIST_WHAT  # (an empty list)
                                    else self.filter == "appimage" and not self.list_key):
                line.off()
            elif line.hint(self._hint_texts(), self.list_key in LIST_WHAT and len(self._markable_rows()) > 1):
                self.focus_rows()  # (the keyboard was on a button that is gone)
            return
        to_install, have, lockable, kept = self._ticked_groups()
        more = []
        if to_install:
            main, group = "install", to_install
            more.append(("bar_install", _("Prepare the installation in the bar"), "list-add",
                         self._mark_tip("bar_install", to_install)))
            if have:
                more.append(("remove", dots(self._mark_label("remove", have, n)[0]), "edit-delete",
                             self._mark_tip("remove", have)))
        else:
            main, group = "remove", have
        if have:
            more.append(("bar_remove", _("Prepare the removal in the bar"), "edit-delete",
                         self._mark_tip("bar_remove", have)))
        if lockable:
            more.append(("lock", self._mark_label("lock", lockable, n)[0], "object-locked",
                         self._mark_tip("lock", lockable)))
        self._main = self._main or main
        if main != self._main:
            # what you ticked is done, and the rest would be the opposite ("Remove Kate…" where "Install the 2 not
            # installed…" was, under the mouse): it waits in "More" until you tick or untick something
            more.insert(0, (main, dots(self._mark_label(main, group or kept, n)[0]),
                            "list-add" if main == "install" else "edit-delete",
                            self._mark_tip(main, group) if group else _("It is protected: stop protecting it first.")))
        rows = self._markable_rows()
        more.append(None)
        if not all(self.is_marked(e) for e in rows):
            more.append(("all", _("Tick all"), "edit-select-all", _(
                "Tick every row that can be ticked, to do the same with all of them. Nothing changes until you choose "
                "what to do with them.")))
        more.append(("none", _("Untick all"), "edit-select-none", _("Untick every row. What is prepared stays as it "
                                                                    "is.")))
        if self._thinking:
            texts, tip = [_("Looking at what it needs…"), _("Looking…")], ""
        elif group:
            texts, tip = [dots(x) for x in self._mark_label(main, group, n)], self._mark_tip(main, group)
        else:  # only protected ones
            texts = [dots(x) for x in self._mark_label(main, kept, n)]
            tip = _("It is protected: stop protecting it first.")
        if main != self._main:
            if line.rest(self._count_text(), more):
                self.focus_rows()
            return
        line.ticked(main, texts, "list-add" if main == "install" else "edit-delete",
                    main == "install" and bool(group), tip, more, enabled=bool(group))

    def _mark_label(self, key, group, n):
        """The label of what is done with the ticked ones, and a shorter one when it does not fit: 'Install VLC', 'Install
        the 3 ticked', or 'Install the 2 not installed' when you have the others."""
        k = len(group)
        if k > 1:
            return [PackagesPage._count_label(key, k, n)]
        named = {"install": _("Install {name}"), "remove": _("Remove {name}"), "lock": _("Lock {name}")}[key]
        return [named.format(name=amp(group[0]["title"])), PackagesPage._count_label(key, k, n)]

    def _mark_command(self, key, group):
        """The command as the terminal would show it, with the first names (the window that asks shows it whole)."""
        out = []
        words = {"install": ("zypper install", "flatpak install"), "remove": ("zypper remove", "flatpak uninstall"),
                 "lock": ("zypper addlock", "")}[key.removeprefix("bar_")]
        for cmd, ds in ((words[0], [d for d in group if d["kind"] != "flatpak"]),
                        (words[1], [d for d in group if d["kind"] == "flatpak"])):
            if ds:
                out.append(" ".join([cmd] + [self._mark_target(d) for d in ds[:4]]) + (" …" if len(ds) > 4 else ""))
        return "; ".join(out)

    @staticmethod
    def _mark_target(d):
        if d.get("alias"):
            return f"{d['alias']}:{d['name']}"
        return d["name"] if d["kind"] in ("package", "flatpak") else f"{d['kind']}:{d['name']}"

    def _mark_tip(self, key, group):
        text = {"install": _("Installs {names} ({command}), after asking."),
                "remove": _("Removes {names} ({command}), after asking."),
                "bar_install": _("Prepares the installation of {names} in the bar at the bottom ({command})."),
                "bar_remove": _("Prepares the removal of {names} in the bar at the bottom ({command}). “Simulate” there "
                                "shows what else would go with it."),
                "lock": _("Prepares a lock on {names} in the bar at the bottom ({command}): then zypper leaves it as "
                          "it is until you unlock it.")}[key]
        tip = text.format(names=names_text([dict(name=d["title"]) for d in group]),
                          command=self._mark_command(key, group))
        return tip if key in ("install", "remove") else tip + " " + _("Nothing changes until you confirm it.")

    def _mark_actions(self, key, group):
        """The changes for these. key: "install", "remove" (with what only they needed) or "lock"."""
        out = []
        for d in group:
            if key == "lock":
                out.append(Action("lock", d["name"]))
            elif d["kind"] == "flatpak":
                opts = dict(remote=d["remote"], name=d["title"]) if key == "install" else dict(delete_data=False)
                out.append(Action("flatpak-install" if key == "install" else "flatpak-uninstall", d["name"],
                                  installation=d["installation"] or "system", **opts))
            else:
                out.append(Action(key, self._mark_target(d), package=d["name"],
                                  **(dict(edition=d["edition"]) if d.get("alias") else {})))
        return out

    def mark_action(self, key):
        """What was pressed on the line over the list."""
        if key == "all":
            self.mark_all()
        elif key == "none":
            self.unmark_all()
        elif self._thinking:
            return
        elif key == "install":
            self._install_ticked()
        elif key == "remove":
            self._remove_ticked()
        else:  # the others only prepare a change in the bar at the bottom
            to_install, have, lockable, _kept = self._ticked_groups()
            kind = key.removeprefix("bar_")
            group = dict(install=to_install, remove=have, lock=lockable)[kind]
            with self.ctx.queue.batch():
                for a in self._mark_actions(kind, group):
                    self.ctx.queue.add(a)
            self.unmark_all()

    def set_thinking(self, on, _text=""):
        """The solver is asked what they do (pages/donow.py): the button says so, and pressing it does nothing."""
        self._thinking = bool(on)
        self._show_marking()

    def _install_ticked(self):
        """The ticked ones that are not installed, at once: one window with everything, one question."""
        group = self._ticked_groups()[0]
        asked = self._asked(group)
        if not group:
            return
        if any(d["kind"] == "flatpak" for d in group):  # for whom: where its remote is
            def known(remotes, _err):
                if not self._still("install", asked):
                    return
                where = {}
                for r in remotes or []:
                    where.setdefault(r["name"], set()).add(r["installation"])
                for d in group:
                    if d["kind"] == "flatpak" and where.get(d["remote"]) == {"user"}:
                        d["installation"] = "user"
                self._ask_install_ticked(group, asked)
            donow.look_first(self.ctx, self, flatpak.remotes, known)
            return
        self._ask_install_ticked(group, asked)

    def _asked(self, group):
        """The ticks of these, as they are now."""
        return {k: d for k, d in self.marks.items() if any(d is x for x in group)}

    def _still(self, key, asked):
        """Whether the window about these ticks (key: "install", "remove") is still for now when its figures come. It is
        not when you have gone to another page; and when you have ticked or unticked meanwhile, it is about what is
        ticked now: it is worked out again."""
        if not self.isVisible():
            return False
        now = self._asked(self._ticked_groups()[0 if key == "install" else 1])
        if list(now) == list(asked) and all(now[k] is asked[k] for k in now):
            return True
        QTimer.singleShot(0, lambda: self.mark_action(key))
        return False

    def _ask_install_ticked(self, group, asked):
        actions = self._mark_actions("install", group)
        one = donow.full_name(group[0]["title"], group[0]["name"]) if len(group) == 1 else None
        donow.install(self.ctx, self, actions, one,
                      group[0]["source"] if len(group) == 1 else "", app=group[0]["app"], several=group,
                      then=lambda: self._drop_marks(list(asked), asked), still=lambda: self._still("install", asked))

    def _remove_ticked(self):
        """The ticked ones that you have, at once, after a window that says all that goes with them."""
        _new, group, _lock, kept = self._ticked_groups()
        asked = self._asked(group)
        if not group:
            return

        def then():
            self._drop_marks(list(asked), asked)
        if len(group) == 1 and group[0]["kind"] == "flatpak":
            d = group[0]
            donow.uninstall_flatpak(self.ctx, self, d["name"], donow.full_name(d["title"], d["name"]),
                                    d["installation"], False, then)
            return
        actions = self._mark_actions("remove", group)
        for a in actions:
            if a.kind == "remove":
                a.opts["clean_deps"] = True
        donow.remove_several(self.ctx, self, actions, group, [d["title"] for d in kept], then,
                             still=lambda: self._still("remove", asked))

    # ------------------------------------------------------------ the card
    def _clicked(self, item):
        """A click on a link row ("Also online…", "and N more…"). The second click of a double click does nothing
        more."""
        self._hurry_card()
        key = item.data(ROW_ROLE) if item is not None else None
        last, at = self._last_click
        if key is not None and key == last and time.monotonic() - at < QApplication.doubleClickInterval() / 1000:
            return
        self._follow(item)

    def _activated(self, item):
        """Enter on a row. A click activates it too (the second click of a double click, or Plasma's single click
        setting): that click already followed it."""
        key = item.data(ROW_ROLE) if item is not None else None
        last, at = self._last_click
        if key is not None and key == last and time.monotonic() - at < QApplication.doubleClickInterval() / 1000:
            return
        self._follow(item)

    def _follow(self, item):
        key = item.data(ROW_ROLE) if item is not None else None
        e = self.row(key) if item is not None else None
        if not e:
            return
        if e["t"] == ONLINE:
            self.search_online()
        elif e["t"] == LINK and e.get("go"):
            e["go"]()
        # when it is done: a window it opened may have stayed open longer than a double click
        self._last_click = (key, time.monotonic())

    # ------------------------------------------------------------ the menu of a row (the right button, the menu key)
    def row_menu(self, pos=None):
        """The right button on a row (pos: where, in the list's viewport) or the menu key on the row chosen (None):
        the row is chosen, its card shows at once (not after the usual pause), and a menu offers the buttons of the
        card, with their words and tooltips (contextmenu.from_buttons: never the green ones). Choosing one presses
        that button: it prepares the change, or asks first, as on the card."""
        if QApplication.activePopupWidget() is not None:
            return  # a menu is open already (the menu key may come as a key and as a context menu event)
        lst = self.list
        it = lst.itemAt(pos) if pos is not None else lst.currentItem()
        e = self.row(it.data(ROW_ROLE)) if it is not None else None
        if not e or e["t"] not in (APP, PKG):
            return
        if lst.currentItem() is not it:
            lst.setCurrentItem(it)
        self._card_timer.stop()
        self._show_current()
        at = pos if pos is not None else lst.visualItemRect(it).bottomLeft() + QPoint(40, -6)
        QTimer.singleShot(30, lambda k=self._key(e), p=at: self._open_row_menu(k, p, 0))

    def _open_row_menu(self, key, at, tries):
        e = self._current_entry()
        if e is None or self._key(e) != key or not self.isVisible():
            return  # another row was chosen meanwhile, or the page left
        # "Open VLC" comes when zypper says which command opens it (finished.openable, in a thread): a moment more
        a = e["a"] if e["t"] == APP else None
        waiting = (a is not None and a["kind"] == "rpm" and self.local and self._installed_app(a)
                   and a["package"] not in self._open_words)
        buttons = self.card.offered()
        if waiting and tries < 25:
            QTimer.singleShot(40, lambda: self._open_row_menu(key, at, tries + 1))
            return
        menu = contextmenu.from_buttons(self, buttons, hidden=True)
        contextmenu.show(menu, self.list.viewport(), at)

    def _card_of_disabled(self, d):
        """The card of a package of a disabled repository: zypper knows nothing of it, so what it says comes from the
        list, and the button enables the repository first."""
        r, name = self.list_repo, d["name"]
        self.card.set_custom(_("Enable {repo}").format(repo=r["name"]),
                             lambda: self.ctx.queue.add(Action("repo-modify", r["alias"], enabled=True)),
                             _("Prepares enabling “{name}”: zypper looks for programs and updates there again.").format(
                                 name=r["name"]), queue=True)
        self.card.b_more.hide()
        self.card.prep_line.setText(_("It is in {repo}, which is disabled. To install it from there, enable the "
                                      "repository first.").format(repo=r["name"]))
        self.card.prep_line.show()

    def _show_current(self, force=False):
        self.card.btn_box.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, False)
        e = self._current_entry()
        if e is None or e["t"] not in (APP, PKG):
            return
        key = self._key(e)
        obj = e["a"] if e["t"] == APP else e["d"]
        if key == self._shown_key and not force:
            if obj is not self._shown_obj:
                self._shown_obj = obj
                if e["t"] == PKG and self.card.current and self.card.current["name"] == obj["name"]:
                    if bool(obj.get("installed")) != bool(self.card.current.get("installed")):
                        self.card.show_package(obj)  # installed or removed meanwhile: its files, its changes
                    else:
                        self.card.refine(obj)  # the same package, from a newer search: no need to ask zypper again
                elif e["t"] == APP and obj["kind"] == "rpm":
                    cur = self.card.current
                    if self.card.mode != "package" or not cur or bool(cur.get("installed")) != \
                            self._installed_app(obj):
                        self._show_app(obj)
                    else:
                        self.card.entry = obj
                        self.card.refresh()
                elif e["t"] == APP:
                    self._show_app(obj)  # a Flatpak app, an AppImage, a web app: read again
            return
        if key != self._shown_key:
            self.card_scroll.verticalScrollBar().setValue(0)  # another program: its card from the top
        self._shown_key, self._shown_obj = key, obj
        if e["t"] == PKG:
            if self.list_key == "repo" and not (self.list_repo["enabled"] and obj.get("installed")):
                # what that repository has, which may not be what zypper would choose
                r = self.list_repo
                self.card.show_package(obj, overrides=dict(
                    here=obj["best"]["edition"], alias=r["alias"] if r["enabled"] else "",
                    reader=lambda name, _kind: repocontents.info(r, name), **{"from": r["name"]}))
                if not r["enabled"]:
                    self._card_of_disabled(obj)
            else:
                self.card.show_package(e["d"])
        else:
            self._show_app(e["a"])

    def _show_app(self, a):
        k = a["kind"]
        if k == "rpm":
            self.card.show_package(self._pkg_dict(a), entry=a)
            self.card.set_mode_buttons(self._rpm_buttons(a))
        elif k == "flatpak":
            self._show_flatpak(a)
        elif k in ("appimage", "webapp"):
            self._via_apps(a)

    def _pkg_dict(self, a):
        """The package of a program as backend.search gives it: the search's when it has it, else what is known."""
        d = self._by_name.get(a["package"])
        if d is not None:
            return d
        inst = None
        if self._installed_app(a) and not a.get("catalogue"):
            inst = dict(edition=a.get("version") or "", arch="", repo=a.get("origin_name") or "", status="installed")
        return dict(name=a["package"], kind="package", summary=a.get("summary") or "", status="", versions=[],
                    installed=inst, best=None, updatable=False)

    def ask_versions(self, name):
        """The versions of a package shown without a search (its card's Versions tab asks for them)."""
        run_async(backend.search_exact, [name], on_done=lambda res, err, n=name: self._versions_loaded(n, res))

    def _versions_loaded(self, name, res):
        d = next((x for x in res or () if x["name"] == name and x["kind"] == "package"), None)
        if d is not None and self.card.current and self.card.current["name"] == name:
            self._by_name.setdefault(name, d)
            self.card.refine(d)

    def is_protected(self, a):
        return bool(a) and protect.is_protected(self.ctx.settings, a["kind"], a["package"])

    @staticmethod
    def _named(named, plain, name, **kw):
        """A label with the program's name when it is short ('Open VLC'), else without it ('Open it'): the name is
        right above, in the card's title."""
        return named.format(name=amp(name), **kw) if len(name) <= NAME_FITS else plain.format(**kw)

    @staticmethod
    def _btn(obj, text, icon_name, slot, tip, prepares=False):
        b = button(text, icon_name, slot)
        b.setObjectName(obj)  # tests find a button by this name, whatever its label says
        b.setToolTip(tip)
        b.setProperty("prepares", prepares)
        b.setAutoDefault(False)
        return b

    def _after_action(self):
        """After a button of the card that may have changed something at once (protect, a menu entry…)."""
        QTimer.singleShot(0, lambda: (self.list.viewport().update(), self._show_current(force=True)))

    def _protect_button(self, a):
        """Protect or stop protecting: the button of the Applications page, which asks first."""
        guarded = self.is_protected(a)
        b = self._apps_page()._protect_btn(a, guarded)
        b.setText(self._named(_("Stop protecting {name}"), _("Stop protecting it"), a["name"]) if guarded else
                  self._named(_("Protect {name}…"), _("Protect it…"), a["name"]))  # (the names as on this card)
        b.clicked.connect(self._after_action)
        return b

    def _open_button(self, a, words):
        b = self._btn("prog_open", self._named(_("Open {name}"), _("Open it"), a["name"]), "media-playback-start",
                      lambda: self._start(words),
                      _("Starts {name} now, as its menu entry does ({command}).").format(
                          name=a["name"], command=" ".join(words)))
        return b

    @staticmethod
    def _start(words):
        if words:
            QProcess.startDetached(words[0], words[1:])

    def _rpm_buttons(self, a):
        """The buttons of a program after those of its package: Open, the new version from the web, Protect."""
        btns = []
        installed = self._installed_app(a)
        name = a["name"]
        if self.local and installed:
            words = self._open_words.get(a["package"])
            if words is None:
                run_async(finished.openable, [a["package"]],
                          on_done=lambda res, err, p=a["package"]: self._openable(p, res))
            elif words:
                btns.append(self._open_button(a, words))
        if self.local and a.get("origin") == "web":
            new = self._app_update(a)
            if new and new != "?":
                btns.append(self._btn(
                    "prog_get_new", self._named(_("Get {name} {version}…"), _("Get the new version…"), name,
                                                version=new),
                    "download", lambda _c=False, p=a["package"]: self.ctx.pages["websources"].get_new_versions([p]),
                    _("Downloads {name} {version} from {site} and checks it, then prepares it in the bar at the bottom "
                      "(the checks may ask questions).").format(name=name, version=new, site=a["origin_name"] or "?"),
                    prepares=True))
            btns.append(self._btn("prog_websources", _("Open Programs from the web"), "internet-web-browser",
                                  lambda: self.ctx.go("websources"),
                                  _("Go to Programs from the web, where Zypp Desk looks for new versions of the programs from "
                                    "the web.")))
        if installed and not a.get("catalogue"):
            btns.append(self._protect_button(a))
        return btns

    def _openable(self, package, res):
        words = []
        for o in res or ():
            if o.get("package") == package:
                words = o.get("words") or []
                break
        self._open_words[package] = words
        e = self._current_entry()
        if words and e and e["t"] == APP and e["a"].get("package") == package and self.card.mode == "package":
            self.card.set_mode_buttons(self._rpm_buttons(e["a"]))

    # ------------------------------------------------------------ a Flatpak app
    def _show_flatpak(self, a, details=None):
        app = a["package"]
        inst = self._installed_app(a)
        installation = a.get("installation") or "system"
        remote = a.get("origin_name") or a.get("remote") or ""
        e = html.escape
        tabs = []
        if details:
            f = details.get("fields") or {}
            rows = []
            for key, label in INFO_ROWS:
                val = f.get(key)
                if not val:
                    continue
                if key in ("Installed Size", "Download Size"):
                    val = nice_size(val)
                elif key == "Installation":
                    val = installation_label(val)
                elif key == "Runtime":
                    val = val.split("/")[0] + " " + val.rsplit("/", 1)[-1]
                elif key == "Date":
                    val = val.split(" ")[0]
                rows.append((label, e(val)))
            body = table(rows)
            if details.get("eol"):
                msg, rebase = details["eol"]
                body = (f"<p style='background:rgba(246,116,0,0.15); border-left:4px solid {ORANGE}; padding:6px'>"
                        f"<b>{e(_('This app is no longer maintained.'))}</b> "
                        + e(_("It gets no more updates, not even for security problems. Look for another app that "
                              "does the same.")) + (f"<br><i>{e(msg)}</i>" if msg else "")
                        + (f"<br>{e(_('It was replaced by {app}.').format(app=rebase))}" if rebase else "") + "</p>"
                        + body)
            if details.get("perms"):
                said = "".join(f"<tr><td style='color:{ORANGE if way else GREEN};padding-right:8px'>●</td><td>{e(text)}</td></tr>"
                               for way, text in flatpakperms.explain(details["perms"]))
                tabs.append((_("Permissions"), f"<p>{e(_('What this app may use outside its sandbox.'))}</p>"
                             + (f"<table cellspacing='4'>{said}</table>"
                                f"<p style='color:{GREY}'>{e(_('The same, in the words of Flatpak:'))}</p>" if said else "")
                             + f"<pre>{e(details['perms'])}</pre>"))
        else:
            rows = [(_("Comes from"), e(_("Flatpak, from the remote {remote}").format(remote=remote))),
                    (_("App ID"), e(app))]
            if inst:
                rows.append((_("Installation"), e(installation_label(installation))))
            version = a.get("version") or a.get("release") or ""
            if version:
                rows.append((_("Version"), e(version)))
            body = table(rows)
            if inst:
                body += f"<p><i>{e(_('Loading…'))}</i></p>"
        if inst and self._fp_update(a):
            body += f"<p><b style='color:{GREEN}'>{e(_('An update is waiting.'))}</b></p>"
        body += ABOUT + f"<p style='color:{GREY}'>{e(_('Flatpak apps run isolated from the system and bring what they need with them; they take more space and are updated apart from zypper.'))}</p>"
        title = a["name"]
        summary = a.get("summary") or ""
        self.card.show_other(a, title, summary, self._apps_page().app_icon(a), body, tabs, self._flatpak_buttons(a),
                             media_app=a)
        if inst and details is None:
            run_async(flatpak.details, app, installation,
                      on_done=lambda res, err, x=a: self._flatpak_details(x, res, err))

    def _flatpak_details(self, a, res, err):
        if err or not res or self.card.entry is not a:
            return
        self._show_flatpak(a, details=res)

    def _flatpak_buttons(self, a):
        app, name = a["package"], a["name"]
        inst = self._installed_app(a)
        installation = flatpak_installation(a.get("installation")) if inst else None
        state = self.ctx.queue.flatpak_state(app, installation)
        if state == "flatpak-update" and not (inst and self._fp_update(a)):
            state = None
        btns = []
        ap = self._apps_page()
        if state:
            btns.append(self._btn("prog_keep", _("Leave as it is"), "edit-undo",
                                  lambda: (ap._drop(a), self._after_action()),
                                  _("Takes the change of {name} out of the prepared changes: nothing will be done to "
                                    "it.").format(name=name), prepares=True))
        elif inst:
            un = self._btn("prog_fp_uninstall", self._named(_("Uninstall {name}"), _("Uninstall it"), name),
                           "edit-delete", None,
                           _("Uninstalls {name} ({command}), after asking; the menu says whether its data in your "
                             "home folder goes too.").format(
                               name=name, command=f"flatpak uninstall --{installation} {app}"))
            m = QMenu(un)
            for text, data in ((_("Uninstall it, keep its data…"), False),
                               (_("Uninstall it and delete its data…"), True)):
                m.addAction(text, lambda d=data: donow.uninstall_flatpak(
                    self.ctx, self, app, donow.full_name(name, app), installation, d))
            un.setMenu(m)
            un.setProperty("asks", True)
            if self.is_protected(a):
                un.setEnabled(False)
                un.setToolTip(_("It is protected: stop protecting it first."))
            btns.append(un)
            if self._fp_update(a):
                btns.append(self._btn(
                    "prog_fp_update", dots(self._named(_("Update {name}"), _("Update it"), name)),
                    "system-software-update",
                    lambda: self.ctx.pages["updates"].update_flatpak(app, name, installation, parent=self),
                    _("Updates {name} ({command}), after asking.").format(
                        name=name, command=f"flatpak update --{installation} {app}")))
                btns[-1].setProperty("asks", True)
        else:
            remote = a.get("remote") or a.get("origin_name") or "flathub"
            b = self._btn("prog_fp_install", self._named(_("Install {name}"), _("Install it"), name), "list-add",
                          None, _("Installs {name} ({command}), after asking; the menu says for whom.").format(
                              name=name, command=f"flatpak install {remote} {app}"))
            m = QMenu(b)
            for inst_key in a.get("installations") or ("system", "user"):  # (only where its remote is)
                m.addAction(dots(installation_label(inst_key)), lambda k=inst_key: donow.install(
                    self.ctx, self, [Action("flatpak-install", app, remote=remote, installation=k, name=name)], name,
                    a.get("origin_name") or remote))
            b.setMenu(m)
            b.setProperty("primary", True)
            b.setProperty("asks", True)
            btns.append(b)
        if inst and self.local:
            btns.append(self._open_button(a, ["flatpak", "run", app]))
        if inst:
            btns.append(self._protect_button(a))
            if self.local:
                btns.append(self._btn("prog_save_copy", self._named(_("Save a copy of {name}…"), _("Save a copy…"),
                                                                    name),
                                      "document-save", lambda: ap.save_bundle(a),
                                      _("Asks where, then writes the whole app to one .flatpak file at once (flatpak "
                                        "build-bundle), so that it can be installed again even if its remote drops "
                                        "it. It is not a prepared change.")))
            btns.append(self._btn("prog_show_flatpak", self._named(_("Show {name} in Flatpak"),
                                                                   _("Show it in Flatpak"), name),
                                  "flatpak-discover", lambda: ap._show_in_flatpak(a),
                                  _("Go to the Flatpak page with {name} selected: its size, runtime and "
                                    "permissions.").format(name=name)))
        return btns

    # ------------------------------------------------------------ an AppImage, a web app: the Applications page's card
    def _via_apps(self, a):
        """The Applications page draws its own card of an AppImage or a web app, with its buttons, on this one."""
        ap = self._apps_page()
        saved = ap.mine_details
        ap.mine_details = CardAdapter(self.card, a)
        try:
            (ap._show_appimage if a["kind"] == "appimage" else ap._show_webapp)(a)
        finally:
            ap.mine_details = saved
        for b in self.card._mode_btns:
            if isinstance(b, QPushButton):
                b.clicked.connect(self._after_action)
        self._card_sig = self._sig(a)

    def _sig(self, a):
        """What the card of an AppImage depends on in the Applications page (busy, what was found, protected)."""
        ap = self._apps_page()
        if a.get("kind") != "appimage":
            return (id(ap.webapps),)
        p = a.get("path")
        found = ap._ai_found.get(p) or {}
        return (ap._ai_busy.get(p), tuple(sorted((k, str(v)) for k, v in found.items())), ap._ai_errors.get(p),
                self.is_protected(a), id(ap.appimages))

    def _watch(self):
        ap = self._apps_page()
        if ap is None or not self.isVisible():
            return
        # "Prepare the -devel packages…" looks on the Packages page, which says "Looking…" on its own button: here too
        busy = bool(getattr(self.ctx.pages.get("packages"), "_extras_busy", False))
        if busy != (not self.b_more.isEnabled()):
            self.b_more.setEnabled(not busy)
            self.b_more.setText(_("Looking…") if busy else _("More"))
        if (id(ap.webapps), id(ap.appimages)) != self._seen_lists:
            self._fill()  # (keeps the selection; the card is drawn again from the new list below)
        e = self._current_entry()
        if e and e["t"] == APP and e["a"]["kind"] in ("appimage", "webapp") and self.card.mode != "package":
            if self._sig(e["a"]) != self._card_sig:
                self._shown_obj = e["a"]
                self._via_apps(e["a"])

    def add_appimage(self):
        ap = self._apps_page()
        if ap is not None:
            ap.add_appimage()  # (then the Applications page reads the AppImages again: this list follows)

    # ------------------------------------------------------------ More ▾
    def discover(self):
        ap = self._apps_page()
        self.ctx.go("apps")
        if ap is not None:
            ap.show_discover()

    def run_installer(self):
        self.ctx.go("scripts")
        self.ctx.pages["scripts"].install()

    def refresh_flatpak_catalogue(self):
        def done(_ok):
            self.catalogue = None  # read again at the next search
        self.ctx.run([Step("flatpak", ["update", "--appstream"])], _("Refresh the Flatpak catalogue"), on_done=done)

    # ------------------------------------------------------------ the prepared changes changed
    def _queue_changed(self):
        if self.isVisible():
            self._queue_timer.start(0)
        else:
            self._stale_states = True

    def _queue_redraw(self):
        self.list.viewport().update()
        self._respeak()
        if self.card.mode == "package":
            self.card.refresh()
        elif self.card.mode == "other" and self.card.entry is not None and self.card.entry.get("kind") == "flatpak":
            self.card.set_mode_buttons(self._flatpak_buttons(self.card.entry))
        self._show_marking()
