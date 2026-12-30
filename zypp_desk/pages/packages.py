# SPDX-License-Identifier: GPL-3.0-or-later
"""Packages: search with every zypper option, the package card, and preparing changes in the bar at the bottom."""


from PySide6.QtCore import QEvent, QSize, Qt, QTimer
from PySide6.QtGui import QBrush, QColor, QIcon
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLineEdit, QMenu, QSizePolicy, QTabBar,
                               QToolButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from ..wheelguard import guard as wheel_guard
from .. import appicons, backend, devel, question
from ..i18n import _, ngettext, pgettext
from ..style import BLUE, GREEN, ORANGE, RED, dot, ink
from ..tasks import run_async
from ..txqueue import Action, TxQueue
from ..ui import (Card, FitCombo, PAGE_MARGINS, Page, RoomSplitter, button, error_box, icon, info_box, muted, rich_tip,
                  tool)
from .markbar import MarkBar, amp, is_checked
from .pkgdetails import PackageDetails

KIND_LABELS = [("package", _("Packages")), ("pattern", _("Patterns")), ("patch", _("Patches")),
               ("product", _("Products")), ("srcpackage", _("Source packages"))]
STATUS_LABELS = [("all", _("Any status")), ("installed", _("Installed")), ("not-installed", _("Not installed"))]
SEARCH_ROOM = 130  # pixels of the search field, before "Search" gives way to its icon (_fit_line)
# the lists, as tabs over the list of packages: "" is the search typed above
LIST_KEYS = ("", "orphaned", "unneeded", "recommended", "suggested", "retracted")


class OptionsButton(QToolButton):
    """"Search in ▾": its text when there is room, only its icon and ▾ in a narrow window (the tooltip says the
    rest). Its size hint is always the one with the text, so that the window never widens for it."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)  # a tool button is Fixed: it may shrink
        self._probes = {}
        for st in (Qt.ToolButtonStyle.ToolButtonTextBesideIcon, Qt.ToolButtonStyle.ToolButtonIconOnly):
            b = QToolButton()  # never shown: only measured
            b.setToolButtonStyle(st)
            b.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
            self._probes[st] = b

    def setIcon(self, ic):
        super().setIcon(ic)
        for b in self._probes.values():
            b.setIcon(ic)

    def setMenu(self, menu):
        super().setMenu(menu)
        for b in self._probes.values():
            b.setMenu(menu)

    def setText(self, text):
        super().setText(text)
        for b in self._probes.values():
            b.setText(text)
        self.updateGeometry()
        self._fit()

    def _probe_hint(self, st):
        b = self._probes[st]
        b.ensurePolished()
        return b.sizeHint()

    def sizeHint(self):
        return self._probe_hint(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)

    def minimumSizeHint(self):
        return self._probe_hint(Qt.ToolButtonStyle.ToolButtonIconOnly)

    def keep_room_for(self, partner):
        """In a row with `partner` (the search field, which takes the stretch): the text only while the field keeps
        its minimum width; otherwise only the icon, as narrow as that, and the field takes the rest (a button left
        wide with only its icon made the field narrower than it, in French)."""
        self._partner = partner
        partner.installEventFilter(self)

    def eventFilter(self, obj, ev):
        if obj is getattr(self, "_partner", None) and ev.type() == QEvent.Type.Resize:
            QTimer.singleShot(0, self, self._fit)
        return False

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        self._fit()

    def _fit(self):
        text_w = self.sizeHint().width()
        partner = getattr(self, "_partner", None)
        if partner is not None:
            text = self.width() + partner.width() - text_w >= max(partner.minimumWidth(), 60)
            want = 16777215 if text else self.minimumSizeHint().width()  # (QWIDGETSIZE_MAX)
            if self.maximumWidth() != want:
                self.setMaximumWidth(want)
        else:
            text = self.width() >= text_w
        st = Qt.ToolButtonStyle.ToolButtonTextBesideIcon if text else Qt.ToolButtonStyle.ToolButtonIconOnly
        if st != self.toolButtonStyle():
            self.setToolButtonStyle(st)


class PackagesPage(Page):
    key = "packages"
    title = _("Packages")
    icon_name = "package-x-generic"

    def __init__(self, ctx, parent=None):
        super().__init__(ctx, parent)
        self.results = []
        self.search_id = 0
        self._last_special = None  # the list shown last (orphaned, unneeded…), None for a search by name
        self._searched_once = False
        self._reselect = None  # after looking again: the package that was selected stays selected
        self.locked_names = set()
        self.updates = {}
        self.desktop = {}
        self._icons = {}

        self.term = QLineEdit(self)
        self.term.setPlaceholderText(_("Search packages, for example vlc"))
        self.term.setClearButtonEnabled(True)
        # with "Search in ▾", the combos and the buttons beside it: 940 px in Catalan, 1,020 in French
        self.term.setMinimumWidth(92)
        self.term.returnPressed.connect(self.search)
        self.kind = FitCombo(self)
        for k, label in KIND_LABELS:
            self.kind.addItem(label, k)
        self.status = FitCombo(self)
        for k, label in STATUS_LABELS:
            self.status.addItem(label, k)
        self.repo = FitCombo(self)
        self.repo.addItem(_("All repositories"), "")
        wheel_guard(self.kind, self.status, self.repo)  # (the wheel over them, passing by, changes no filter)
        # the combos give way when the window is narrow (a long repository name, German words): the whole
        # text is in the open list and in the tooltip
        for combo in (self.kind, self.status, self.repo):
            combo.setToolTip(combo.currentText())
            combo.currentTextChanged.connect(lambda _t: self._fit_line())
        self.search_btn = button(_("Search"), "edit-find", self.search)
        self.search_btn.setToolTip(_("Look for this text in your repositories, with the options of “Search in” "
                                     "(zypper search). It only shows: nothing is installed or removed."))
        self.online_btn = button(_("Search online…"), "internet-services", self.search_online)
        self.online_btn.setToolTip(_("Look for it in the openSUSE Build Service, in Fedora COPR and on Flathub"))

        top = self._line = QHBoxLayout()
        self.term.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)  # what the others leave
        # (only the field stretches: Qt gives a widget with a stretch its least width first, not what it asks for)
        top.addWidget(self.term, 1)
        for w in (self.kind, self.status, self.repo, self.search_btn, self.online_btn):
            top.addWidget(w)

        # where and how to look: a menu beside the field (in the window's tone: a ✓ on each option chosen)
        self.opts_btn = OptionsButton(self)
        self.opts_btn.setIcon(icon("view-filter", "edit-find"))
        menu = QMenu(self.opts_btn)
        always = menu.addAction(_("Name (always)"))
        always.setCheckable(True)
        always.setChecked(True)
        always.setEnabled(False)
        self.chips = {}  # key → the menu's checkable action (the options of zypper search)
        for key, label, tip in (
                ("descriptions", _("Summary and description"),
                 _("Also look in the summary and the description, not only the name")),
                ("provides", _("Provides"), _("Packages that provide this name (a library, a command, a capability)")),
                ("requires", _("Requires"), _("Packages that need this name")),
                ("recommends", _("Recommends"), _("Packages that recommend this name")),
                ("files", _("Files"), _("Packages that contain a file with this name or path")),
                ("exact", _("Exact match"), _("Only the exact name, not names that contain it")),
                ("case", _("Case-sensitive"), _("Tell capitals and small letters apart"))):
            if key == "exact":
                menu.addSeparator()
            a = menu.addAction(label)
            a.setCheckable(True)
            a.setToolTip(tip)
            a.toggled.connect(self._option_changed)
            self.chips[key] = a
        menu.setToolTipsVisible(True)
        self.opts_btn.setMenu(menu)
        self._show_options()
        top.insertWidget(1, self.opts_btn)
        self.opts_btn.keep_room_for(self.term)

        # the lists are other ways to see the list of packages: tabs over it, the first one is the search
        tips = {"": _("What you looked for above."),
                "orphaned": _("Show the orphaned packages: installed, but in no repository (zypper packages "
                              "--orphaned). It only shows them."),
                "unneeded": _("Show the unneeded packages: nothing requires them any more (zypper packages "
                              "--unneeded). It only shows them."),
                "recommended": _("Show the recommended packages that are not installed (zypper packages "
                                 "--recommended). It only shows them."),
                "suggested": _("Show the suggested packages that are not installed (zypper packages --suggested). "
                               "It only shows them."),
                "retracted": _("Show the installed packages that their vendor retracted: an update that turned out "
                               "to be bad (zypper search marks them with an R). It only shows them.")}
        labels = {"": pgettext("list", "Search"), "orphaned": _("Orphaned"), "unneeded": _("Unneeded"),
                  "recommended": _("Recommended"), "suggested": _("Suggested"), "retracted": _("Retracted")}
        self.lists = QTabBar(self)
        self.lists.setDocumentMode(True)
        self.lists.setExpanding(False)
        self.lists.setDrawBase(True)
        self.lists.setElideMode(Qt.TextElideMode.ElideNone)
        self.lists.setUsesScrollButtons(True)  # a narrow window (German words): arrows, never a wider window
        for i, key in enumerate(LIST_KEYS):
            self.lists.addTab(labels[key])
            self.lists.setTabToolTip(i, tips[key])
        self.lists.currentChanged.connect(self._list_chosen)
        self.lists.tabBarClicked.connect(self._list_clicked)

        self.info = muted("", self)  # it can be long ("Not found…", "… still needed"): two lines, not a wider window
        # mark several and do the same with all of them
        self.mark_all_btn = tool(_("Tick all"), "edit-select-all", self.toggle_mark_all)
        self._mark_all_tip = _("Tick every package in the list, to do the same with all of them. Nothing changes "
                               "until you choose what to do with them.")
        self.mark_all_btn.setToolTip(self._mark_all_tip)
        self.mark_all_btn.setVisible(False)

        self.tree = QTreeWidget(self)
        self.tree.setHeaderLabels([_("Status"), _("Name"), _("Summary"), _("Version"), _("Repository")])
        self.tree.setRootIsDecorated(False)
        self.tree.setAlternatingRowColors(True)
        self.tree.setUniformRowHeights(True)
        self.tree.setIconSize(QSize(22, 22))
        self.tree.setSortingEnabled(True)
        self.tree.sortByColumn(1, Qt.SortOrder.AscendingOrder)
        self.tree.currentItemChanged.connect(lambda cur, _prev: self.show_details(cur))
        self.tree.setColumnWidth(0, 125)
        self.tree.setColumnWidth(1, 200)
        self.tree.setColumnWidth(2, 250)
        self.tree.setColumnWidth(3, 150)

        self.details = PackageDetails(self, ctx, self)
        self.markbar = MarkBar(self.mark_action, self.unmark_all, self, to_queue=True)
        left = QWidget(self)
        lv = QVBoxLayout(left)
        lv.setContentsMargins(0, 0, 0, 0)
        lv.setSpacing(6)
        lv.addWidget(self.tree, 1)
        lv.addWidget(self.markbar)
        self._mark_timer = QTimer(self)  # "Mark all" ticks hundreds of rows: count them once
        self._mark_timer.setSingleShot(True)
        self._mark_timer.timeout.connect(self._update_markbar)
        self.tree.itemChanged.connect(lambda _it, col: col == 0 and self._mark_timer.start(0))
        # the list and the package card, each in a card, as in Updates (B1)
        self.tree.setFrameShape(QFrame.Shape.NoFrame)
        lc = Card(None, self)
        lc.lay.setContentsMargins(12, 10, 12, 10)
        lc.lay.addWidget(left)
        dc = Card(None, self)
        dc.lay.setContentsMargins(10, 12, 12, 10)
        dc.lay.addWidget(self.details)
        split = RoomSplitter(Qt.Orientation.Horizontal, self)
        split.addWidget(lc)
        split.addWidget(dc)
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 2)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(*PAGE_MARGINS)
        lay.addLayout(top)
        info_row = QHBoxLayout()  # the lists' tabs, how many were found, "Mark all"
        info_row.addWidget(self.lists, 0, Qt.AlignmentFlag.AlignBottom)
        self.info.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        info_row.addWidget(self.info, 1)
        info_row.addWidget(self.mark_all_btn)
        lay.addLayout(info_row)
        lay.addWidget(split, 1)

        # the queue changes often (and in bursts): repaint once, later, and only if this page is in front
        self._status_timer = QTimer(self)
        self._status_timer.setSingleShot(True)
        self._status_timer.timeout.connect(self.update_statuses)
        ctx.queue.changed.connect(self._queue_changed)
        # details are asked for only when the selection stops moving (arrow keys would start dozens of queries)
        self._details_timer = QTimer(self)
        self._details_timer.setSingleShot(True)
        self._details_timer.setInterval(200)
        self._details_timer.timeout.connect(lambda: self._load_details(self.tree.currentItem()))
        self._statuses_stale = False
        self._dots = {}
        self._make_more()

    # ------------------------------------------------------------ the header: More ▾
    def _make_more(self):
        """"More ▾" in the header: the -devel or the -debuginfo packages of what you have, prepared (a question
        first). Made once, without a parent: the window takes it away and puts it back with the page (as
        Repositories does with its own). Never show() or hide() it while it has no parent."""
        more = QToolButton()
        more.setText(_("More"))
        more.setIcon(icon("application-menu", "overflow-menu", "open-menu-symbolic"))
        more.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        more.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self._more_tip = _("Less common actions on packages: the -devel or the -debuginfo packages of what you have")
        more.setToolTip(self._more_tip)
        menu = QMenu(more)
        menu.setToolTipsVisible(True)
        self.a_devel = menu.addAction(icon("list-add"), _("Prepare the -devel packages of what you have…"),
                                      lambda: self.queue_extras("devel"))
        self.a_devel.setToolTip(_("Looks in your repositories for the -devel package of every package you have (for "
                                  "example glibc-devel for glibc): the files to build programs that use it. A "
                                  "question says how many first; then they are prepared in the bar at the bottom "
                                  "(zypper install). Nothing is installed until you press “Do it now…”."))
        self.a_debuginfo = menu.addAction(icon("list-add"),
                                          _("Prepare the -debuginfo packages of what you have…"),
                                          lambda: self.queue_extras("debuginfo"))
        self.a_debuginfo.setToolTip(_("Looks in your repositories for the -debuginfo package of the same version of "
                                      "every package you have: what a debugger (gdb) or a crash report needs. A "
                                      "question says how many first; then they are prepared in the bar at the bottom "
                                      "(zypper install). They are usually in a repository of their own (repo-debug), "
                                      "disabled until you enable it."))
        more.setMenu(menu)
        self.b_more = more
        self._extras_busy = False
        self._more_flash = QTimer(self)  # "Prepared ✓" for a moment after the question's yes
        self._more_flash.setSingleShot(True)
        self._more_flash.setInterval(1600)
        self._more_flash.timeout.connect(lambda: self.b_more.setText(_("More")))

    def header_actions(self):
        return [self.b_more]

    @staticmethod
    def _extras_title(kind):
        return {"devel": _("-devel packages"), "debuginfo": _("-debuginfo packages")}[kind]

    def queue_extras(self, kind):
        """Look for the -devel (or -debuginfo) packages of what you have; a question; with its yes, prepared."""
        if self._extras_busy:
            return
        self._extras_busy = True
        self.b_more.setEnabled(False)
        self.b_more.setText(_("Looking…"))
        self.b_more.setToolTip(_("Looking in your repositories for the {kind} packages of what you have…").format(
            kind="-" + kind))
        run_async(devel.find, kind, on_done=lambda res, err, k=kind: self._extras_found(k, res, err))

    def _extras_done(self):
        self._extras_busy = False
        self.b_more.setEnabled(True)
        self.b_more.setText(_("More"))
        self.b_more.setToolTip(self._more_tip)

    def _extras_found(self, kind, res, err):
        self._extras_done()
        title = self._extras_title(kind)
        if err:
            error_box(self, title, _("The search failed: {error}").format(error=str(err)[:300]))
            return
        if not res["targets"]:
            info_box(self, title, self._extras_none_text(res))
            return
        if self._ask_extras(res):
            with self.ctx.queue.batch():
                for target, name in zip(res["targets"], res["missing"]):
                    self.ctx.queue.add(Action("install", target, package=name))
            self.b_more.setText(_("Prepared ✓"))  # the press shows (the buttons' rules)
            self._more_flash.start()

    @staticmethod
    def _extras_none_text(res):
        """Why nothing is prepared, in words."""
        kind, matching, other, off = res["kind"], res["matching"], res["other"], res["off"]
        if kind == "debuginfo" and other:
            return ngettext("None of the same version as the package you have: {n} package you have has a "
                            "-debuginfo package only for another version. Update it first, and look again.",
                            "None of the same version as the packages you have: {n} packages you have have a "
                            "-debuginfo package only for another version. Update them first, and look again.",
                            len(other)).format(n=len(other))
        if matching:
            return ngettext("Nothing to add: the package you have with a {kind} package in your repositories "
                            "already has it.",
                            "Nothing to add: the {n} packages you have with a {kind} package in your repositories "
                            "already have it.", matching).format(n=matching, kind="-" + kind)
        if kind == "debuginfo":
            text = (_("Your enabled repositories have no -debuginfo packages.") if not res["available"] else
                    _("No package you have has a -debuginfo package in your enabled repositories."))
            if off:
                return text + " " + _("They are usually in a repository of their own, which is disabled: {names}. "
                                      "Enable it in Sources, refresh it, and look again.").format(
                    names=", ".join(off))
            return text + " " + _("They are usually in a repository of their own (for openSUSE, repo-debug): add "
                                  "or enable it in Sources, refresh it, and look again.")
        if not res["available"]:
            return _("Your enabled repositories have no -devel packages.")
        return _("No package you have has a -devel package in your enabled repositories.")

    def _extras_command(self, targets):
        """The command the queue will run for them (the queue's own code and settings), shortened: the names after
        the third are only "…"."""
        try:
            q = TxQueue(getattr(self.ctx.queue, "settings", None) or {})
            for t in targets[:3]:
                q.add(Action("install", t, package=t))
            cmd = "\n".join(st.display() for st in q.steps())
        except Exception:  # only information
            cmd = "zypper -n install -- " + " ".join(targets[:3])
        return cmd + (" …" if len(targets) > 3 else "")

    def _ask_extras(self, res):
        """The question of maqueta G: how many, their names folded, a warning (they can take a lot), the command.
        True with its yes. It only prepares them: not green."""
        kind, n, matching = res["kind"], len(res["targets"]), res["matching"]
        if kind == "devel":
            title = ngettext("Prepare the -devel package of {n} package?",
                             "Prepare the -devel packages of {n} packages?", n).format(n=n)
            lead = " ".join([
                ngettext("Of the packages you have, {n} has a -devel package in your repositories.",
                         "Of the packages you have, {n} have a -devel package in your repositories.",
                         matching).format(n=matching),
                ngettext("{n} of them is missing.", "{n} of them are missing.", n).format(n=n),
                _("They are the files to build programs that use their libraries.")])
            what = ngettext("{n} -devel package", "{n} -devel packages", n).format(n=n)
            detail = _("Only the ones that belong to a package you have.")
            warning = (_("It is a lot: it may take several GiB. If you only need a few, look for them in Programs.")
                       if n >= 20 else
                       _("With what they need, they may take a lot of room. If you only need a few, look for them "
                         "in Programs."))
            ic = "applications-development"
        else:
            title = ngettext("Prepare the -debuginfo package of {n} package?",
                             "Prepare the -debuginfo packages of {n} packages?", n).format(n=n)
            parts = [
                ngettext("Of the packages you have, {n} has a -debuginfo package in your repositories.",
                         "Of the packages you have, {n} have a -debuginfo package in your repositories.",
                         matching).format(n=matching),
                ngettext("{n} of them, of the same version as yours, is missing.",
                         "{n} of them, of the same version as yours, are missing.", n).format(n=n)]
            if res["other"]:
                k = len(res["other"])
                parts.append(ngettext("{n} more only has one for another version: update it first.",
                                      "{n} more only have one for another version: update them first.", k).format(n=k))
            parts.append(_("They let a debugger (gdb) or a crash report show where a program failed."))
            lead = " ".join(parts)
            what = ngettext("{n} -debuginfo package", "{n} -debuginfo packages", n).format(n=n)
            detail = _("Only the ones of the same version as the package you have.")
            warning = (_("It is a lot: -debuginfo packages are big, and these may take several GiB. If you only "
                         "need a few, look for them in Programs.") if n >= 20 else
                       _("-debuginfo packages are big: they may take a lot of room. If you only need a few, look "
                         "for them in Programs."))
            ic = "text-vnd.kde.kcrash-report|applications-development"
        yes = ngettext("Prepare {n} package", "Prepare {n} packages", n).format(n=n)
        return question.confirm(
            self, title, yes, window_title=self._extras_title(kind), icon_name=ic, lead=lead,
            items=[question.item(ic, what, detail, more=list(res["missing"]))], warning=warning,
            commands_=[self._extras_command(res["targets"])], queue=True, width=640)

    def _fit_line(self):
        """In a narrow window "Search" is only its icon: the lists beside it keep their whole words."""
        if not hasattr(self, "opts_btn"):
            return  # still being made
        b, words = self.search_btn, _("Search")
        full = b.sizeHint().width()
        if not b.text():
            full += b.fontMetrics().horizontalAdvance(words) + 6
        others = (self.opts_btn, self.kind, self.status, self.repo, self.online_btn)
        m = self.layout().contentsMargins()
        need = (full + sum(w.sizeHint().width() for w in others) + SEARCH_ROOM
                + self._line.spacing() * (len(others) + 1) + m.left() + m.right())
        text = words if need <= self.width() else ""
        if b.text() != text:
            b.setText(text)
            b.setAccessibleName(words)

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        self._fit_line()

    # ------------------------------------------------------------ search in ▾, the lists' tabs
    def _show_options(self):
        """The button says where it looks; its tooltip, everything chosen."""
        on = [k for k, a in self.chips.items() if a.isChecked()]
        if not on:
            text = _("Search in: name")
        elif on == ["descriptions"]:
            text = _("Search in: name and description")
        else:
            text = _("Search in: name + {n}").format(n=len(on))
        self.opts_btn.setText(text)
        chosen = [_("Name (always)")] + [self.chips[k].text() for k in on]
        self.opts_btn.setToolTip(rich_tip(_("Where and how the search looks"), ", ".join(chosen) + ".",
                                          notes=[_("Changing an option looks again at once.")]))
        # (a screen reader would read the tags of the tooltip)
        self.opts_btn.setAccessibleDescription(f"{', '.join(chosen)}. {_('Changing an option looks again at once.')}")

    def _option_changed(self, _on=False):
        self._show_options()
        if self._last_special is None and self.term.text().strip() and self._searched_once:
            self.search()  # the search on show follows the options

    def _list_clicked(self, index):
        """A click on the tab already open looks again (a list may have changed); another tab, _list_chosen."""
        if index == self.lists.currentIndex():
            self._list_chosen(index)

    def _list_chosen(self, index):
        key = LIST_KEYS[index] if 0 <= index < len(LIST_KEYS) else ""
        if key:
            self.search(special=key)
        elif self.term.text().strip():
            self.search()
        else:  # the search, with nothing typed yet
            self.search_id += 1
            self._last_special = None
            self.tree.clear()
            self.mark_all_btn.setVisible(False)
            self._update_markbar()
            self.info.setText("")
            self.details.clear(_("Type what you are looking for above."))
            self.term.setFocus()

    # ------------------------------------------------------------ data
    def reload(self):
        run_async(backend.repos, on_done=self._repos_loaded)
        run_async(backend.locks, on_done=self._locks_loaded)
        run_async(backend.list_updates, on_done=self._updates_loaded)
        self.search_again()

    def search_again(self):
        """After a change (Apply, the routine…): the same search or list again, so that a package just removed or
        installed shows as it is now, and nothing stays ticked. The selected package stays selected."""
        if not self._searched_once:
            return
        cur = self.tree.currentItem()
        d = cur.data(0, Qt.ItemDataRole.UserRole) if cur is not None else None
        self._reselect = d["name"] if d else None
        self.search(special=self._last_special)

    def _updates_loaded(self, updates, err):
        if err:
            return
        self.updates = {u["name"]: u for u in updates}
        self.update_statuses()

    def _updatable(self, d):
        # Qt hands back a copy of the dict stored in an item, so this is computed, never stored.
        return bool(d and d["installed"] and d["name"] in self.updates)

    def _repos_loaded(self, repos, err):
        if err:
            return
        cur = self.repo.currentData()
        self.repo.blockSignals(True)
        self.repo.clear()
        self.repo.addItem(_("All repositories"), "")
        for r in sorted((r for r in repos if r["enabled"]), key=lambda r: r["name"].lower()):
            self.repo.addItem(r["name"], r["alias"])
        i = self.repo.findData(cur)
        self.repo.setCurrentIndex(max(i, 0))
        self.repo.blockSignals(False)

    def _locks_loaded(self, locks, err):
        if not err:
            self.locked_names = {lk["name"] for lk in locks}
            self.update_statuses()

    def search(self, special=None):
        term = self.term.text().strip()
        if not term and not special:
            self.term.setFocus()
            return
        i = LIST_KEYS.index(special) if special in LIST_KEYS else 0  # the tab of what is shown
        if self.lists.currentIndex() != i:
            self.lists.blockSignals(True)
            self.lists.setCurrentIndex(i)
            self.lists.blockSignals(False)
        self.search_id += 1
        sid = self.search_id
        self._last_special = special
        self._searched_once = True
        opts = {k: c.isChecked() for k, c in self.chips.items()}
        self.info.setText(_("Searching…"))
        self.tree.clear()
        self.mark_all_btn.setVisible(False)
        self._update_markbar()
        if special == "retracted":  # not a 'zypper packages' list: zypper search marks them (backend.retracted)
            run_async(backend.retracted, repo=self.repo.currentData() or None,
                      on_done=lambda res, err: self._searched(sid, res, err, special))
            return
        run_async(backend.search, term, kind=self.kind.currentData(), status=self.status.currentData(),
                  repo=self.repo.currentData() or None, special=special, **opts,
                  on_done=lambda res, err: self._searched(sid, res, err, special))

    def search_online(self):
        try:
            from .findrepo import FindRepoDialog
        except ImportError:
            return
        # the dialog deletes itself when it closes (WA_DeleteOnClose)
        FindRepoDialog(self.ctx, term=self.term.text().strip(), parent=self).exec()

    def _searched(self, sid, results, err, special):
        if sid != self.search_id:
            return  # an older search finished late
        if err:
            self.info.setText(_("The search failed: {error}").format(error=str(err)[:200]))
            return
        self.results = results
        what = {"orphaned": _("Orphaned packages (installed, but in no repository)"),
                "unneeded": _("Unneeded packages (nothing requires them any more)"),
                "recommended": _("Recommended packages that are not installed"),
                "suggested": _("Suggested packages that are not installed"),
                "retracted": _("Retracted packages (their vendor withdrew the version you have)")}.get(special)
        n = len(results)
        self.info.setText((what + " · " if what else "") + ngettext("{n} found", "{n} found", n).format(n=n))
        term = self.term.text().strip().lower()
        # the package with exactly the name you typed first ("vlc" before "libextractor-plugins-vlc")
        results = sorted(results, key=lambda d: d["name"].lower() != term)
        missing = n == 0 and not special
        if missing:
            self.info.setText(_("Not found in your repositories. “Search online…” looks for it in the openSUSE Build "
                                "Service, in Fedora COPR and on Flathub."))
        if special == "retracted" and n == 0:
            self.info.setText(_("No retracted packages: the vendor of every package you have still stands by the "
                                "version you have."))
        self.online_btn.setProperty("primary", missing)
        self.online_btn.style().unpolish(self.online_btn)
        self.online_btn.style().polish(self.online_btn)
        self.tree.setSortingEnabled(False)
        # orphans: none can be ticked until it is known which of them something installed still needs
        checking = special == "orphaned" and any(d["installed"] for d in results)
        for d in results:
            ref = d["installed"] or d["best"] or (d["versions"][0] if d["versions"] else None)
            it = QTreeWidgetItem(self.tree, ["", d["name"], d["summary"], ref["edition"] if ref else "",
                                             ref["repo"] if ref else ""])
            it.setData(0, Qt.ItemDataRole.UserRole, d)
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            if checking and d["installed"]:
                it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(0, Qt.CheckState.Unchecked)
            it.setIcon(1, self.pkg_icon(d))
            # the summary column is often cut short; a retracted one says what to do
            tip = rich_tip(d["name"], d["summary"] or "", notes=[
                _("Its vendor retracted the version you have ({versions}): the card's Versions tab shows the "
                  "others, and a double-click on one prepares it.").format(
                    versions=", ".join(d["retracted"]))] if d.get("retracted") else ())
            it.setToolTip(1, tip)
            it.setToolTip(2, tip)
            if len(d["versions"]) > 1:
                it.setToolTip(3, _("{n} versions available").format(n=len(d["versions"])))
            self._paint_status(it, d)
        self.mark_all_btn.setVisible(n > 0)
        self.mark_all_btn.setEnabled(not checking)
        self.mark_all_btn.setToolTip(_("Wait: Zypp Desk is looking which of them other packages still need.")
                                     if checking else self._mark_all_tip)
        if checking:
            self.info.setText(self.info.text() + " · " + _("Looking which of them other packages still need…"))
        self._update_markbar()
        # keep the order of the search (the exact name first); clicking a header sorts as usual
        self.tree.header().setSortIndicator(-1, Qt.SortOrder.AscendingOrder)
        self.tree.setSortingEnabled(True)
        again, self._reselect = self._reselect, None
        if n:
            first = self.tree.topLevelItem(0)
            if again:
                first = next((self.tree.topLevelItem(i) for i in range(n)
                              if self.tree.topLevelItem(i).data(0, Qt.ItemDataRole.UserRole)["name"] == again), first)
            self.tree.setCurrentItem(first)
        elif special == "retracted":
            self.details.clear(_("When a vendor finds that an update was bad, it can retract it: zypper then marks "
                                 "it with an R and does not install it by itself. None of yours is. On Tumbleweed "
                                 "this almost never happens; on Leap, a retracted update would show here."))
        else:
            self.details.clear(_("Nothing was found."))
        names = [d["name"] for d in results if d["installed"] and d["name"] not in self.desktop][:400]
        if names:
            run_async(appicons.desktop_icons, names, on_done=self._desktop_icons_loaded)
        if special == "orphaned" and results:
            # "orphaned" only means that no repository has it any more: something installed may still need it
            # (removing it would take that away too), so those cannot be ticked
            run_async(backend.needed_by, [d["name"] for d in results if d["installed"]],
                      on_done=lambda res, err, s=sid: self._orphans_needed(s, res or {}))

    def _orphans_needed(self, sid, needed):
        if sid != self.search_id:
            return
        # the boxes of the ones nothing needs can be ticked now (if the look failed, all of them: removing one is
        # simulated first anyway, and the simulation shows what else would go)
        self.info.setText(self.info.text().replace(" · " + _("Looking which of them other packages still need…"), ""))
        self.mark_all_btn.setEnabled(True)
        self.mark_all_btn.setToolTip(self._mark_all_tip)
        n = 0
        self.tree.blockSignals(True)
        try:
            for i in range(self.tree.topLevelItemCount()):
                it = self.tree.topLevelItem(i)
                d = it.data(0, Qt.ItemDataRole.UserRole) or {}
                who = needed.get(d.get("name"))
                if not who:
                    it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                    continue
                n += 1
                it.setCheckState(0, Qt.CheckState.Unchecked)
                it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsUserCheckable)
                it.setData(0, Qt.ItemDataRole.CheckStateRole, None)  # no box: it cannot be removed from here
                more = len(who) - 3
                shown = (ngettext("{names} and {n} more", "{names} and {n} more", more).format(
                    names=", ".join(who[:3]), n=more) if more > 0 else
                    _("{list} and {last}").format(list=", ".join(who[:-1]), last=who[-1]) if len(who) > 1 else
                    who[0])
                it.setText(2, _("Still needed by {names}").format(names=shown))
                it.setForeground(2, QColor(ink(ORANGE)))
                tip = _("No repository has {name} any more, but these installed packages still need it: {names}. "
                        "Removing it would remove them too. It usually stops being needed after the next update of "
                        "the system.").format(name=d.get("name"), names=", ".join(who[:30]))
                for col in range(self.tree.columnCount()):
                    it.setToolTip(col, tip)
        finally:
            self.tree.blockSignals(False)
        if n:
            self.info.setText(self.info.text() + " · " + ngettext(
                "{n} is still needed by other packages: it cannot be ticked",
                "{n} are still needed by other packages: they cannot be ticked", n).format(n=n))
        self._update_markbar()

    def _desktop_icons_loaded(self, icons, err):
        if icons:
            self.desktop.update(icons)
            self.refresh_icons()

    def pkg_icon(self, d):
        name = d["name"]
        if name in self._icons:
            return self._icons[name]
        ic = QIcon()
        found = self.ctx.icon_catalog.get(name)
        if found and found[0] == "file":
            ic = QIcon(found[1])
        elif found and found[0] == "theme":
            ic = QIcon.fromTheme(found[1])
        if ic.isNull() and name in self.desktop:
            ic = QIcon.fromTheme(self.desktop[name])
        if ic.isNull():
            generic = "application-x-sharedlib" if name.startswith("lib") else "package-x-generic"
            return icon(generic, "package-x-generic")  # not cached: a better icon may appear later
        self._icons[name] = ic
        return ic

    def refresh_icons(self):
        for i in range(self.tree.topLevelItemCount()):
            it = self.tree.topLevelItem(i)
            it.setIcon(1, self.pkg_icon(it.data(0, Qt.ItemDataRole.UserRole)))
        self.details.refresh_icon()

    def _queue_changed(self):
        if self.isVisible():
            self._status_timer.start(0)
        else:
            self._statuses_stale = True

    def activated(self):
        if self._statuses_stale:
            self._statuses_stale = False
            self._status_timer.start(0)
        super().activated()

    def update_statuses(self):
        for i in range(self.tree.topLevelItemCount()):
            it = self.tree.topLevelItem(i)
            self._paint_status(it, it.data(0, Qt.ItemDataRole.UserRole))
        self.details.refresh()

    def _status_text(self, d):
        return self.details.status_text(d)

    def _paint_status(self, it, d):
        text, color, ic = self._status_text(d)
        it.setText(0, text)
        dots = {"checkmark": GREEN, "update-low": BLUE, "list-add": GREEN, "list-remove": RED}
        if ic in dots:
            if dots[ic] not in self._dots:
                self._dots[dots[ic]] = dot(dots[ic])
            it.setIcon(0, self._dots[dots[ic]])
        else:
            it.setIcon(0, icon(ic) if ic else QIcon())
        brush = QBrush(QColor(ink(color))) if color else QBrush()
        it.setForeground(0, brush)
        f = it.font(0)
        f.setBold(bool(color and ic != "update-low"))  # what a person chose, not that there is something newer
        it.setFont(0, f)

    # ------------------------------------------------------------ marking several
    def _items(self):
        """The rows that can be ticked (an orphan something installed still needs cannot)."""
        out = []
        for i in range(self.tree.topLevelItemCount()):
            it = self.tree.topLevelItem(i)
            if it.flags() & Qt.ItemFlag.ItemIsUserCheckable:
                out.append(it)
        return out

    def marked(self):
        """The packages ticked in the list (their dicts)."""
        return [it.data(0, Qt.ItemDataRole.UserRole) for it in self._items()
                if is_checked(it.checkState(0)) and it.data(0, Qt.ItemDataRole.UserRole)]

    def _set_all(self, on):
        state = Qt.CheckState.Checked if on else Qt.CheckState.Unchecked
        self.tree.blockSignals(True)  # one count at the end, not one per row
        try:
            for it in self._items():
                it.setCheckState(0, state)
        finally:
            self.tree.blockSignals(False)
        self.tree.viewport().update()
        self._update_markbar()

    def toggle_mark_all(self):
        items = self._items()
        self._set_all(not (items and all(is_checked(it.checkState(0)) for it in items)))

    def unmark_all(self):
        self._set_all(False)

    def _update_markbar(self):
        marked = self.marked()
        n = len(marked)
        items = self._items()
        self.mark_all_btn.setText(_("Untick all") if items and n == len(items) else _("Tick all"))
        to_install = [d for d in marked if not d["installed"]]
        have = [d for d in marked if d["installed"]]
        lockable = [d for d in marked if d["kind"] == "package" and d["name"] not in self.locked_names]
        parts = []
        if to_install:
            parts.append(ngettext("{n} to install", "{n} to install", len(to_install)).format(n=len(to_install)))
        if have:
            parts.append(ngettext("{n} you have", "{n} you have", len(have)).format(n=len(have)))
        # only what applies to the ticked ones shows (never "Install the 0"); each says what it acts on, and
        # none is green: they only prepare a change (the grey line under them says so)
        actions = []
        for key, group, cmd in (("lock", lockable, "zypper addlock"), ("remove", have, "zypper remove"),
                                ("install", to_install, "zypper install")):
            if group:
                actions.append((key, self._mark_label(key, group, n), True, False, self._mark_tip(key, group, cmd)))
        self.markbar.set_state(n, ngettext("{n} ticked", "{n} ticked", n).format(n=n), ", ".join(parts), actions)

    @staticmethod
    def _mark_label(key, group, n):
        """'Install vlc' for one, 'Install the 3 ticked' when it is every ticked one, 'Install the 2 not installed'
        when it is only some of them."""
        k = len(group)
        if k == 1 and len(group[0]["name"]) <= 24:
            return {"install": _("Install {name}"), "remove": _("Remove {name}"),
                    "lock": _("Lock {name}")}[key].format(name=amp(group[0]["name"]))
        return PackagesPage._count_label(key, k, n)

    @staticmethod
    def _count_label(key, k, n):
        """The same without names: k of the n ticked ones."""
        if k == n:
            return {"install": ngettext("Install the ticked one", "Install the {n} ticked", k),
                    "remove": ngettext("Remove the ticked one", "Remove the {n} ticked", k),
                    "lock": ngettext("Lock the ticked one", "Lock the {n} ticked", k)}[key].format(n=k)
        return {"install": ngettext("Install the one not installed", "Install the {n} not installed", k),
                "remove": ngettext("Remove the one installed", "Remove the {n} installed", k),
                "lock": ngettext("Lock the one not locked", "Lock the {n} not locked", k)}[key].format(n=k)

    @staticmethod
    def _mark_tip(key, group, cmd):
        targets = [d["name"] if d["kind"] == "package" else f"{d['kind']}:{d['name']}" for d in group]
        names = ", ".join(d["name"] for d in group[:3]) + (", …" if len(group) > 3 else "")
        command = " ".join([cmd] + targets[:4]) + (" …" if len(targets) > 4 else "")
        k = len(group)
        if key == "install":
            text = _("Prepares the installation of {names} in the bar at the bottom ({command}).")
        elif key == "remove":
            # the same words as Programs (one sentence for one package or several)
            text = _("Prepares the removal of {names} in the bar at the bottom ({command}). “Simulate” there shows "
                     "what else would go with it.")
        else:
            text = ngettext("Prepares a lock on {names} in the bar at the bottom ({command}): then zypper does not "
                            "install, update or remove it until you unlock it.",
                            "Prepares a lock on {names} in the bar at the bottom ({command}): then zypper does not "
                            "install, update or remove them until you unlock them.", k)
        return text.format(names=names, command=command) + " " + _("Nothing changes until you press “Do it now…”.")

    def mark_action(self, key):
        """Every marked package prepared: install the ones you do not have, remove or lock. Nothing changes until
        “Do it now…”, as with one package."""
        marked = self.marked()
        with self.ctx.queue.batch():
            for d in marked:
                target = d["name"] if d["kind"] == "package" else f"{d['kind']}:{d['name']}"
                if key == "install" and not d["installed"]:
                    self.ctx.queue.add(Action("install", target, package=d["name"]))
                elif key == "remove" and d["installed"]:
                    self.ctx.queue.add(Action("remove", target, package=d["name"]))
                elif key == "lock" and d["kind"] == "package" and d["name"] not in self.locked_names:
                    self.ctx.queue.add(Action("lock", d["name"]))
        self.unmark_all()

    # ------------------------------------------------------------ details
    def show_details(self, item):
        if not item:
            return
        self._details_timer.start()  # the queries wait until the selection stops moving

    def _load_details(self, item):
        d = item.data(0, Qt.ItemDataRole.UserRole) if item else None
        if d:
            self.details.load(d)

    @property
    def current(self):
        return self.details.current
