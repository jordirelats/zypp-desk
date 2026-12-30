# SPDX-License-Identifier: GPL-3.0-or-later
"""Sources (2.0): the card at the right, for the source chosen in the list.

A repository: its icon, name and kind; Disable, ✎ Address…, Refresh and Remove…; the tabs Information (address,
priority with − and + and the suggested one, who signs it, its key, whether it answers), Packages from here and Key
(the card of Signing keys). A Flatpak remote, a program from the web and a service have their own card, with what
their old page does. Every question and dialog is the one of the old page (the page asks it: see sources.py)."""

import shiboken6
from PySide6.QtCore import QDateTime, QLocale, Qt, QTimer
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (QAbstractButton, QCheckBox, QGridLayout, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
                               QListWidget, QListWidgetItem, QSizePolicy, QTabWidget, QTreeWidget,
                               QTreeWidgetItem, QVBoxLayout, QWidget)

from .. import repocontents, websources
from ..i18n import _, ngettext, pgettext
from ..question import label as plain
from ..runner import Step
from ..style import BLUE, GREEN, GREY, ORANGE, RED
from ..tasks import run_async
from ..txqueue import Action
from ..ui import ElidedLabel, FlowLayout, LinkButton, button, heading, icon, mono, muted, tip_text
from . import sources_data as sd
from .markbar import amp

PREPARES = lambda: _("Each button prepares the change in the bar at the bottom; nothing changes until you "  # noqa: E731
                     "confirm it.")
AT_ONCE = lambda: _("These buttons ask first, then change it at once: this does not go through the prepared "  # noqa: E731
                    "changes.")
TABS_STYLE = ("QTabWidget::pane { border: none; border-top: 1px solid rgba(127,140,141,0.35); top: -1px; }"
              "QTabBar::tab { background: transparent; border: none; border-bottom: 2px solid transparent;"
              " padding: 4px 2px 5px 2px; margin-right: 16px; color: palette(text); }"
              "QTabBar::tab:selected { border-bottom: 2px solid #1d99f3; font-weight: bold; }"
              "QTabBar::tab:hover:!selected { color: #1d99f3; }")
PACKAGES_SHOWN = 1500  # a long list (openSUSE's own: thousands) shows this many, and says how many more


def link(text, slot, tip="", parent=None):
    return LinkButton(text, slot, tip, parent)


def commands_of(actions):
    from .repotools import commands_of as cmds
    return "\n".join(cmds(actions))


class SourceCard(QWidget):
    """The card; show_row(row) builds it for a row of the list (or for nothing). The page (sources.py) has the
    data and the actions."""

    def __init__(self, page, parent=None):
        super().__init__(parent)
        self.page = page
        self.ctx = page.ctx
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(0, 0, 0, 0)
        self.body = None
        self.row = None
        self.tabs = None
        self.tab_of = {}  # the tab last chosen, for each kind of card: the next card opens on it
        self.sought = {}  # "What it has": the repository, what was typed in its search and its box (_repo_contents)
        self.show_row(None)

    # ------------------------------------------------------------ building
    def show_row(self, row):
        self.row = row
        find = self.sought.get("field")
        self.sought["typing"] = find is not None and shiboken6.isValid(find) and find.hasFocus()
        if self.body is not None:
            self.body.hide()
            self.body.deleteLater()  # (a button of it may be the one being clicked)
        self.body = QWidget(self)
        self.v = QVBoxLayout(self.body)
        self.bottom = None  # the link under the tabs (_bottom_link)
        self.v.setContentsMargins(4, 2, 4, 2)
        self.v.setSpacing(8)
        self.tabs = None
        self._menu_n = 0  # (for_menu: the order of the buttons in the menu of the right button)
        kind = (row or {}).get("kind")
        build = {"repo": self._repo, "new": self._new_repo, "remote": self._remote, "web": self._web,
                 "web-all": self._web_all, "service": self._service}.get(kind)
        if build is None:
            self._top("repository", self.page.empty_title(), self.page.empty_text())
            self.v.addStretch(1)
        else:
            build(row)
        self.lay.addWidget(self.body)

    def _top(self, icon_name, title, subtitle="", state="", state_color=BLUE):
        h = QHBoxLayout()
        h.setSpacing(12)
        pic = QLabel(self.body)
        pic.setPixmap(icon(*icon_name.split("|"), "repository", "folder").pixmap(40, 40))
        pic.setFixedSize(42, 42)
        h.addWidget(pic, 0, Qt.AlignmentFlag.AlignTop)
        names = QVBoxLayout()
        names.setSpacing(1)
        t = heading(title, 1.3, self.body)
        t.setTextFormat(Qt.TextFormat.PlainText)  # names come from .repo files and the network
        t.setWordWrap(True)
        names.addWidget(t)
        if subtitle:
            names.addWidget(plain(subtitle, muted=True))
        if state:
            st = plain(state, color=state_color)
            f = st.font()
            f.setItalic(True)
            st.setFont(f)
            names.addWidget(st)
        h.addLayout(names, 1)
        self.v.addLayout(h)

    def for_menu(self, b, section=""):
        """A button of the card that the menu of the right button offers too, in this order (section: a title for
        the buttons of one installation of a Flatpak remote; "link": the links to the pages of before, at the end)."""
        b.setProperty("menu_at", self._menu_n)
        b.setProperty("menu_section", section)
        self._menu_n += 1
        return b

    def menu_sections(self):
        """[(section, [buttons])] of the card shown, in order (looked up each time: the card is made anew)."""
        found = [b for b in self.body.findChildren(QAbstractButton) if b.property("menu_at") is not None]
        found.sort(key=lambda b: b.property("menu_at"))
        out = []
        for b in found:
            sec = b.property("menu_section") or ""
            if out and out[-1][0] == sec:
                out[-1][1].append(b)
            else:
                out.append((sec, [b]))
        return out

    def _buttons(self, buttons, note=""):
        box = QWidget(self.body)
        flow = FlowLayout(box, spacing=6)
        for b in buttons:
            if b is not None:
                flow.addWidget(self.for_menu(b))
        self.v.addWidget(box)
        if note:
            self.v.addWidget(muted(note, self.body))

    def _make_tabs(self, kind, pages):
        """pages: [(title, builder)]; each tab is built the first time it is shown."""
        tabs = QTabWidget(self.body)
        tabs.setDocumentMode(True)
        tabs.setStyleSheet(TABS_STYLE)
        tabs.setUsesScrollButtons(True)  # a narrow card (940 px, German) scrolls its tabs instead of growing
        tabs.tabBar().setElideMode(Qt.TextElideMode.ElideNone)
        built = {}
        for title, builder in pages:
            holder = QWidget(tabs)
            QVBoxLayout(holder).setContentsMargins(0, 8, 0, 0)
            tabs.addTab(holder, title)
            built[holder] = builder

        def show(i):
            w = tabs.widget(i)
            if w in built:
                built.pop(w)(w.layout())
                self._link_last(w)
            self.tab_of[kind] = i
            for j in range(tabs.count()):  # only the tab shown asks for room: the Key tab is much taller
                ign = QSizePolicy.Policy.Ignored
                tabs.widget(j).setSizePolicy(QSizePolicy.Policy.Preferred if j == i else ign,
                                             QSizePolicy.Policy.Preferred if j == i else ign)
        want = min(self.tab_of.get(kind, 0), tabs.count() - 1)
        tabs.setCurrentIndex(want)
        show(want)
        tabs.currentChanged.connect(show)
        self.v.addWidget(tabs, 1)
        self.tabs = tabs
        return tabs

    @staticmethod
    def _grid(lay):
        g = QGridLayout()
        g.setHorizontalSpacing(16)
        g.setVerticalSpacing(7)
        g.setColumnStretch(1, 1)
        lay.addLayout(g)
        return g

    @staticmethod
    def _kv(grid, key, value, tip=""):
        n = grid.rowCount()
        k = muted(key)
        k.setWordWrap(False)
        grid.addWidget(k, n, 0, Qt.AlignmentFlag.AlignTop)
        if isinstance(value, str):
            value = plain(value, selectable=True)
        if tip:
            value.setToolTip(tip)
        grid.addWidget(value, n, 1)
        return value

    def _bottom_link(self, text, slot, tip=""):
        self.bottom = self.for_menu(link(text, slot, tip, self.body), "link")
        self.v.addWidget(self.bottom, 0, Qt.AlignmentFlag.AlignLeft)

    def _link_last(self, page):
        """The controls of a tab made after the card come after the link at the bottom: Tab goes to them first."""
        stops = [w for w in page.findChildren(QWidget) if w.focusPolicy() & Qt.FocusPolicy.TabFocus]
        if stops and self.bottom is not None and shiboken6.isValid(self.bottom):
            QWidget.setTabOrder(stops[-1], self.bottom)

    # ------------------------------------------------------------ a repository
    def _repo(self, row):
        page, r = self.page, row["repo"]
        alias, name = r["alias"], r["name"]
        o, removing, enabled, auto, prio, _style = page.repo_state(r)
        self._top("folder" if sd.is_folder(r) else "repository", sd.title_of(r), sd.kind_text(r),
                  page.prepared_words(r), RED if removing else BLUE)
        # Disable / Enable, or back as it is when that is what is prepared
        if r["enabled"]:
            text = _("Disable") if enabled else _("Keep it enabled")
        else:
            text = _("Enable") if not enabled else _("Keep it disabled")
        toggle = button(text, None, lambda: page.queue_change(r, "enabled", not enabled))
        if enabled == r["enabled"]:
            toggle.setToolTip((_("Prepares disabling “{name}”: zypper stops looking for programs and updates there. "
                                 "What you installed from it stays installed.") if enabled else
                               _("Prepares enabling “{name}”: zypper looks for programs and updates there again."))
                              .format(name=name) + "\n" + commands_of(
                [Action("repo-modify", alias, enabled=not enabled)]))
        else:
            toggle.setToolTip(_("Takes that change out of the prepared changes: “{name}” stays as it is now.")
                              .format(name=name))
        toggle.setEnabled(not removing)
        addr = button(_("✎ Address…"), None, lambda: page.change_url(r))
        addr.setToolTip(tip_text(_("The service {service} sets its address.").format(service=r["service"]) if r["service"]
                        else _("Write a new address for “{name}”, or find it again. A window opens; the new address "
                               "is prepared in the bar at the bottom.").format(name=name)))
        addr.setEnabled(not r["service"] and not removing)
        refresh = button(_("Refresh"), "view-refresh", lambda: page.refresh_repo(r))
        refresh.setToolTip(_("Refresh the list of packages of “{name}” now (with the administrator password). It "
                             "installs nothing.").format(name=name) + "\n" +
                           Step("zypper", ["-n", "-v", "refresh", "--", alias]).display())
        refresh.setEnabled(r["enabled"])
        refresh.setProperty("keep_as", "refresh")
        if not r["enabled"]:
            refresh.setToolTip(_("zypper does not refresh a disabled repository: enable it first."))
        if removing:
            remove = button(_("Do not remove it"), "edit-undo", lambda: page.keep_repo(r))
            remove.setToolTip(_("Takes its removal out of the prepared changes: “{name}” stays.").format(name=name))
        else:
            remove = button(_("Remove…"), "edit-delete", lambda: page.remove_repo(r))
            remove.setToolTip(_("Asks first, then prepares the removal of “{name}”. What you installed from it "
                                "stays installed.").format(name=name) + "\n" +
                              commands_of([Action("repo-remove", alias)]))
        self._buttons([toggle, addr, refresh, remove], PREPARES())
        self._make_tabs("repo", [(_("Information"), lambda lay: self._repo_info(lay, r)),
                                 (_("What it has"), lambda lay: self._repo_contents(lay, r)),
                                 (_("Key"), lambda lay: self._repo_key(lay, r))])
        self._bottom_link(_("All its settings in Repositories ›"), lambda: page.open_repos(alias),
                          _("Opens the table of Repositories with “{name}” chosen: every setting of every repository, "
                            "the order, the filter.").format(name=name))

    def _repo_info(self, lay, r):
        page = self.page
        o, removing, enabled, auto, prio, _style = page.repo_state(r)
        g = self._grid(lay)
        url = o.get("url") or r["url"]
        addr = ElidedLabel(url)
        addr.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        addr.setToolTip(tip_text(r["url"] + (f"\n→ {o['url']}" if o.get("url") else "")))
        if o.get("url"):
            addr.setStyleSheet(f"color: {BLUE}; font-style: italic;")
        self._kv(g, _("Address"), addr)
        # the priority: − n +, what the number means, the suggested one
        from .repotools import PriorityStepper, _how_it_works, service_sets
        why = service_sets(r) if r["service"] else ""
        pw = QWidget()
        pv = QVBoxLayout(pw)
        pv.setContentsMargins(0, 0, 0, 0)
        pv.setSpacing(2)
        ph = QHBoxLayout()
        ph.setSpacing(8)
        step = PriorityStepper(prio, pw, name=r["name"], alias=r["alias"])
        step.changed.connect(lambda val: page.queue_change(r, "priority", val))
        step.setEnabled(not removing)
        if why:
            step.lock(why)
        for b, what in ((step.minus, "priority-lower"), (step.plus, "priority-higher")):
            b.setProperty("keep_as", what)  # (focuskeep: the card is made anew after each change)
        ph.addWidget(step, 0, Qt.AlignmentFlag.AlignTop)
        want, kind = sd.proposed(r)
        if not why or want == int(prio):
            ph.addWidget(muted(_("suggested: {n} ({kind})").format(n=want, kind=kind) if kind else
                               _("suggested: {n}").format(n=want)), 1, Qt.AlignmentFlag.AlignTop)
        else:
            ph.addStretch(1)
        pv.addLayout(ph)
        # under the number, so that a narrow card (940 px, German) does not grow; one under the other if need be
        links_box = QWidget(pw)
        links = FlowLayout(links_box, spacing=4)
        if want != int(prio) and not removing and not why:
            links.addWidget(link(_("Use {n}").format(n=want), lambda: page.queue_change(r, "priority", want),
                                 _("Prepares priority {n} for “{name}”, the one of its kind.").format(
                                     n=want, name=r["name"]) + "\n" + commands_of(
                                     [Action("repo-modify", r["alias"], priority=want)])))
        links.addWidget(link(_("How the priority works…"), lambda: _how_it_works(self),
                             _("Explains how zypper chooses between repositories. It changes nothing.")))
        pv.addWidget(links_box)
        self._kv(g, _("Priority"), pw)
        # who signs it
        k = page.key_of.get(r["alias"]) if page.keys is not None else None
        if page.key_refused(r):  # (not the key that signed what zypper keeps from before)
            self._kv(g, _("Signed by"), plain(_("a key zypper does not trust: it has changed, or this computer does "
                                               "not have it"), color=RED))
        elif page.keys is None:
            self._kv(g, _("Signed by"), plain(_("reading the keys…"), muted=True))
        elif k is not None:
            from .keys import fmt_date, key_title
            self._kv(g, _("Signed by"), plain(key_title(k) + " ✓", color=GREEN, selectable=True),
                     k.get("email") or "")
            # blue, so a link of its own (the review of 2.0, R-22: it looked like one and only selected its text):
            # Signing keys, with this key chosen
            kid = link(k.get("keyid") or "", lambda fpr=k.get("fpr"): page.open_keys(fpr),
                       _("Opens Signing keys with this key chosen. It changes nothing."), self.body)
            kid.setObjectName("key_link")
            kid.setFont(mono())
            kid.setAccessibleName(_("key ID {id}").format(id=k.get("keyid") or ""))
            self._kv(g, _("Key"), kid)
            if k.get("created"):
                self._kv(g, _("Since"), fmt_date(k["created"]), _("The day the key was made."))
        else:
            if sd.is_folder(r):
                text, color = _("no key: a folder of this computer has only its packages' own signatures"), None
            elif not sd.signed(r):
                text, color = _("nobody: zypper does not check its signatures"), ORANGE
            elif not r["enabled"]:
                text, color = _("not known: zypper does not read a disabled repository"), None
            else:
                text, color = _("not known yet: zypper keeps no signature of its data"), None
            self._kv(g, _("Signed by"), plain(text, color=color, muted=color is None))
        who = sd.who_writes(r)  # a folder: what is in it counts as much as who signs it
        if who:
            text, color = {
                "desk": (_("only Zypp Desk, as the administrator: it checks each file before it goes in"), GREEN),
                "root": (_("only the administrator"), None),
                "anybody": (_("any program of yours: zypper offers a package put there like those of the other "
                              "repositories"), ORANGE)}[who]
            self._kv(g, _("Who can write it"), plain(text, color=color, muted=color is None))
        # does it answer
        res = page.health.get("zypper:" + r["alias"])
        ans = page.answer_text(res, page.published.get(r["alias"]) if r["enabled"] else None)
        if not res and not r["enabled"]:  # a disabled one is only asked with "Check the addresses"
            ans = _("not checked yet")
        dot = {"ok": GREEN, "fail": RED}.get((res or {}).get("state"), GREY)
        self._kv(g, _("Answers"), plain("● " + ans, color=dot if res else None, muted=not res),
                 (res or {}).get("detail") or "")
        later = _("Ticking or unticking it prepares the change in the bar at the bottom.")
        ref = QCheckBox(_("zypper refreshes it by itself"))
        ref.setChecked(bool(auto))
        ref.setToolTip(tip_text(why or _("zypper refreshes “{name}” by itself before it installs or updates.").format(
            name=r["name"]) + " " + later))
        ref.toggled.connect(lambda v: page.queue_change(r, "autorefresh", v))
        ref.setEnabled(not removing and not why)
        ref.setProperty("keep_as", "autorefresh")
        self._kv(g, pgettext("source field", "Refresh"), ref)
        keep = QCheckBox(_("Keep the packages it downloads"))
        keep.setChecked(bool(o.get("keeppackages", r["keeppackages"])))
        keep.setToolTip(tip_text(_("zypper keeps the packages it downloads from “{name}” instead of deleting them after "
                          "installing.").format(name=r["name"]) + " " + later))
        keep.toggled.connect(lambda v: page.queue_change(r, "keeppackages", v))
        keep.setEnabled(not removing)
        keep.setProperty("keep_as", "keeppackages")
        self._kv(g, pgettext("source field", "Packages"), keep)
        self._kv(g, _("In zypper"), plain(f"{r['name']} · {r['alias']}", muted=True, selectable=True),
                 _("Its name and its alias, as zypper knows it."))
        if r["service"]:
            self._kv(g, _("Service"), plain(_("{service}: the service sets it, and adds it again when it is "
                                              "refreshed").format(service=r["service"]), muted=True))
        lay.addStretch(1)

    def _repo_contents(self, lay, r):
        """Every package of it, enabled or not, from the list of it that there is here (repocontents)."""
        said = muted(_("Reading what it has…"))
        find = QLineEdit()
        find.setPlaceholderText(_("Search in {repo}").format(repo=sd.title_of(r)))
        find.setAccessibleName(find.placeholderText())
        find.setClearButtonEnabled(True)
        find.addAction(icon("edit-find"), QLineEdit.ActionPosition.LeadingPosition)
        mine = QCheckBox(_("Only what you have from here"))
        lst = QTreeWidget()
        lst.setAccessibleName(_("What it has"))
        lst.setHeaderLabels([_("Package"), _("Version"), _("You have")])
        lst.setRootIsDecorated(False)
        lst.setUniformRowHeights(True)
        lst.header().setStretchLastSection(False)
        lst.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        lst.header().setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        row = QHBoxLayout()
        row.addWidget(find, 1)
        row.addWidget(mine)
        get = button(_("See what it has"), "download", None)
        get.setToolTip(tip_text(_("Downloads its list of packages to your folder and shows it. “{name}” stays as it is, zypper "
                         "does not use that copy, and no password is needed.").format(name=r["name"])))

        def chosen():
            it = lst.currentItem()
            return it.data(0, Qt.ItemDataRole.UserRole) if it is not None else ""

        def open_it(name=None):
            self.ctx.show_repo(r, chosen() if name is None else name)
        title = sd.title_of(r)  # the words of every button that takes you to Programs
        show = button(_("Show {name} in Programs").format(name=amp(title)) if len(title) <= 20 else
                      _("Show in Programs"), "go-next", lambda: open_it())
        show.setToolTip(tip_text(_("Opens Programs with everything “{name}” has, and the package you chose: what each one is, "
                          "its size, its web site. It changes nothing.").format(name=r["name"])))
        lst.itemDoubleClicked.connect(lambda it, _col: it.data(0, Qt.ItemDataRole.UserRole) and open_it(
            it.data(0, Qt.ItemDataRole.UserRole)))
        for key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):  # the same with the keyboard (it only shows)
            QShortcut(QKeySequence(key), lst, activated=lambda: chosen() and open_it(),
                      context=Qt.ShortcutContext.WidgetShortcut)
        lay.addWidget(said)
        lay.addLayout(row)
        lay.addWidget(lst, 1)
        lay.addWidget(get, 0, Qt.AlignmentFlag.AlignLeft)
        lay.addWidget(show, 0, Qt.AlignmentFlag.AlignLeft)
        lay.addStretch(0)
        page, data = self.page, {}
        typing = self.sought.get("typing") and self.sought.get("alias") == r["alias"]
        parts = [find, mine, lst, show]

        def fill():
            t = find.text().strip().lower()
            got = [d for d in data["packages"] if (not mine.isChecked() or d.get("from_here")) and
                   (not t or t in d["name"].lower() or t in d["summary"].lower())]
            lst.clear()
            for d in got[:PACKAGES_SHOWN]:
                have = d["installed"]
                it = QTreeWidgetItem(lst, [d["name"], d["best"]["edition"], "" if not have else "✓" if d["from_here"] else
                                           _("from elsewhere")])
                it.setToolTip(0, tip_text(d["summary"]))
                it.setData(0, Qt.ItemDataRole.UserRole, d["name"])
            if len(got) > PACKAGES_SHOWN:
                QTreeWidgetItem(lst, [_("…and {n} more.").format(n=len(got) - PACKAGES_SHOWN)]).setFirstColumnSpanned(True)
            lst.resizeColumnToContents(2)
            lst.resizeColumnToContents(1)
            lst.setColumnWidth(1, min(lst.columnWidth(1), 190))

        def loaded(res, err):
            if not shiboken6.isValid(said):
                return
            for w in parts:
                w.setVisible(bool(res))
            if get.hasFocus():  # it goes: the keyboard on what came, not on whatever is next
                (find if res else self.tabs.tabBar()).setFocus()
            elif res and typing and self.page.window().focusWidget() in (None, self.page):
                find.setFocus()  # you were typing in it when the page was read again (focuskeep: the page has it)
            folder = repocontents.is_folder(r)
            get.setVisible(not res and not err and not folder)
            data["asked"] = False
            get.setText(_("See what it has"))
            if not res:
                if err:
                    said.setText(_("Its list could not be read: {error}").format(error=err))
                elif folder:
                    said.setText(_("zypper has no list of this folder. Enable it and refresh it to see what it has."))
                elif r["enabled"]:
                    said.setText(_("zypper has no list of this repository yet: it makes one when it refreshes it. "
                                   "Zypp Desk can read it from its address now, and no password is needed."))
                else:
                    said.setText(_("zypper has no list of this repository, because it is disabled. Zypp Desk can read "
                                   "it from its address: it stays disabled, zypper does not use it, and no password "
                                   "is needed."))
                return
            data.update(res)
            n = sum(1 for d in res["packages"] if d.get("from_here"))
            when = QLocale().toString(QDateTime.fromSecsSinceEpoch(int(res["when"])).date(), QLocale.FormatType.ShortFormat)
            said.setText(" · ".join([ngettext("{n} package", "{n} packages", len(res["packages"])).format(
                n=QLocale().toString(len(res["packages"]))), ngettext("you have {n} from here", "you have {n} from here", n)
                .format(n=n) if n else _("you have none from here"), _("list of {date}").format(date=when)]))
            fill()
        if self.sought.get("alias") == r["alias"]:  # the page was read again: what you were looking for stays
            find.setText(self.sought["text"])
            mine.setChecked(self.sought["mine"])
        else:
            self.sought.update(alias=r["alias"], text="", mine=False)
        self.sought["field"] = find

        def look():
            self.sought.update(alias=r["alias"], text=find.text(), mine=mine.isChecked())
            fill()
        find.textChanged.connect(lambda _t: look())
        mine.toggled.connect(lambda _on: look())

        def ask():
            if data.get("asked"):
                return
            data["asked"] = True  # (not disabled: the keyboard would go to the next control)
            get.setText(_("Reading…"))
            said.setText(_("Downloading its list…"))
            run_async(lambda: repocontents.download(r) and repocontents.packages(r), on_done=loaded)
        get.clicked.connect(ask)
        for w in parts + [get]:
            w.hide()
        run_async(repocontents.packages, r, on_done=loaded)

    def _repo_key(self, lay, r):
        page = self.page
        if page.keys is None:
            lay.addWidget(muted(_("Reading the keys…")))
            lay.addStretch(1)
            return
        k = page.key_of.get(r["alias"])
        if k is None:
            lay.addWidget(muted(_("No key of yours signs the data of this repository that zypper keeps.")
                                if r["enabled"] else
                                _("zypper does not read a disabled repository: its key is not known.")))
            lay.addWidget(link(_("Import a signing key…"), page.import_key,
                               _("Get a key from a web address, a file or its fingerprint and look at it first. Its "
                                 "import is prepared in the bar at the bottom.")), 0, Qt.AlignmentFlag.AlignLeft)
            lay.addStretch(1)
            return
        kp = self.ctx.pages.get("keys")
        if kp is None:
            from .keys import key_title
            lay.addWidget(plain(key_title(k), bold=True))
            lay.addStretch(1)
            return
        from .keys import KeyDetails

        class _Key(KeyDetails):
            def show_key(self, key):
                super().show_key(key)
                self.prep_line.hide()  # the grey line under the card's own buttons says it already
        view = _Key(kp, None)
        view.show_key(k)
        lay.addWidget(view, 1)
        lay.addWidget(link(_("All the keys in Signing keys ›"), lambda: page.open_keys(k.get("fpr")),
                           _("Opens Signing keys with this key chosen. It changes nothing.")),
                      0, Qt.AlignmentFlag.AlignLeft)

    def _new_repo(self, row):
        page, a = self.page, row["action"]
        name = a.opts.get("name") or a.target
        self._top("repository|list-add", name, _("Prepared: to be added"), "", BLUE)
        keep = button(_("Do not add it"), "edit-undo", lambda: page.discard(a))
        keep.setToolTip(_("Takes it out of the prepared changes: the repository is not added."))
        self._buttons([keep], PREPARES())
        g = self._grid(self.v)
        self._kv(g, _("Address"), ElidedLabel(a.opts.get("url") or ""))
        if a.opts.get("priority"):
            self._kv(g, _("Priority"), str(a.opts["priority"]))
        self._kv(g, _("In zypper"), plain(a.target, muted=True, selectable=True))
        cmd = plain(commands_of([a]), muted=True, selectable=True, font=mono())
        self.v.addWidget(cmd)
        self.v.addStretch(1)

    # ------------------------------------------------------------ a Flatpak remote
    def _remote(self, row):
        page, m = self.page, row["remote"]
        self._top("flatpak-discover|application-vnd.flatpak.ref", m["title"],
                  _("Flatpak remote · {where}").format(where=sd.installations_text(m)))
        for rm in m["installations"]:
            inst = rm["installation"]
            line = QWidget(self.body)
            h = QHBoxLayout(line)
            h.setContentsMargins(0, 0, 0, 0)
            h.setSpacing(6)
            what = _("For everybody (system)") if inst == "system" else _("Only for you (user)")
            state = _("enabled") if rm.get("enabled") else _("disabled")
            h.addWidget(plain(f"{what} · {state}", bold=True), 1)
            flag = "--disable" if rm.get("enabled") else "--enable"
            tog = button(_("Disable…") if rm.get("enabled") else _("Enable…"), None,
                         lambda _c=False, x=rm: page.remote_toggle(x))
            tog.setToolTip(_("Asks first, then changes it at once.") + "\n" +
                           Step("flatpak", ["remote-modify", flag, f"--{inst}", rm["name"]]).display())
            rem = button(_("Remove…"), "edit-delete", lambda _c=False, x=rm: page.remote_remove(x))
            rem.setToolTip(_("Asks first (it says what came from it), then removes it at once.") + "\n" +
                           Step("flatpak", ["remote-delete", f"--{inst}", "--", rm["name"]]).display())
            h.addWidget(self.for_menu(tog, what))
            h.addWidget(self.for_menu(rem, what))
            self.v.addWidget(line)
        self.v.addWidget(muted(AT_ONCE(), self.body))
        self._make_tabs("remote", [(_("Information"), lambda lay: self._remote_info(lay, m)),
                                   (_("Apps from here"), lambda lay: self._remote_apps(lay, m))])
        self._bottom_link(_("All of Flatpak ›"), page.open_flatpak,
                          _("Opens Flatpak at its remotes: add, enable and remove them, and the apps they bring."))

    def _remote_info(self, lay, m):
        page = self.page
        g = self._grid(lay)
        addr = ElidedLabel(m["url"])
        addr.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self._kv(g, _("Address"), addr)
        self._kv(g, _("Name"), plain(m["name"], selectable=True))
        self._kv(g, _("Installation"), sd.installations_text(m))
        opts = " ".join(x.get("options") or "" for x in m["installations"])
        self._kv(g, _("Signatures"), plain(_("no: Flatpak does not check its signatures"), color=ORANGE)
                 if "no-gpg-verify" in opts else plain(_("yes ✓"), color=GREEN))
        res = page.remote_health(m)
        dot = {"ok": GREEN, "fail": RED}.get((res or {}).get("state"), GREY)
        self._kv(g, _("Answers"), plain("● " + page.answer_text(res, None), color=dot if res else None,
                                        muted=not res), (res or {}).get("detail") or "")
        lay.addStretch(1)

    def _remote_apps(self, lay, m):
        msg = muted(_("Looking for the apps and runtimes that came from it…"))
        lay.addWidget(msg)
        lst = QListWidget()
        lst.setAccessibleName(_("Apps from here"))
        lst.hide()
        lay.addWidget(lst, 1)
        holder = self.body

        def done(rows):
            try:
                if holder is not self.body:
                    return  # another card is shown now
            except RuntimeError:
                return
            if rows is None:
                msg.setText(_("Flatpak could not be asked."))
                return
            apps = [x for x in rows if x.get("kind") == "app"]
            msg.setText(_("From it: apps {n} · runtimes {m}").format(n=len(apps), m=len(rows) - len(apps))
                        if rows else _("Nothing you have came from it."))
            for x in sorted(rows, key=lambda x: (x.get("kind") != "app", (x.get("name") or "").lower())):
                it = QListWidgetItem((x.get("name") or x.get("application") or "") +
                                     ("" if x.get("kind") == "app" else "   " + _("(runtime)")))
                it.setToolTip(x.get("application") or "")
                lst.addItem(it)
            lst.setVisible(bool(rows))
        self.page.remote_apps(m, done)
        lay.addStretch(0)

    # ------------------------------------------------------------ programs from the web
    def _web(self, row):
        page, name, s = self.page, row["package"], row.get("source")
        installed = page.installed_version(name)
        if s is None:
            folder = page.local.get(name, "")
            self._top("application-x-rpm|package-x-generic", name,
                      _("Program from the web · not followed yet"),
                      _("Installed from {folder}.").format(folder=sd.host_of("dir:" + folder)) if folder else "",
                      GREY)
            follow = button(_("Follow it…"), "list-add", lambda: page.web_follow(name))
            follow.setToolTip(_("Say where {name} is published, so that Zypp Desk looks for its new versions. Nothing "
                                "is downloaded or installed now.").format(name=name))
            self._buttons([follow])
            self.v.addWidget(muted(_("zypper cannot know about new versions of a program you installed from a file. "
                                     "Say where it is published (GitHub, a fixed address or a download page), or "
                                     "“Do not follow it” if it does not come from the web."), self.body))
            g = self._grid(self.v)
            if installed:
                self._kv(g, _("Installed"), installed)
            self.v.addStretch(1)
            self._bottom_link(_("All of Programs from the web ›"), lambda: page.open_web(name),
                              _("Opens Programs from the web with {name} chosen.").format(name=name))
            return
        from .websources import KIND_SHORT
        kind = s.get("type", "github")
        where = KIND_SHORT.get(kind, "") + (" · " + websources.origin_text(s).removeprefix("github.com/")
                                            if kind != "manual" else "")
        self._top("application-x-rpm|package-x-generic", name, _("Program from the web · {where}").format(where=where))
        buttons = []
        if kind != "manual":
            look = button(_("Look for a new version"), "view-refresh", lambda: page.web_check(s))
            look.setToolTip(_("Asks where {name} is published for its latest version. Nothing is downloaded.")
                            .format(name=name))
            look.setProperty("keep_as", "web-check")  # (the card is made anew while it looks and when it has looked)
            buttons.append(look)
        edit = button(_("Edit…"), "document-edit", lambda: page.web_edit(s))
        edit.setToolTip(_("Change where {name} is published and the folder its new versions go to.").format(name=name))
        buttons.append(edit)
        stop = button(_("Forget…") if kind == "manual" else _("Stop following…"), "list-remove",
                      lambda: page.web_forget(s))
        stop.setToolTip((_("Zypp Desk forgets what you wrote about {name}, after a question. Nothing is uninstalled.")
                         if kind == "manual" else
                         _("Zypp Desk stops looking for new versions of {name}, after a question. Nothing is "
                           "uninstalled.")).format(name=name))
        buttons.append(stop)
        self._buttons(buttons)
        found = page.web_found.get(name)
        if found is not None:
            self._web_found(s, found)
        g = self._grid(self.v)
        if kind == "github":
            self._kv(g, _("GitHub project"), plain(s.get("repo") or "", selectable=True))
            if s.get("tag_prefix"):
                self._kv(g, _("Only tags that start with"), plain(s["tag_prefix"], selectable=True, font=mono()))
        elif kind == "url":
            self._kv(g, _("Download address"), ElidedLabel(s.get("url") or ""))
        elif kind == "page":
            self._kv(g, _("Download page"), ElidedLabel(s.get("page") or ""))
        else:
            self._kv(g, _("Note"), plain(s.get("note") or "", selectable=True))
        if kind != "manual":
            self._kv(g, _("Download into"), plain(s.get("folder") or "", selectable=True))
        self._kv(g, _("Installed"), installed or _("not installed"))
        self.v.addStretch(1)
        self._bottom_link(_("All of Programs from the web ›"), lambda: page.open_web(name),
                          _("Opens Programs from the web with {name} chosen: what was found, the folder, old versions "
                            "and bridge packages.").format(name=name))

    def _web_found(self, s, f):
        page, name = self.page, s["package"]
        if f.get("busy"):
            self.v.addWidget(plain(_("Looking…"), muted=True))
            return
        text, color = page.web_status(s, f)
        line = QWidget(self.body)
        h = QHBoxLayout(line)
        h.setContentsMargins(0, 0, 0, 0)
        latest = f.get("version") or ""
        h.addWidget(plain(text + (" · " + _("latest: {version}").format(version=latest) if latest else ""),
                          color=color), 1)
        if page.web_worth(s, f):
            get = button(_("Prepare version {version}").format(version=latest) if latest else
                         _("Prepare the new version"), "download", lambda: page.web_get(name))
            get.setToolTip(_("Downloads the file, checks it and prepares its installation in the bar at the bottom "
                             "(it may ask first). Nothing is installed until you confirm it."))
            h.addWidget(self.for_menu(get))
        self.v.addWidget(line)

    def _web_all(self, row):
        page = self.page
        names = row.get("names") or []
        self._top("internet-web-browser", _("Programs from the web"),
                  ngettext("{n} program installed from a file downloaded from the web",
                           "{n} programs installed from a file downloaded from the web", len(names)).format(
                      n=len(names)))
        self.v.addWidget(muted(_("zypper cannot know about their new versions. Zypp Desk looks for them where each "
                                 "one is published, downloads them, checks them and prepares them."), self.body))
        add = button(_("Follow a program…"), "list-add", lambda: page.web_follow(None))
        add.setToolTip(_("Choose an installed program and say where it is published (GitHub, a fixed address or a "
                         "download page). Nothing is downloaded or installed now."))
        check = button(_("Check all now"), "view-refresh", page.web_check_all)
        check.setToolTip(_("Look again for new versions of every program you follow. Nothing is downloaded."))
        folder = button(_("Change the folder…"), "folder-open", page.web_change_folder)
        folder.setToolTip(_("Choose another folder for the new versions of the programs from the web."))
        tidy = button(_("Tidy up old versions…"), "edit-clear-history", page.web_tidy)
        tidy.setToolTip(_("Look in the folder for old versions of the programs and choose which files to move to the "
                          "trash, at once. The version you have installed always stays."))
        self._buttons([add, check, folder, tidy])
        self.v.addWidget(plain(", ".join(names), selectable=True))
        self.v.addWidget(self.for_menu(link(_("Show them one by one ›"), lambda: page.set_filter("web"),
                                            _("The list shows each program from the web.")), "link"),
                         0, Qt.AlignmentFlag.AlignLeft)
        self.v.addStretch(1)
        self._bottom_link(_("All of Programs from the web ›"), lambda: page.open_web(None),
                          _("Opens Programs from the web: what was found for each program, the folder, old versions and "
                            "bridge packages."))

    # ------------------------------------------------------------ a service
    def _service(self, row):
        page, s = self.page, row["service"]
        self._top("network-server", s["name"], _("Service · its provider keeps a list of repositories up to date"))
        flag = "--disable" if s["enabled"] else "--enable"
        tog = button(_("Disable…") if s["enabled"] else _("Enable…"), None, lambda: page.service_toggle(s))
        tog.setToolTip(_("Asks first, then changes it at once, with its repositories.") + "\n" +
                       Step("zypper", ["modifyservice", flag, "--", s["alias"]]).display())
        ref = button(_("Refresh the services"), "view-refresh", page.refresh_services)
        ref.setToolTip(_("Asks every service for its list of repositories again, now. It needs the administrator "
                         "password.") + "\n" + Step("zypper", ["-n", "-v", "refresh-services"]).display())
        self._buttons([tog, ref], AT_ONCE())
        g = self._grid(self.v)
        addr = ElidedLabel(s.get("url") or "")
        addr.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self._kv(g, _("Address"), addr)
        self._kv(g, _("Type"), s.get("type") or "")
        self._kv(g, pgettext("source field", "Refresh"), _("by itself") if s.get("autorefresh") else
                 _("only when you ask"))
        by_alias = {r["alias"]: r for r in page.repos}
        names = [sd.title_of(by_alias[a]) if a in by_alias else a for a in s.get("repos") or []]
        self._kv(g, ngettext("{n} repository", "{n} repositories", len(names)).format(n=len(names)),
                 plain("\n".join(names), selectable=True))
        self.v.addStretch(1)
        self._bottom_link(_("All of Services ›"), lambda: page.open_services(s["alias"]),
                          _("Opens the table of Services."))


def later(fn):
    QTimer.singleShot(0, fn)
