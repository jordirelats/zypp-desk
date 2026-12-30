# SPDX-License-Identifier: GPL-3.0-or-later
"""Sources (redesign 2.0): every place programs come from, in one list, and a card for the one chosen.

The list groups the repositories by kind (openSUSE, companies and projects, OBS projects, folders of this computer),
then the Flatpak remotes and the programs installed from files downloaded from the web; the pills of the header
show one kind at a time, the services, the disabled ones and those that do not answer. An orange band says which
signing keys belong to no source you have.

Nothing is copied from the pages of before: their questions and actions are called (Repositories, Signing keys,
Services, Programs from the web, Flatpak), and each of them stays a click away (the links under each card and the
⋯ menu). What only prepares a change goes to the bar of prepared changes at the bottom.

Light: the lists are read in reload() (zypper lr, services, flatpak remotes, web-sources.json), then, in parallel,
one search of the installed packages (the "Packages from here" of every repository at once), the signing keys and
the date of each repository's data. The addresses are asked whether they answer as Repositories does: all of them
the first time, afterwards only the new and changed ones, and all again with "Check the addresses"."""

from contextlib import contextmanager

from PySide6.QtCore import QPoint, Qt, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QApplication, QButtonGroup, QFrame, QHBoxLayout, QLabel, QMenu, QPushButton,
                               QScrollArea, QToolButton, QVBoxLayout, QWidget)

from .. import backend, contextmenu, flatpak, repocheck, repoprio, unanswered, websources, yumrepos
from .. import keys as keyring
from ..focuskeep import keep
from ..i18n import _, ngettext, pgettext
from ..question import ask_change
from ..runner import Step
from ..style import BLUE, GREEN, ORANGE, RED, as_icon, dot
from ..tasks import run_async
from ..ui import Card, PAGE_MARGINS, Page, RoomSplitter, button, icon, muted, see_through, stop_only_if_it_scrolls
from . import sources_data as sd
from .repos import Checker, check_with_address, checked_as, health_text
from .onlinepill import OnlinePill
from .programlist import over_titles, settling
from .sources_card import GREY, SourceCard
from .sources_list import ROW_ROLE, SourceList

UNCHECKED = "#c8cdd0"  # the dot of a source not checked yet (or that cannot be checked: a mirror list)
SETTLE_MS = 250  # the card waits until the selection settles (arrow keys run through many rows)
_MISSING = object()


@contextmanager
def borrowed(obj, **attrs):
    """Lend a page of before what one of its methods reads (the source chosen here, the lists read here) and give
    it back its own afterwards: its questions and actions are used as they are, not copied."""
    old = {k: obj.__dict__.get(k, _MISSING) for k in attrs}
    for k, v in attrs.items():
        setattr(obj, k, v)
    try:
        yield obj
    finally:
        for k, v in old.items():
            if v is _MISSING:
                try:
                    delattr(obj, k)
                except AttributeError:
                    pass
            else:
                setattr(obj, k, v)


class SourcesPage(Page):
    key = "sources"
    title = _("Sources")
    icon_name = "repository"
    FILTERS = ("all", "repos", "flatpak", "web", "services", "disabled", "failing")

    def __init__(self, ctx, parent=None):
        super().__init__(ctx, parent)
        self.repos, self.services, self.remotes, self.merged, self.web_sources = [], [], [], [], []
        self.local = {}  # package -> folder, of the packages installed from a folder of this computer
        self.installed = None  # {repository name: [(package, edition, arch)]}, once read
        self.versions = {}  # package -> installed edition
        self.keys = None  # keys.list_keys(), once read
        self.key_of, self.orphans = {}, []
        self.key_urls = {}  # alias -> where the repository says its signing key is (sources_data.key_addresses)
        self.refreshed = {}  # alias -> when zypper last refreshed it (backend.repo_refresh_times)
        self.refused = []  # the repositories whose signing key zypper refused (_look_refused)
        self.published = {}  # alias -> when its data was published (the copy zypper keeps)
        self.yum_missing = []
        self.health, self._health_as, self._in_flight = {}, {}, set()
        self._total = self._done = 0
        self.web_found = {}
        self.filter = "all"
        self._narrow = 0  # how much the header gives way (_fit_header)
        self.expanded = set()
        self.current = None
        self._rows_by_key = {}
        self._card_shown = None
        self._round = 0
        self._read = False
        self._web_hooked = False
        self.error = ""
        self.checker = Checker(self)
        self.checker.result.connect(self._checked)
        self._settle = QTimer(self)
        self._settle.setSingleShot(True)
        self._settle.setInterval(SETTLE_MS)
        self._settle.timeout.connect(self._show_card)
        self._refill = QTimer(self)  # the answers of the checks come one by one: the list is drawn once for many
        self._refill.setSingleShot(True)
        self._refill.setInterval(150)
        self._refill.timeout.connect(self._fill)
        self._make_header()
        self._make_body()
        # the card is made anew after each change, and "Check the addresses" greys while it checks
        keep(self, *self.header_actions(), then=self._keyboard_home)
        ctx.queue.changed.connect(self._queue_changed)

    # ================================================================ the pages of before
    def _page(self, key):
        return getattr(self.ctx, "pages", {}).get(key)

    def _rp(self):
        return self._page("repos")

    def _web_here(self):
        """Programs from the web are files of this computer: not shown when looking after another one."""
        return "websources" not in getattr(self.ctx, "unavailable", ()) and self._page("websources") is not None

    # ================================================================ header
    def _make_header(self):
        """The pills and buttons of the header, made once: they live as long as the page (the window takes them
        away and puts them back), without a parent until then. They are never shown while they have none."""
        from .frame import SECTION_STYLE
        self.group = QButtonGroup(self)
        self.group.setExclusive(True)
        self.pills = {}
        tips = {"all": _("The enabled sources, by kind; the longest groups show their first ones."),
                "repos": _("Every repository zypper has, enabled or not, by kind."),
                "flatpak": _("The places Flatpak apps come from."),
                "web": _("The programs you installed from a file downloaded from the web, and where Zypp Desk looks "
                         "for their new versions."),
                "services": _("Lists of repositories that their provider keeps up to date."),
                "disabled": _("The repositories, remotes and services that are switched off."),
                "failing": _("The repositories and remotes whose address did not answer.")}
        self._pill_tips = tips
        for key in self.FILTERS:
            b = QToolButton()
            b.setCheckable(True)
            b.setStyleSheet(SECTION_STYLE)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setToolTip(tips[key])
            b.clicked.connect(lambda _c=False, k=key: self.set_filter(k))
            self.group.addButton(b)
            self.pills[key] = b
        for key, color in (("disabled", GREY), ("failing", RED)):
            self.pills[key].setIcon(dot(color))
            self.pills[key].setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.pills["all"].setChecked(True)

        self.b_propose = button(_("Suggest an order…"), "view-sort-ascending", self.propose_order)
        self.b_propose.setToolTip(_("Proposes a priority for each kind of repository (codecs, openSUSE, companies, "
                                    "OBS projects, personal projects, local folders). A window shows it first; what "
                                    "you accept is prepared in the bar at the bottom."))
        self.b_check = button(_("Check the addresses"), "network-connect", self.check_all)
        self.b_check.setToolTip(_("Ask the address of every repository and Flatpak remote again whether it answers. "
                                  "It only reads: nothing changes."))
        self.b_add = QPushButton(icon("list-add"), _("Add a source…"))
        self.b_add.setToolTip(_("A repository by its address or found on line, a Flatpak remote, a program from the "
                                "web to follow, or a signing key."))
        menu = QMenu(self.b_add)
        menu.setToolTipsVisible(True)
        a = menu.addAction(icon("folder-cloud", "repository"), _("Add a repository…"), self.add_repo)
        a.setToolTip(_("Write the address of a repository (zypper addrepo). It is prepared in the bar at the bottom: "
                       "nothing changes until you confirm it."))
        self.a_remote = menu.addAction(icon("flatpak-discover", "application-vnd.flatpak.ref"),
                                       _("Add a Flatpak remote…"), self.add_remote)
        self.a_remote.setToolTip(_("A place Flatpak apps come from, by its name and address. A question comes first; "
                                   "then it is added at once."))
        self.a_follow = menu.addAction(icon("internet-web-browser"), _("Follow a program…"), lambda: self.web_follow(None))
        self.a_follow.setToolTip(_("Choose an installed program and say where it is published (GitHub, a fixed address "
                                   "or a download page). Nothing is downloaded or installed now."))
        a = menu.addAction(icon("security-high", "object-locked"), _("Import a signing key…"), self.import_key)
        a.setToolTip(_("Get a key from a web address, a file or its fingerprint and look at it first. Its import is "
                       "prepared in the bar at the bottom."))
        menu.aboutToShow.connect(self._update_add_menu)
        self.b_add.setMenu(menu)

        self.b_more = QToolButton()
        self.b_more.setIcon(icon("application-menu", "overflow-menu", "open-menu-symbolic"))
        self.b_more.setToolTip(_("Less common actions, and the full tables of before"))
        self.b_more.setAccessibleName(_("More"))
        self.b_more.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.b_more.setAutoRaise(False)
        more = QMenu(self.b_more)
        more.setToolTipsVisible(True)
        # in a narrow window, the two first buttons of the header are here (_fit_header)
        self.narrow_actions = []
        for b, slot in ((self.b_propose, self.propose_order), (self.b_check, self.check_all)):
            a = more.addAction(b.icon(), b.text(), slot)
            a.setToolTip(b.toolTip())
            a.setVisible(False)
            self.narrow_actions.append(a)
        self.narrow_actions.append(more.addSeparator())
        self.narrow_actions[-1].setVisible(False)
        a = more.addAction(icon("view-refresh"), _("Refresh all repositories"), self.refresh_all)
        a.setToolTip(_("Refresh the list of packages of every enabled repository now. It installs nothing.")
                     + "\nzypper -n -v refresh")
        a = more.addAction(icon("view-refresh"), _("Refresh the services"), self.refresh_services)
        a.setToolTip(_("Asks every service for its list of repositories again, now. It needs the administrator "
                       "password.") + "\nzypper -n -v refresh-services")
        a = more.addAction(icon("edit-clear"), _("Prepare the clean-up"), self.clean_cache)
        a.setToolTip(_("Prepares cleaning zypper's cache in the bar at the bottom: the downloaded packages and the "
                       "copies of the repositories' lists go, and nothing installed changes. It is done with the "
                       "other prepared changes, when you press “Do it now…”, which asks first.")
                     + "\nzypper -v -n clean --all")
        more.addSeparator()
        self.a_unused = more.addAction(icon("edit-delete"), _("Delete the unused keys…"), self.delete_unused_keys)
        self.a_unused.setToolTip(_("Keys no repository uses and that signed none of your packages. Asks first; their "
                                   "deletion is prepared in the bar at the bottom."))
        self.a_yum = more.addAction(icon("view-visible", "view-hidden"), _("Show the hidden repositories for Fedora"),
                                    self.show_hidden_yum)
        self.a_yum.setToolTip(_("The ones you put aside with “Do not add it”."))
        self.web_actions = [more.addSeparator()]
        a = more.addAction(icon("view-refresh"), _("Check all now"), self.web_check_all)
        a.setToolTip(_("Look again for new versions of every program you follow. Nothing is downloaded."))
        self.web_actions.append(a)
        a = more.addAction(icon("folder-open"), _("Change the folder…"), self.web_change_folder)
        a.setToolTip(_("Choose another folder for the new versions of the programs from the web."))
        self.web_actions.append(a)
        a = more.addAction(icon("edit-clear-history"), _("Tidy up old versions…"), self.web_tidy)
        a.setToolTip(_("Look in the folder for old versions of the programs and choose which files to move to the "
                       "trash, at once. The version you have installed always stays."))
        self.web_actions.append(a)
        more.addSeparator()
        self.page_actions = {}
        for key, tip in (("repos", _("The table of every repository: filter, sort, list or cards, every setting.")),
                         ("keys", _("Every signing key, by what uses it.")),
                         ("services", _("The table of the services.")),
                         ("websources", _("Every program from the web: what was found, the folder, old versions and "
                                          "bridge packages.")),
                         ("flatpak", _("Flatpak: installed apps, search and remotes."))):
            a = more.addAction("", lambda k=key: self._open_page(k))
            a.setToolTip(tip)
            self.page_actions[key] = a
        more.aboutToShow.connect(self._update_more_menu)
        self.b_more.setMenu(more)
        self._pill_texts()

    def header_filters(self):
        # (the one of the internet always shows, so it goes before the ones that come when they have something)
        return [self.pills[k] for k in self.FILTERS[:2]] + [self.online.button] + [self.pills[k] for k in self.FILTERS[2:]]

    def header_actions(self):
        return [self.b_propose, self.b_check, self.b_add, self.b_more]

    def _update_add_menu(self):
        self.a_remote.setVisible(flatpak.available() and self._page("flatpak") is not None)
        self.a_follow.setVisible(self._web_here())

    def _update_more_menu(self):
        self.narrow_actions[1].setEnabled(self.b_check.isEnabled())  # not while they are being checked
        kp = self._page("keys")
        n = len(self._unused_keys())
        self.a_unused.setText(ngettext("Delete the unused key…", "Delete the {n} unused keys…", n).format(n=n)
                              if n else _("Delete the unused keys…"))
        self.a_unused.setEnabled(bool(n) and kp is not None)
        rp = self._rp()
        self.a_yum.setEnabled(bool(self.ctx.settings.get("yum_dismissed", [])) and rp is not None)
        for a in self.web_actions:
            a.setVisible(self._web_here())
        for key, a in self.page_actions.items():
            page = self._page(key)
            a.setText((page.title + " ›") if page is not None else key)
            a.setVisible(page is not None and key not in getattr(self.ctx, "unavailable", ()))

    # ------------------------------------------------------------ pills
    def web_names(self):
        if not self._web_here():
            return []
        return sorted(set(self.local) | {s["package"] for s in self.web_sources}, key=str.lower)

    def _disabled(self):
        return ([r for r in self.repos if not r["enabled"]],
                [m for m in self.merged if not any(x.get("enabled") for x in m["installations"])],
                [s for s in self.services if not s["enabled"]])

    def _failing(self):
        repos = [r for r in self.repos if self.health.get("zypper:" + r["alias"], {}).get("state") == "fail"]
        remotes = [m for m in self.merged if (self.remote_health(m) or {}).get("state") == "fail"]
        return repos, remotes

    def connection(self):
        """What the failing addresses say about the connection (repocheck.connection): "offline" when none
        answered at all, "own" when none of openSUSE's did, "" when the failing ones can be dealt with."""
        checks = [(r, self.health.get("zypper:" + r["alias"])) for r in self.repos]
        checks += [(rm, self.health.get(sd.remote_check_key(rm))) for rm in self.remotes]
        return repocheck.connection(checks, own=lambda r: "alias" in r and sd.group_of(r) == "opensuse")

    def _counts(self):
        dr, dm, ds = self._disabled()
        fr, fm = self._failing()
        return {"all": None, "repos": len(self.repos), "flatpak": len(self.merged), "web": len(self.web_names()),
                "services": len(self.services), "disabled": len(dr) + len(dm) + len(ds), "failing": len(fr) + len(fm)}

    def _pill_words(self, narrow):
        """The words of each pill. narrow (_fit_header): 2, the programs from the web as in Programs, "From the web";
        3, without how many there are (the tooltip says it)."""
        n = self._counts()
        words = {"all": _("All"), "repos": _("Repositories ({n})"), "flatpak": _("Flatpak ({n})"),
                 "web": _("Programs from the web ({n})"), "services": _("Services ({n})"),
                 "disabled": _("Disabled ({n})"), "failing": _("Not answering ({n})")}
        if narrow >= 2:
            words["web"] = _("From the web") + " ({n})"
        if narrow >= 3:
            words = {k: w.replace("({n})", "").rstrip() for k, w in words.items()}
        return {k: w.format(n=n[k]) for k, w in words.items()}

    def _settled(self, key):
        """Whether it is known already if this pill has something to show. The pills at its right wait for it: a
        pill is only ever added after the ones in sight, and none of them moves when an answer arrives."""
        if key == "web":  # the packages installed from a folder are read after the lists
            return self._read and (self.installed is not None or bool(self.web_sources) or not self._web_here())
        return self._read

    def _fit_header(self, relax=True):
        """The pills in one line, beside the buttons: when the window is narrow, first "Suggest an order…" and
        "Check the addresses" go into the menu of "More", then the pills say less. The room is worked out with the
        pills that may still come (the one of what does not answer, and the ones not settled yet), and the pill
        whose number grows as answers arrive (the programs from the web) is as wide as with a number of two digits
        when there is room for that: nothing moves when the numbers arrive. relax: the window changed its width,
        or the page is shown again (only then do the pills say more than they did)."""
        host = self.pills["all"].parentWidget()
        if host is None or host.parentWidget() is None:
            return  # another page has the header
        header = host.parentWidget()
        m = header.layout().contentsMargins()
        room = header.width() - m.left() - m.right() - header.layout().spacing()
        actions = self.header_actions()
        counts = self._counts()
        shown = [k for k in self.FILTERS if k in ("all", "repos", "failing") or counts[k] or self.filter == k
                 or (self._read and not self._settled(k))]

        def wide(k, text):
            b = self.pills[k]
            b.ensurePolished()
            fm = b.fontMetrics()
            return b.sizeHint().width() - fm.horizontalAdvance(b.text()) + fm.horizontalAdvance(text)

        online = self.online.button
        for narrow in range(0 if relax else self._narrow, 5):
            words = self._pill_words(narrow)
            # the last thing to give way: the pill of the internet shows only its globe (its name is in the tooltip)
            online.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly if narrow == 4
                                      else Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
            width = sum(wide(k, words[k]) + 6 for k in shown) + online.sizeHint().width() + 6
            for b in actions[2 if narrow else 0:]:
                b.ensurePolished()
                width += b.sizeHint().width() + 6
            if width <= room:
                break
        if narrow != self._narrow:
            self._narrow = narrow
            for b in actions[:2]:
                b.setVisible(not narrow)
            for a in self.narrow_actions:
                a.setVisible(bool(narrow))
        for k, b in self.pills.items():
            need = wide(k, words[k])
            if k == "web" and counts[k] < 10:
                more = wide(k, words[k].replace(f"({counts[k]})", "(88)"))
                need = more if width + more - need <= room else need
            if b.text() != words[k]:
                b.setText(words[k])
            if b.minimumWidth() != need:
                b.setMinimumWidth(need)
            tip = self._pill_tips[k] + ("\n" + self._pill_words(0)[k] if narrow >= 2 and k != "all" else "")
            if b.toolTip() != tip:
                b.setToolTip(tip)

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        QTimer.singleShot(0, self, self._fit_header)  # once the header has its new width

    def _pill_texts(self, relax=False):
        n = self._counts()
        for k, w in self._pill_words(self._narrow).items():
            self.pills[k].setText(w)
        ahead = True  # every pill at its left is settled
        for key in ("flatpak", "web", "services", "disabled", "failing"):
            want = (bool(n[key]) and ahead) or self.filter == key
            ahead = ahead and self._settled(key)
            b = self.pills[key]
            # a header widget without a parent would open as a window: only hidden then; activated() shows it
            if b.parentWidget() is not None or not want:
                b.setVisible(want)
        if not n[self.filter] and self.filter not in ("all", "repos") and self._read:
            if self.online.on:  # (the list is under the search on line, which stays)
                self.filter = "all"
                self._fill()
            else:
                self.set_filter("all")
        self._fit_header(relax)

    def online_term(self):
        return ""

    def _online_left(self):
        self.pills[self.filter].setChecked(True)

    def set_filter(self, key):
        if key not in self.pills:
            return
        self.online.leave()
        self.filter = key
        self.pills[key].setChecked(True)
        self._fill()

    def activated(self):
        if not self._web_hooked:
            wp = self._page("websources")
            if wp is not None and hasattr(wp, "sources_changed"):
                wp.sources_changed.connect(self._web_changed)
                self._web_hooked = True
        super().activated()
        self._pill_texts(relax=True)  # the pills have a parent now: the ones with something to show are shown
        if self._read and unanswered.key_refused([x for r in self.repos for x in (r["name"], r["alias"])]):
            self._refill.start()  # zypper may have refused a key while another page was shown

    # ================================================================ body
    def _make_body(self):
        lay = QVBoxLayout(self)
        lay.setContentsMargins(*PAGE_MARGINS)
        lay.setSpacing(8)
        # the bands go under the list: none of them moves the list or the card when it arrives
        self.keys_band = self._band("keys", ORANGE, "dialog-warning", _("Look at them…"), self.look_at_orphans,
                                    _("Shows these keys and what deleting them means. Their deletion is only "
                                      "prepared, after a question."))
        self.fail_band = self._band("fail", RED, "network-disconnect|dialog-warning", "", self.deal_with_failing,
                                    _("Disable them or remove them, after a question. It is prepared in the bar at "
                                      "the bottom."))
        self.trust_band = self._band("trust", RED, "security-low|dialog-warning", _("Look at the key…"),
                                     self.look_at_key, "")
        self.yum_band = self._band("yum", BLUE, "fedora|dialog-information", "",
                                   lambda: self.open_repos(None),
                                   _("Repositories shows each one with its key, and adds it to zypper after a "
                                     "question."))

        split = RoomSplitter(Qt.Orientation.Horizontal, self)
        split.setChildrenCollapsible(False)
        left = Card(None, split)
        left.lay.setContentsMargins(1, 1, 1, 6)
        left.lay.setSpacing(4)
        self.empty = muted(_("Reading the sources…"), left)
        self.empty.setContentsMargins(14, 10, 14, 0)
        left.lay.addWidget(self.empty)
        self.list = SourceList(left)
        self.list.setAccessibleName(_("Sources"))
        over_titles(self.list)
        self.list.currentItemChanged.connect(self._row_changed)
        self.list.header_clicked.connect(self._toggle_group)
        self.list.menu_requested.connect(self.row_menu)
        left.lay.addWidget(self.list, 1)
        self.status = QLabel("", left)
        self.status.setContentsMargins(14, 0, 14, 0)
        self.status.setStyleSheet("color: palette(placeholder-text);")
        left.lay.addWidget(self.status)
        right = Card(None, split)
        right.lay.setContentsMargins(14, 12, 14, 12)
        scroll = QScrollArea(right)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.card = SourceCard(self)
        scroll.setWidget(self.card)
        see_through(scroll)
        scroll.setAccessibleName(_("Information"))
        stop_only_if_it_scrolls(scroll)
        right.lay.addWidget(scroll, 1)
        split.addWidget(left)
        split.addWidget(right)
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 2)
        left.setMinimumWidth(330)
        right.setMinimumWidth(396)  # (with the margins of every page: its tabs keep their room at 940 px, in Spanish)
        body = QWidget(self)  # the list, the card and the bands: the search on line takes the place of all of them
        bl = QVBoxLayout(body)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.setSpacing(8)
        bl.addWidget(split, 1)
        for band in (self.fail_band, self.trust_band, self.keys_band, self.yum_band):
            bl.addWidget(band)
        self.online = OnlinePill(self, body, self._online_left)
        self.group.addButton(self.online.button)
        lay.addWidget(self.online.stack, 1)

    def _band(self, name, color, icon_name, text, slot, tip):
        f = QFrame(self)
        f.setObjectName("srcband_" + name)
        color = as_icon(color)
        c = QColor(color)
        rgb = f"{c.red()}, {c.green()}, {c.blue()}"
        f.setStyleSheet(f"QFrame#srcband_{name} {{ background: rgba({rgb}, 0.09); border: 1px solid rgba({rgb}, 0.35);"
                        f" border-left: 4px solid {color}; border-radius: 6px; }}")
        h = QHBoxLayout(f)
        h.setContentsMargins(12, 7, 12, 7)
        h.setSpacing(12)
        pic = QLabel(f)
        pic.setPixmap(icon(*icon_name.split("|")).pixmap(22, 22))
        h.addWidget(pic, 0, Qt.AlignmentFlag.AlignVCenter)
        v = QVBoxLayout()
        v.setSpacing(1)
        f.title = QLabel(f)
        f.title.setTextFormat(Qt.TextFormat.PlainText)
        f.title.setWordWrap(True)
        ft = f.title.font()
        ft.setBold(True)
        f.title.setFont(ft)
        f.text = QLabel(f)
        f.text.setTextFormat(Qt.TextFormat.PlainText)  # names from keys and .repo files
        f.text.setWordWrap(True)
        v.addWidget(f.title)
        v.addWidget(f.text)
        h.addLayout(v, 1)
        f.button = button(text, None, slot, parent=f)
        f.button.setToolTip(tip)
        h.addWidget(f.button, 0, Qt.AlignmentFlag.AlignVCenter)
        f.hide()
        return f

    def _show_bands(self):
        prepared = {fpr for fpr in (k.get("fpr") for k in self.orphans) if self.ctx.queue.key_state(fpr)}
        left = [k for k in self.orphans if k.get("fpr") not in prepared]
        if left:
            self.keys_band.title.setText(ngettext("{n} key belongs to no source you have",
                                                  "{n} keys belong to no source you have", len(left)).format(n=len(left)))
            self.keys_band.button.setText(ngettext("Look at it…", "Look at them…", len(left)))
            self.keys_band.text.setText(", ".join(sd.short_key_name(k) for k in left))
        self.keys_band.setVisible(bool(left))
        fr = [r for r in self._failing()[0] if r["enabled"]]
        if fr and self._done >= self._total:
            listed = ", ".join(f"{sd.title_of(r)} ({health_text(self.health['zypper:' + r['alias']])})" for r in fr)
            conn = self.connection()
            offered = [r for r in fr if sd.group_of(r) != "opensuse"]  # what Repositories' question offers
            if conn == "offline":
                # nothing answered: the repositories are not to blame, and nothing is offered to disable or remove
                self.fail_band.title.setText(_("This computer seems to have no connection"))
                self.fail_band.text.setText(_("No repository answered, not even openSUSE's: the problem is the "
                                              "connection, not the repositories. Do not disable or remove them; "
                                              "when there is a connection, “{check}” asks them again.").format(
                    check=self.b_check.text()))
            elif conn == "own":
                self.fail_band.title.setText(_("openSUSE's repositories do not answer"))
                self.fail_band.text.setText(_("Maybe this computer has no connection, or openSUSE's servers do not "
                                              "answer just now. They are the base of the system: do not disable or "
                                              "remove them; “{check}” asks them again later.").format(
                    check=self.b_check.text()) + "\n" + listed)
            else:
                self.fail_band.title.setText(ngettext("{n} enabled repository does not answer",
                                                      "{n} enabled repositories do not answer", len(fr)).format(
                    n=len(fr)))
                if len(offered) < len(fr):
                    listed += "\n" + _("openSUSE's own are not offered to disable or remove: they are the base of "
                                       "the system.")
                self.fail_band.text.setText(listed)
                self.fail_band.button.setText(ngettext("Disable or remove the one that fails…",
                                                       "Disable or remove the {n} that fail…", len(offered)).format(
                    n=len(offered)))
            self.fail_band.button.setVisible(not conn and bool(offered))
        self.fail_band.setVisible(bool(fr) and self._done >= self._total)
        # the repositories whose signing key zypper refused, and whose key is not being imported yet
        waiting = {a.opts.get("for_repo") for a in self.ctx.queue.of("key-import")}
        rk = [r for r in self.refused if r["alias"] not in waiting]
        if rk:
            self.trust_band.title.setText(unanswered.not_trusted([sd.title_of(r) for r in rk]).rstrip("."))
            self.trust_band.text.setText(_("The key has changed, or this computer does not have it: it is not the "
                                           "connection. Until its key is imported, the whole computer cannot be "
                                           "updated."))
            self.trust_band.button.setText(_("Look at the key…") if len(rk) == 1 else
                                           _("Look at the key of {name}…").format(name=sd.title_of(rk[0])))
            self.trust_band.button.setToolTip(
                _("Downloads the key from the address the repository gives for it and shows it with its fingerprint, "
                  "to compare with the one on the repository's own web site. Nothing is imported yet: after that, "
                  "its import is prepared in the bar at the bottom.") if self.key_urls.get(rk[0]["alias"]) else
                _("This repository does not say where its key is. Opens Signing keys, where “Import a key…” gets "
                  "it from a web address, a file or its fingerprint."))
        self.trust_band.setVisible(bool(rk))
        ym = self.yum_missing
        if ym:
            self.yum_band.title.setText(ngettext("{n} repository for Fedora is not in zypper",
                                                 "{n} repositories for Fedora are not in zypper", len(ym)).format(
                n=len(ym)))
            self.yum_band.text.setText(", ".join(e.get("program") or e.get("name") or e.get("id") or "" for e in ym))
            self.yum_band.button.setText(ngettext("Look at it in Repositories", "Look at them in Repositories",
                                                  len(ym)))
        self.yum_band.setVisible(bool(ym))

    def _look_refused(self):
        """The enabled repositories whose signing key zypper refused the last time it said why it skipped them
        (unanswered.py). One whose key (the one zypper showed) is among the keys of this computer by now, or that
        zypper has refreshed since, is not refused any more."""
        have = {k.get("fpr") for k in self.keys or []}
        self.refused = []
        for r in self.repos:
            names = unanswered.key_refused(dict.fromkeys((r["name"], r["alias"])))
            if not names or not r["enabled"]:
                continue
            shown = [f for f in map(unanswered.refused_fingerprint, names) if f]
            since = self.refreshed.get(r["alias"].replace("/", "_"), 0)
            if (shown and all(f in have for f in shown)) or all(since > unanswered.refused_at(n) for n in names):
                for n in names:
                    unanswered.forget_key(n)
            else:
                self.refused.append(r)

    def key_refused(self, r):
        return any(x["alias"] == r["alias"] for x in self.refused)

    # ================================================================ reading
    def reload(self):
        self._round += 1
        rnd = self._round
        web = self._web_here()
        run_async(self._read_lists, web, on_done=lambda res, err: self._lists_read(rnd, res, err))

    @staticmethod
    def _read_lists(web):
        repos = repoprio.look_at_mirrors(backend.repos())
        try:
            services = backend.services()
        except Exception:  # the repositories are shown anyway
            services = []
        try:
            remotes = flatpak.remotes() if flatpak.available() else []
        except Exception:
            remotes = []
        return repos, services, remotes or [], websources.load() if web else []

    def _lists_read(self, rnd, res, err):
        if rnd != self._round:
            return
        if err:
            self.error = str(err)
            self.empty.setText(_("The repositories could not be read: {error}").format(error=self.error))
            self.empty.show()
            self._show_card()
            return
        self.error = ""
        first = not self._read
        self._read = True
        self.repos, self.services, self.remotes, self.web_sources = res
        self.merged = sd.merge_remotes(self.remotes)
        now = self._now()
        if first:
            self._take_checks_from_repositories(now)
        jobs = self._forget_stale(now)
        self._fill()
        self._check(jobs, new=first)
        # the rest, in parallel: at most two zypper at once (backend.ZYPPER_SLOTS)
        repos = list(self.repos)
        run_async(sd.installed_by_repo, on_done=lambda r, e: self._installed_read(rnd, r, e))
        run_async(keyring.list_keys, on_done=lambda r, e: self._keys_read(rnd, r, e))
        run_async(lambda: (sd.key_addresses(), backend.repo_refresh_times() or {}),
                  on_done=lambda r, e: self._key_addresses_read(rnd, r, e))
        run_async(self._published_of, [r["alias"] for r in repos if r["enabled"]],
                  on_done=lambda r, e: self._published_read(rnd, r, e))
        self._scan_yum()

    @staticmethod
    def _published_of(aliases):
        from .. import repostate
        return repostate.published_many(aliases)

    def _installed_read(self, rnd, res, err):
        if rnd != self._round:
            return
        self.installed = {} if err or res is None else res
        self.versions = {name: edition for rows in self.installed.values() for name, edition, _a in rows}
        from .. import bridge
        self.local = {k: v for k, v in sd.local_packages(self.repos, self.installed).items()
                      if not k.startswith(bridge.PREFIX)}
        self._card_shown = None
        self._fill()

    def _keys_read(self, rnd, res, err):
        if rnd != self._round:
            return
        self.keys = [] if err or res is None else res
        self.key_of = sd.keys_by_repo(self.keys)
        self.orphans = sd.orphan_keys(self.keys, self.repos)
        self._card_shown = None
        self._fill()

    def _key_addresses_read(self, rnd, res, err):
        if rnd != self._round or err or res is None:
            return
        self.key_urls, self.refreshed = res
        if self._read and self.refused:
            self._refill.start()  # (one that zypper has refreshed since is not refused any more)
        else:
            self._show_bands()

    def _published_read(self, rnd, res, err):
        if rnd != self._round or err or not res:
            return
        self.published = res
        self._card_shown = None
        self._fill()

    def _scan_yum(self):
        rnd = self._round
        run_async(yumrepos.scan, list(self.repos), yumrepos.YUM_DIR,
                  on_done=lambda res, err: self._yum_read(rnd, res, err))

    def _yum_read(self, rnd, res, err):
        if rnd != self._round:
            return
        queued = [a.opts.get("url") or "" for a in self.ctx.queue.of("repo-add")]
        self.yum_missing = [] if err or not res else yumrepos.missing(
            res, self.ctx.settings.get("yum_dismissed", []), queued)
        self._show_bands()

    def _web_changed(self):
        self.web_sources = websources.load() if self._web_here() else []
        self._fill()

    # ================================================================ checking the addresses
    def _now(self):
        now = {"zypper:" + r["alias"]: r for r in self.repos}
        now.update((sd.remote_check_key(rm), rm) for rm in self.remotes)
        return now

    def _check_fn(self, key):
        return repocheck.check_repo if key.startswith("zypper:") else repocheck.check_flatpak_remote

    def _take_checks_from_repositories(self, now):
        """What Repositories already found about the same addresses is not asked again."""
        rp = self._rp()
        health, health_as = getattr(rp, "health", None) or {}, getattr(rp, "_health_as", None) or {}
        for key, res in health.items():
            if key in now and health_as.get(key) == checked_as(now[key]):
                self.health[key] = res
                self._health_as[key] = health_as[key]

    def _forget_stale(self, now):
        """After the lists were read again: the results of what is gone or has another address no longer count;
        returns the checks for what has none, is not being checked and is enabled."""
        for key in list(self.health):
            if key not in now or self._health_as.get(key) != checked_as(now[key]):
                self.health.pop(key, None)
                self._health_as.pop(key, None)
        # by itself, only the ones in use: a disabled one is asked with "Check the addresses"
        return [(k, self._check_fn(k), r) for k, r in now.items()
                if k not in self.health and (k, checked_as(r)) not in self._in_flight and r.get("enabled", True)]

    def check_all(self):
        """“Check the addresses”: every repository and remote, again."""
        now = self._now()
        self.health, self._health_as = {}, {}
        self._total = self._done = 0
        self._in_flight = set()
        self._check([(k, self._check_fn(k), r) for k, r in now.items()], new=True)
        self._fill()

    def _check(self, jobs, new):
        busy = self._done < self._total
        if new or not busy:
            self._total = self._done = 0
            self._in_flight = set()
        if not jobs:
            self._progress()
            return
        self._total += len(jobs)
        for key, _fn, arg in jobs:
            self._in_flight.add((key, checked_as(arg)))
        self.checker.start([(key, lambda a, fn=fn: check_with_address(fn, a), arg) for key, fn, arg in jobs],
                           new=new or not busy)
        self._progress()

    def _checked(self, gen, key, out):
        if gen != self.checker.generation:
            return
        what, res = out
        self._in_flight.discard((key, what))
        self._done += 1
        r = self._now().get(key)
        if r is not None and checked_as(r) == what:
            self.health[key] = res
            self._health_as[key] = what
        self._progress()
        self._refill.start()

    def _progress(self):
        if self._done < self._total:
            self.status.setText(_("Checking the addresses… {done} of {total}").format(done=self._done,
                                                                                      total=self._total))
            self.b_check.setEnabled(False)
            return
        self.b_check.setEnabled(True)
        # the repositories and the Flatpak remotes, as the pill "Not answering (n)" counts them
        fr, fm = self._failing()
        bad = len(fr) + len(fm)
        ok = (sum(1 for r in self.repos if self.health.get("zypper:" + r["alias"], {}).get("state") == "ok")
              + sum(1 for m in self.merged if (self.remote_health(m) or {}).get("state") == "ok"))
        if not ok and not bad:
            self.status.setText("")
            return
        text = f"<span style='color:{GREEN}'>● " + ngettext("{n} works", "{n} work", ok).format(n=ok) + "</span>"
        ok_remotes = sum(1 for m in self.merged if (self.remote_health(m) or {}).get("state") == "ok")
        if ok_remotes and ok > ok_remotes:  # Repositories counts only its own: say what the others are
            text = (f"<span style='color:{GREEN}'>● " + _("{repositories} and {remotes} work").format(
                repositories=ngettext("{n} repository", "{n} repositories", ok - ok_remotes).format(n=ok - ok_remotes),
                remotes=ngettext("{n} remote", "{n} remotes", ok_remotes).format(n=ok_remotes)) + "</span>")
        if bad:
            text += (f" &nbsp;<span style='color:{RED}'>● " + ngettext("{n} does not work", "{n} do not work", bad)
                     .format(n=bad) + "</span>")
        self.status.setText(text)

    # ================================================================ the list
    def repo_state(self, r):
        """(prepared settings, removing, enabled, autorefresh, priority, style): as Repositories works it out."""
        rp = self._rp()
        if rp is not None:
            return rp._state(r)
        return {}, False, r["enabled"], r["autorefresh"], r["priority"], None

    def _pending(self, alias):
        rp = self._rp()
        return rp._pending(alias) if rp is not None else (None, None, None)

    def prepared_words(self, r):
        """What is prepared for a repository, in words, for its card ("Prepared: to be disabled, priority 105")."""
        url_a, mod_a, rm_a = self._pending(r["alias"])
        if rm_a is not None:
            return _("Prepared: to be removed")
        parts = []
        if url_a is not None:
            parts.append(_("a new address"))
        o = mod_a.opts if mod_a is not None else {}
        if "enabled" in o:
            parts.append(_("to be enabled") if o["enabled"] else _("to be disabled"))
        if "priority" in o:
            parts.append(_("priority {n}").format(n=o["priority"]))
        if set(o) - {"enabled", "priority"}:
            parts.append(_("other settings"))
        return _("Prepared: {what}").format(what=", ".join(parts)) if parts else ""

    def _dot(self, res, enabled=True):
        if not enabled:
            return GREY
        return {"ok": GREEN, "fail": RED}.get((res or {}).get("state"), UNCHECKED)

    def _repo_row(self, r):
        o, removing, enabled, _auto, prio, _style = self.repo_state(r)
        res = self.health.get("zypper:" + r["alias"])
        pills = []
        refused = self.key_refused(r)
        if refused:  # (not "signed ✓": zypper has just refused its signature)
            pills.append((_("key refused"), RED))
        elif sd.is_protected(r):
            pills.append((pgettext("repository", "protected"), GREEN))
        elif sd.is_folder(r):
            pills.append((_("local folder"), GREY))
        elif sd.signed(r):
            pills.append((_("signed ✓"), GREEN))
        else:
            pills.append((_("not signed"), ORANGE))
        if removing:
            pills.append((_("Prepared: to be removed"), RED))
        elif o:
            pills.append((_("Prepared"), BLUE))
        if int(prio) != int(r["priority"]):
            pills.append((f"{r['priority']} → {prio}", BLUE))
        else:
            pills.append((str(prio), GREY))
        tip = [r["name"], o.get("url") or r["url"], health_text(res) if r["enabled"] else _("disabled")]
        server = sd.host_of(o.get("url") or r["url"])
        state = self._state_word(res, enabled)
        # the dot is only a colour: a repository that does not answer, or is disabled, says it in words too
        sub = f"{state} · {server}" if state in (_("does not answer"), _("disabled")) else server
        said = [state, _("key refused") if refused else pgettext("repository", "protected") if sd.is_protected(r) else
                _("local folder") if sd.is_folder(r) else
                _("signed") if sd.signed(r) else _("not signed"),
                self.prepared_words(r) if not removing else _("Prepared: to be removed"),
                _("priority {n}").format(n=prio)]
        return {"kind": "repo", "key": "repo:" + r["alias"], "repo": r, "dot": self._dot(res, enabled),
                "title": sd.title_of(r), "sub": sub, "pills": pills,
                "italic": bool(o) or removing, "strike": removing,
                "title_color": RED if removing else BLUE if o else (GREY if not enabled else None),
                "tip": "\n".join(tip), "said": ", ".join(x for x in said if x),
                "state": (repr(o), removing, (res or {}).get("text"), refused)}

    @staticmethod
    def _state_word(res, enabled=True):
        """The dot of a row in words: works, does not answer, not checked yet, disabled."""
        if not enabled:
            return _("disabled")
        return {"ok": _("works"), "fail": _("does not answer")}.get((res or {}).get("state"), _("not checked yet"))

    def _new_row(self, a):
        name = a.opts.get("name") or a.target
        return {"kind": "new", "key": "new:" + a.target, "action": a, "dot": BLUE, "title": name,
                "sub": sd.host_of(a.opts.get("url") or ""), "pills": [(_("Prepared: to be added"), BLUE)],
                "italic": True, "title_color": BLUE, "tip": a.opts.get("url") or ""}

    def remote_health(self, m):
        for rm in m["installations"]:
            res = self.health.get(sd.remote_check_key(rm))
            if res:
                return res
        return None

    def _remote_row(self, m):
        on = any(x.get("enabled") for x in m["installations"])
        res = self.remote_health(m)
        opts = " ".join(x.get("options") or "" for x in m["installations"])
        pills = [(_("not signed"), ORANGE) if "no-gpg-verify" in opts else (_("signed ✓"), GREEN)]
        state = self._state_word(res, on)
        sub = f"{sd.host_of(m['url'])} · {sd.installations_text(m)}"
        if state in (_("does not answer"), _("disabled")):
            sub = f"{state} · {sub}"
        said = [state, _("not signed") if "no-gpg-verify" in opts else _("signed")]
        return {"kind": "remote", "key": sd.remote_key(m), "remote": m, "dot": self._dot(res, on),
                "title": m["title"], "sub": sub, "pills": pills, "said": ", ".join(said),
                "title_color": None if on else GREY, "tip": m["url"], "state": (res or {}).get("text")}

    def _web_all_row(self, names):
        return {"kind": "web-all", "key": "web-all", "names": names, "dot": GREEN,
                "title": ngettext("{n} program from the web", "{n} programs from the web", len(names)).format(
                    n=len(names)),
                "sub": ", ".join(names), "pills": [], "arrow": True, "tip": "\n".join(names)}

    def _web_row(self, name):
        s = next((x for x in self.web_sources if x["package"] == name), None)
        f = self.web_found.get(name)
        pills = []
        if s is None:
            dot_color, sub = GREY, _("not followed yet")
        elif s.get("type") == "manual":
            dot_color, sub = GREY, s.get("note") or _("not followed")
        else:
            dot_color, sub = GREEN, websources.origin_text(s)
            if f and not f.get("busy"):
                text, color = self.web_status(s, f)
                pills.append((text, color or GREY))
                if color == RED:
                    dot_color = RED
        return {"kind": "web", "key": "web:" + name, "package": name, "source": s, "dot": dot_color, "title": name,
                "sub": sub, "pills": pills, "tip": name, "state": (repr(s), repr(f), self.versions.get(name))}

    def _service_row(self, s):
        n = len(s.get("repos") or [])
        return {"kind": "service", "key": "service:" + s["alias"], "service": s,
                "dot": GREEN if s["enabled"] else GREY, "title": s["name"], "sub": sd.host_of(s.get("url") or ""),
                "pills": [(ngettext("{n} repository", "{n} repositories", n).format(n=n), GREY)],
                "title_color": None if s["enabled"] else GREY, "tip": s.get("url") or "", "state": repr(s)}

    def _must_show(self, r):
        """A row that stays in sight in a shortened group: one that does not answer, one with a prepared change,
        and the one chosen."""
        o, removing = self.repo_state(r)[:2]
        return (self.health.get("zypper:" + r["alias"], {}).get("state") == "fail" or o or removing
                or self.current == "repo:" + r["alias"] or self.key_refused(r))

    def _group_rows(self, repos, capped, new=()):
        titles = sd.group_titles()
        by = {g: [] for g in sd.GROUPS}
        for r in repos:
            by[sd.group_of(r)].append(r)
        adds = {g: [] for g in sd.GROUPS}
        for a in new:
            adds[sd.group_of({"alias": a.target, "name": a.opts.get("name") or a.target,
                              "url": a.opts.get("url") or ""})].append(a)
        rows = []
        for g in sd.GROUPS:
            def order(r):
                state = self.health.get("zypper:" + r["alias"], {}).get("state")
                return (not r["enabled"], state != "fail", int(self.repo_state(r)[4]), sd.title_of(r).lower())
            members = sorted(by[g], key=order)
            if not members and not adds[g]:
                continue
            shown, more_text = members, ""
            cap = sd.CAPS[g]
            if capped and len(members) > cap + 1:  # "and 1 more" would take as much room as the row
                if g in self.expanded:
                    more_text = _("fewer ‹")
                else:
                    shown = [r for i, r in enumerate(members) if i < cap or self._must_show(r)]
                    if len(members) > len(shown):
                        more_text = _("and {n} more ›").format(n=len(members) - len(shown))
            rows.append({"kind": "header", "group": g, "title": f"{titles[g]} · {len(members) + len(adds[g])}",
                         "more_text": more_text})
            rows += [self._new_row(a) for a in adds[g]] + [self._repo_row(r) for r in shown]
        return rows

    def _rows(self):
        f = self.filter
        new = self.ctx.queue.of("repo-add")
        rows = []
        if f == "all":
            rows = self._group_rows([r for r in self.repos if r["enabled"] or self._pending(r["alias"])[1]],
                                    True, new)
            remotes = [m for m in self.merged if any(x.get("enabled") for x in m["installations"])]
            names = self.web_names()
            if remotes or names:
                title = (_("Flatpak and programs from the web") if remotes and names else
                         "Flatpak" if remotes else _("Programs from the web"))
                rows.append({"kind": "header", "group": "fw", "title": title})
                rows += [self._remote_row(m) for m in remotes]
                if names:
                    rows.append(self._web_all_row(names))
        elif f == "repos":
            rows = self._group_rows(self.repos, False, new)
        elif f == "flatpak":
            if self.merged:
                rows.append({"kind": "header", "title": f"Flatpak · {len(self.merged)}"})
                rows += [self._remote_row(m) for m in self.merged]
        elif f == "web":
            names = self.web_names()
            by_name = {s["package"]: s for s in self.web_sources}
            groups = (("followed", _("Followed")), ("manual", _("not followed")), ("new", _("not followed yet")))
            for kind, title in groups:
                members = [n for n in names if (kind == "new" and n not in by_name)
                           or (n in by_name and (by_name[n].get("type") == "manual") == (kind == "manual")
                               and kind != "new")]
                if members:
                    rows.append({"kind": "header", "title": f"{title} · {len(members)}"})
                    rows += [self._web_row(n) for n in members]
        elif f == "services":
            if self.services:
                rows.append({"kind": "header", "title": f"{_('Services')} · {len(self.services)}"})
                rows += [self._service_row(s) for s in self.services]
        elif f == "disabled":
            dr, dm, ds = self._disabled()
            rows = self._group_rows(dr, False)
            if dm:
                rows.append({"kind": "header", "title": f"Flatpak · {len(dm)}"})
                rows += [self._remote_row(m) for m in dm]
            if ds:
                rows.append({"kind": "header", "title": f"{_('Services')} · {len(ds)}"})
                rows += [self._service_row(s) for s in ds]
        elif f == "failing":
            fr, fm = self._failing()
            rows = self._group_rows(fr, False)
            if fm:
                rows.append({"kind": "header", "title": f"Flatpak · {len(fm)}"})
                rows += [self._remote_row(m) for m in fm]
        return rows

    def _fill(self):
        self._refill.stop()
        self._pill_texts()
        if not self._read:
            return
        self._look_refused()
        rows = self._rows()
        keys = [r["key"] for r in rows if r.get("kind") != "header"]
        if self.current not in keys:
            self.current = keys[0] if keys else None
        self._rows_by_key = {r["key"]: r for r in rows if r.get("kind") != "header"}
        bar = self.list.verticalScrollBar()
        pos = bar.value()
        self.list.fill(rows, self.current)
        bar.setValue(pos)
        if not keys:
            self.empty.setText(_("Nothing to show here."))
        self.empty.setVisible(not keys)
        self._show_bands()
        if self._card_sig(self._rows_by_key.get(self.current)) != self._card_shown:
            self._settle.start()

    def _row_changed(self, cur, _prev):
        row = cur.data(ROW_ROLE) if cur is not None else None
        if not row or row.get("kind") == "header":
            return
        self.current = row["key"]
        self._settle.start()

    def row_menu(self, pos=None):
        """The right button on a row (pos: where, in the list's viewport) or the menu key on the row chosen (None):
        the row is chosen, its card shows at once (not after the usual pause), and a menu offers the buttons of the
        card, with their words and tooltips (contextmenu.from_buttons: never a green one); the buttons of each
        installation of a Flatpak remote in a submenu of their own; the links to the pages of before last."""
        if QApplication.activePopupWidget() is not None:
            return  # a menu is open already (the menu key may come as a key and as a context menu event)
        lst = self.list
        it = lst.itemAt(pos) if pos is not None else lst.currentItem()
        row = it.data(ROW_ROLE) if it is not None else None
        if not row or row.get("kind") == "header":
            return
        if lst.currentItem() is not it or not it.isSelected():
            lst.setCurrentItem(it)
            it.setSelected(True)
        self.current = row["key"]
        self._settle.stop()
        self._show_card()
        at = pos if pos is not None else lst.visualItemRect(it).bottomLeft() + QPoint(40, -6)
        # the card's buttons show a moment after it is made (a layout shows what it gets with a queued call)
        QTimer.singleShot(30, lambda k=row["key"], p=at: self._open_row_menu(k, p))

    def _open_row_menu(self, key, at, tries=0):
        if self.current != key or not self.isVisible() or (self.card.row or {}).get("key") != key:
            return
        sections = self.card.menu_sections()
        if settling([b for _s, btns in sections for b in btns]) and tries < 25:
            QTimer.singleShot(40, lambda: self._open_row_menu(key, at, tries + 1))
            return
        titled = len([s for s, _b in sections if s and s != "link"]) > 1  # a remote for everybody and for you
        flat = []
        for sec, btns in sections:
            if titled and sec and sec != "link":
                continue
            if flat:
                flat.append(None)
            flat += btns
        menu = contextmenu.from_buttons(self, flat)
        if titled:
            if menu is None:
                menu = QMenu(self)
                menu.setToolTipsVisible(True)
            first = menu.actions()[0] if menu.actions() else None
            for sec, btns in sections:
                if not sec or sec == "link":
                    continue
                sub = contextmenu.from_buttons(menu, btns)
                if sub is not None:
                    sub.setTitle(sec)
                    menu.insertMenu(first, sub) if first is not None else menu.addMenu(sub)
            if first is not None:
                menu.insertSeparator(first)
        contextmenu.show(menu, self.list.viewport(), at)

    def _toggle_group(self, group):
        self.expanded ^= {group}
        self._fill()

    def choose(self, key):
        """Choose a row by its key ("repo:<alias>", "service:<alias>", "web:<name>", "web-all"…) if it shows."""
        self.online.leave()
        self.current = key
        self._fill()
        self._settle.stop()
        self._show_card()

    def _queue_changed(self):
        if self._read:
            self._fill()

    # ================================================================ the card
    def _keyboard_home(self):
        """Where the keyboard goes when its control went with the card of before: the list (or nowhere yet, while the
        search of "What it has" that you were writing in is made again)."""
        return None if self.card.sought.get("typing") else self.list

    def _card_sig(self, row):
        if not row:
            return None
        fpr = (self.key_of.get(row["repo"]["alias"]) or {}).get("fpr") if row["kind"] == "repo" else None
        extra = (row.get("state"), self.installed is None, self.keys is None,
                 self.ctx.queue.key_state(fpr) if fpr else None,
                 self.published.get(row["repo"]["alias"]) if row["kind"] == "repo" else None,
                 repr(self.web_found.get(row.get("package"))) if row["kind"] == "web" else None,
                 repr(self.remote_health(row["remote"])) if row["kind"] == "remote" else None)
        return (row["key"], repr(row.get("pills")), row.get("title"), row.get("sub"), row.get("dot"), extra)

    def _show_card(self):
        row = self._rows_by_key.get(self.current)
        sig = self._card_sig(row)
        if sig == self._card_shown and row is not None:
            return
        self._card_shown = sig
        self.card.show_row(row)

    def empty_title(self):
        return _("Sources") if self._read or self.error else _("Reading the sources…")

    def empty_text(self):
        return (_("Choose a source in the list: a repository, a Flatpak remote, a program from the web or a service.")
                if self._read else "")

    def answer_text(self, res, published):
        """Whether an address answers, in words, with how fresh the data zypper keeps is ("yes, with today's
        data")."""
        if not res:
            return _("checking…") if self._done < self._total else _("not checked yet")
        if res.get("state") != "ok":
            return res.get("text") or ""
        if not published:
            return _("yes")
        when = sd.day_text(published)
        return _("yes, with today's data") if when == _("today") else _("yes, data from {when}").format(when=when)

    # ================================================================ repositories: the questions of Repositories
    def queue_change(self, r, field, value):
        rp = self._rp()
        if rp is not None:
            rp._queue_change(r, field, value)

    def change_url(self, r):
        rp = self._rp()
        with borrowed(rp, health=self.health):
            rp.change_url(r)

    def remove_repo(self, r):
        rp = self._rp()
        with borrowed(rp, _selected=lambda: r):
            rp.remove_repo()

    def keep_repo(self, r):
        rm = self._pending(r["alias"])[2]
        if rm is not None:
            self.ctx.queue.discard_action(rm)

    def discard(self, action):
        self.ctx.queue.discard_action(action)

    def refresh_repo(self, r):
        self.ctx.run([Step("zypper", ["-n", "-v", "refresh", "--", r["alias"]])],
                     _("Refresh {name}").format(name=r["name"]), on_done=lambda ok: self.ctx.after_change())

    def refresh_all(self):
        self.ctx.run([Step("zypper", ["-n", "-v", "refresh"])], _("Refresh every repository"),
                     on_done=lambda ok: self.ctx.after_change())

    def propose_order(self):
        rp = self._rp()
        with borrowed(rp, repos=self.repos):
            rp.propose_order()

    def deal_with_failing(self):
        rp = self._rp()
        with borrowed(rp, repos=self.repos, health=self.health):
            rp.deal_with_failing()

    def add_repo(self):
        rp = self._rp()
        with borrowed(rp, repos=self.repos):
            rp.add_repo()

    def search_online(self):
        self.online.open()

    def clean_cache(self):
        """(2.0.1) Prepares cleaning zypper's cache in the bar at the bottom, as Computer and the search do: it runs
        with the other prepared changes, after “Do it now…” and its question."""
        from ..txqueue import Action
        if not any(a.target == "clean" for a in self.ctx.queue.of("maintenance")):
            self.ctx.queue.add(Action("maintenance", "clean"))

    def show_hidden_yum(self):
        rp = self._rp()
        if rp is not None:
            rp.show_hidden_yum()
        self._scan_yum()

    def show_package(self, name):
        if name:
            self.ctx.show_program(name)

    # ================================================================ keys
    def import_key(self):
        from .keys import open_import_dialog
        open_import_dialog(self.ctx, self)

    def look_at_key(self, repo=None):
        """“Look at the key…”: the key of a repository whose key zypper refused (repo: its alias or its name; none:
        the first of them that is not being imported yet), in the window that imports a key, with the address the
        repository gives for it asked at once. It changes nothing: the window shows the key and its fingerprint, and
        its own button prepares the import. A repository that does not say where its key is: Signing keys. Asked
        from another page before this one has read anything: this page is shown, with its band."""
        if not self._read:
            self.ctx.go("sources")
            return
        if repo:
            r = next((x for x in self.repos if repo in (x["alias"], x["name"], sd.title_of(x))), None)
        else:
            waiting = {a.opts.get("for_repo") for a in self.ctx.queue.of("key-import")}
            r = next((x for x in self.refused if x["alias"] not in waiting), None)
        if r is None:
            return
        url = self.key_urls.get(r["alias"])
        if not url:
            self.open_keys(None)
            return
        from .keys import open_import_dialog
        open_import_dialog(self.ctx, self, url=url, hint=sd.title_of(r), for_repo=r["alias"])

    def _unused_keys(self):
        """The keys of no source you have, as the band counts them: one of a disabled repository is not among them."""
        return [k for k in self.orphans if k.get("packages") is not None
                and self.ctx.queue.key_state(k["fpr"]) != "key-remove"]

    def delete_unused_keys(self):
        """The question of Signing keys, about the keys read here."""
        kp = self._page("keys")
        keys = self._unused_keys()
        if kp is None or not keys:
            return
        with borrowed(kp, keys=keys):
            kp.delete_unused()

    def look_at_orphans(self):
        """The keys that belong to no source you have: which ones, what deleting them means; their deletion is only
        prepared, or Signing keys shows them one by one."""
        keys = [k for k in self.orphans if not self.ctx.queue.key_state(k.get("fpr") or "")]
        if not keys:
            return
        from .keys import key_title
        lines = [f"{k.get('keyid', '')}  {key_title(k)}" + (" — " + _("expired") if k.get("expired") else "")
                 for k in keys]
        yes = ngettext("Prepare its deletion", "Prepare the deletion of the {n} keys", len(keys)).format(n=len(keys))
        answer = ask_change(
            self, ngettext("This key belongs to no source you have", "These {n} keys belong to no source you have",
                           len(keys)).format(n=len(keys)),
            window_title=_("Keys of no source"), icon_name="security-low|dialog-warning",
            items=[("security-low|object-unlocked", ngettext("Stop trusting {n} signing key",
                                                             "Stop trusting {n} signing keys", len(keys)).format(
                n=len(keys)), _("No repository, remote or program of yours is signed with them, and they signed none "
                               "of your packages. They are left from repositories you removed."), lines)],
            means=_("deleting them removes no program. If you ever add one of those repositories again, zypper will "
                    "ask you for its key again. Nothing changes until you confirm the prepared changes."),
            commands_=[k.get("remove_command") for k in keys if k.get("remove_command")],
            password=False, help_topic="repos", queue=True,
            buttons=[("no", _("Not yet"), False), ("keys", _("Show them in Signing keys"), False),
                     ("yes", yes, True, _("Prepares the deletion of each key in the bar at the bottom (rpmkeys "
                                          "--delete). Nothing changes until you confirm it."))])
        if answer == "yes":
            kp = self._page("keys")
            if kp is not None:
                kp.queue_delete(keys)
        elif answer == "keys":
            self.open_keys(keys[0].get("fpr"))

    # ================================================================ Flatpak remotes: the questions of Flatpak
    def add_remote(self):
        fp = self._page("flatpak")
        if fp is not None:
            fp.add_remote()

    def remote_toggle(self, rm):
        fp = self._page("flatpak")
        with borrowed(fp, _current_remote=lambda: rm):
            fp.toggle_remote()

    def remote_remove(self, rm):
        fp = self._page("flatpak")
        with borrowed(fp, _current_remote=lambda: rm):
            fp.remove_remote()

    def remote_apps(self, m, done):
        def look():
            out = []
            for rm in m["installations"]:
                out += flatpak.installed_from(rm["name"], rm["installation"])
            return out
        run_async(look, on_done=lambda res, err: done(None if err else res))

    # ================================================================ programs from the web: Programs from the web
    def installed_version(self, name):
        return self.versions.get(name, "")

    def _wp(self):
        return self._page("websources")

    def web_follow(self, name):
        wp = self._wp()
        if wp is None:
            return
        with borrowed(wp, local=wp.local or dict(self.local)):  # its list of packages, if it was never opened
            wp.add(name)

    def web_edit(self, s):
        wp = self._wp()
        with borrowed(wp, _current=lambda: s, _current_name=lambda: s["package"], local=wp.local or dict(self.local)):
            wp.edit()

    def web_forget(self, s):
        wp = self._wp()
        with borrowed(wp, _current=lambda: s, _current_name=lambda: s["package"]):
            wp.remove()

    def web_check(self, s):
        name = s["package"]
        self.web_found[name] = {"busy": True}
        self._card_shown = None
        self._fill()
        run_async(websources.check, s, True, on_done=lambda res, err: self._web_checked(name, res, err))

    def _web_checked(self, name, res, err):
        f = res if not err and res is not None else {"error": str(err or _("no answer"))}
        self.web_found[name] = f
        wp = self._wp()
        if wp is not None:  # the same result there: "Prepare version …" downloads what was found here
            wp.found[name] = f
            wp.set_badge_from(list(wp.found.values()))
        self._fill()

    def web_check_all(self):
        for s in self.web_sources:
            if s.get("type", "github") != "manual":
                self.web_check(s)

    def web_status(self, s, f):
        wp = self._wp()
        return wp._status(s, f) if wp is not None else ("", None)

    def web_worth(self, s, f):
        wp = self._wp()
        return wp is not None and wp._worth_downloading(s, f) and not wp._in_queue(s["package"])

    def web_get(self, name):
        wp = self._wp()
        if wp is not None:
            wp.get_new_versions([name])

    def web_change_folder(self):
        wp = self._wp()
        if wp is not None:
            wp.change_folder()

    def web_tidy(self):
        wp = self._wp()
        if wp is not None:
            wp.tidy()

    # ================================================================ services: the question of Services
    def service_toggle(self, s):
        sp = self._page("services")
        if sp is None:
            return
        st = Step("zypper", ["modifyservice", "--disable" if s["enabled"] else "--enable", "--", s["alias"]])
        with borrowed(sp, repos=self.repos):
            yes = sp._ask_toggle(s, st)
        if yes:
            self.ctx.run([st], _("Change a service"), on_done=lambda ok: self.ctx.after_change())

    def refresh_services(self):
        self.ctx.run([Step("zypper", ["-n", "-v", "refresh-services"])], _("Refresh services"),
                     on_done=lambda ok: self.ctx.after_change())

    # ================================================================ the pages of before, a click away
    def _open_page(self, key):
        {"repos": lambda: self.open_repos(None), "keys": lambda: self.open_keys(None),
         "services": lambda: self.open_services(None), "websources": lambda: self.open_web(None),
         "flatpak": self.open_flatpak}[key]()

    def open_repos(self, alias):
        rp = self._rp()
        if rp is None:
            return
        if alias:
            rp._current = alias
            rp.tabs.setCurrentIndex(0)
        self.ctx.go("repos")
        if alias and alias in getattr(rp, "items", {}):
            rp._card_clicked(alias)

    def open_keys(self, fpr):
        kp = self._page("keys")
        if kp is None:
            return
        if not kp.loaded and self.keys:  # what was read here: Signing keys does not read it again
            kp.loaded = True
            kp._round += 1
            kp._loaded(kp._round, list(self.keys), None)
        self.ctx.go("keys")
        if fpr:
            for i in range(kp.list.count()):
                it = kp.list.item(i)
                row = it.data(ROW_ROLE) or {}
                if (row.get("key") or {}).get("fpr") == fpr:
                    kp.list.setCurrentItem(it)
                    kp._show(it)
                    kp.list.scrollToItem(it)
                    break

    def open_services(self, alias):
        sp = self._page("services")
        if sp is None:
            return
        self.ctx.go("services")
        if alias:
            for i in range(sp.tree.topLevelItemCount()):
                it = sp.tree.topLevelItem(i)
                if (it.data(0, Qt.ItemDataRole.UserRole) or {}).get("alias") == alias:
                    sp.tree.setCurrentItem(it)
                    break

    def open_web(self, name):
        wp = self._wp()
        if wp is None:
            return
        self.ctx.go("websources")
        if name:
            for it in wp.tree.findItems("*", Qt.MatchFlag.MatchWildcard | Qt.MatchFlag.MatchRecursive):
                if it.data(0, Qt.ItemDataRole.UserRole + 1) == name:
                    wp.tree.setCurrentItem(it)
                    break

    def open_flatpak(self):
        fp = self._page("flatpak")
        if fp is None:
            return
        self.ctx.go("flatpak")
        tab = fp.tabs.indexOf(fp.t_rem.parentWidget())
        if tab >= 0:
            fp.tabs.setCurrentIndex(tab)
