# SPDX-License-Identifier: GPL-3.0-or-later
"""The prepared changes (the queue) at the bottom of the window, always in sight (the redesign of 2.0, «1, barra a
baix»): how many, each change as a chip with ✕, "Show them ▴" (a sheet that opens upwards with every change and its
command), "Simulate" and "Do it now…". Empty, it is a thin grey line. While something runs, "Stop now".

Taking out a change that others need asks first (TakeOutDialog), as the review of the queue always did."""

import shiboken6
from PySide6.QtCore import QElapsedTimer, QEvent, QLocale, QPoint, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QContextMenuEvent, QFontMetrics, QIcon, QKeySequence, QShortcut
from PySide6.QtWidgets import (QApplication, QFrame, QHBoxLayout, QLabel, QMenu, QPushButton, QScrollArea,
                               QSizePolicy, QToolButton, QVBoxLayout, QWidget)

from .. import contextmenu, question
from ..focuskeep import keep
from ..i18n import _, ngettext, pgettext
from ..style import GREEN_FILL, ORANGE, RED_FILL
from ..txqueue import GROUP_FROM, REVIEW_GROUP_FROM, Action, TxQueue, grouped, installed_names
from ..ui import APP_LINK_COLOR, NoSecondClick, button, discard, icon, mono
from .programlist import menu_key

BAR_STYLE = ("QFrame#preparedbar { background: rgba(39,174,96,0.10); border-top: 2px solid rgba(39,174,96,0.55); }"
             "QFrame#preparedbar[empty=\"true\"] { background: palette(window); border-top: 1px solid "
             "rgba(127,140,141,0.30); }")
CHIP_STYLE = ("QFrame#change { border: 1px solid rgba(127,140,141,0.45); border-radius: 13px; background: "
              "palette(base); }"
              "QFrame#change:hover { border-color: rgba(39,174,96,0.80); }"
              # being done now (Do it now… runs it): blue, as "Working…" in the status line, and no ✕
              "QFrame#change[doing=\"true\"] { border-color: rgba(29,153,243,0.85); background: rgba(29,153,243,0.10); }")
# the small buttons show the keyboard focus as the places do (2 px of the highlight colour), on a border that is
# there all the time and transparent, so that nothing moves; and they show when they are pressed
X_STYLE = ("QToolButton { border: 2px solid transparent; border-radius: 12px; padding: 0px; "
           "color: palette(placeholder-text); }"
           "QToolButton:hover { color: #da4453; }"
           "QToolButton:pressed { color: #b8303f; background: rgba(218,68,83,0.14); }"
           "QToolButton:focus { border-color: palette(highlight); }")
LINK_STYLE = (f"QToolButton {{ border: 2px solid transparent; border-radius: 6px; color: {APP_LINK_COLOR};"
              " padding: 0px 4px; }"
              "QToolButton:hover { text-decoration: underline; }"
              "QToolButton:pressed { color: #1d5f8a; background: rgba(41,128,185,0.12); }"
              "QToolButton:focus { border-color: palette(highlight); }"
              "QToolButton:disabled { color: palette(placeholder-text); }")
# "+3 more": a link in the grey of the bar's second line
MORE_STYLE = ("QToolButton { border: 2px solid transparent; border-radius: 6px; padding: 0px 4px; "
              "color: palette(placeholder-text); }"
              "QToolButton:hover { color: palette(text); text-decoration: underline; }"
              "QToolButton:pressed { color: palette(text); background: rgba(127,140,141,0.18); }"
              "QToolButton:focus { border-color: palette(highlight); }")
SHEET_STYLE = ("QFrame#sheet { background: palette(base); border: 1px solid rgba(127,140,141,0.45); "
               "border-bottom: none; border-top-left-radius: 12px; border-top-right-radius: 12px; }")
CMD_STYLE = "background: rgba(127,140,141,0.14); border-radius: 4px; padding: 2px 7px;"
CHIP_TEXT_CAP = 230  # a chip's words at most this wide ("…" after)


def word_icon(words, catalog=None):
    """The icon of a change in words: the program's own icon when the catalogue has it, else the theme's."""
    pkg = words.get("package")
    found = (catalog or {}).get(pkg) if pkg else None
    if found:
        ic = QIcon(found[1]) if found[0] == "file" else QIcon.fromTheme(found[1])
        if not ic.isNull():
            return ic
    ic = words["icon"]
    return ic if isinstance(ic, QIcon) else icon(*str(ic).split("|"))


def take_out(parent, queue, members):
    """Take a change (or a group of them) out of the queue; when others need it, ask first (TakeOutDialog).
    Returns True when the question was asked (the caller may have to draw its rows again afterwards). A change
    that "Do it now…" is making right now stays (taking it out would not stop it)."""
    members = [members] if isinstance(members, Action) else list(members)
    queued = set(map(id, queue.actions))
    members = [a for a in members if id(a) in queued]
    bar = getattr(parent, "prepared", None)
    if bar is not None and hasattr(bar, "is_doing"):
        members = [a for a in members if not bar.is_doing(a)]
    if not members:
        return False
    links = queue.links()
    mine = set(map(id, members))
    dep_ids = {id(d) for a in members for d in links.needed_by(a) if id(d) not in mine}
    if not dep_ids:
        queue.discard_actions(members)
        return False
    from ..mainwindow import TakeOutDialog
    acts = queue.ordered()
    deps = [a for a in acts if id(a) in dep_ids]  # in the order they run
    dlg = TakeOutDialog(parent, members[0], deps, acts, installed_names(TxQueue.update_candidates(acts)))
    try:
        choice = dlg.exec()
    finally:
        dlg.deleteLater()
    if choice == "all":
        queue.discard_actions([*members, *deps])
    elif choice == "one":
        queue.discard_actions(members)
    return True


class ChangeChip(QFrame):
    """One prepared change in the bar: its icon, its words (shortened) and ✕. A click on its words opens the sheet
    with this change in sight. doing: "Do it now…" is making it right now: blue, and no ✕. The right button (or the
    menu key and Shift+F10 on its ✕) asks for its menu: menu_requested(where, in the chip)."""
    remove = Signal()
    opened = Signal()
    menu_requested = Signal(QPoint)

    def __init__(self, ic, title, tip, parent=None, doing=False):
        super().__init__(parent)
        self.title = title
        self.setObjectName("change")
        self.setProperty("doing", bool(doing))
        self.setStyleSheet(CHIP_STYLE)
        self.setFixedHeight(28)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        h = QHBoxLayout(self)
        h.setContentsMargins(9, 0, 1, 0)
        h.setSpacing(5)
        pic = QLabel(self)
        pic.setPixmap(ic.pixmap(16, 16))
        pic.setStyleSheet("border: none;")
        h.addWidget(pic)
        lbl = QLabel(self)
        lbl.setStyleSheet("border: none;")
        lbl.setTextFormat(Qt.TextFormat.PlainText)  # names come from outside (a Flatpak app's name, a package)
        lbl.setText(QFontMetrics(lbl.font()).elidedText(title, Qt.TextElideMode.ElideRight, CHIP_TEXT_CAP))
        h.addWidget(lbl)
        self.x = QToolButton(self)
        self.x.setText("✕")
        self.x.setStyleSheet(X_STYLE)
        self.x.setCursor(Qt.CursorShape.PointingHandCursor)
        self.x.setFixedSize(26, 26)  # the whole height of the chip, easy to hit
        self.x.setToolTip(_("Takes it out of the prepared changes. Nothing has been done yet, so nothing is "
                            "undone."))
        self.x.setAccessibleName(_("Take out: {change}").format(change=title))
        self.x.clicked.connect(self.remove.emit)
        self.x.installEventFilter(self)  # the menu key and Shift+F10 on the ✕, which has the keyboard focus
        h.addWidget(self.x)
        if doing:
            self.x.hide()
            h.setContentsMargins(9, 0, 9, 0)
            tip += "\n" + _("Being done now: it cannot be taken out.")
        self.setToolTip(tip)
        self.setAccessibleName(title)

    def contextMenuEvent(self, ev):
        """The right button on the chip (its words, its icon or its ✕), or the menu key: its menu (R-20)."""
        mouse = ev.reason() == QContextMenuEvent.Reason.Mouse  # (from its words or ✕, Qt gives it in the chip's place)
        self.menu_requested.emit(ev.pos() if mouse else QPoint(8, 0))
        ev.accept()

    def eventFilter(self, obj, ev):
        if obj is self.x and ev.type() == QEvent.Type.KeyPress and menu_key(ev):
            self.menu_requested.emit(QPoint(8, 0))
            return True
        return False

    def mousePressEvent(self, ev):
        ev.accept()  # its release comes here: a click on the words opens the sheet

    def mouseReleaseEvent(self, ev):
        if ev.button() == Qt.MouseButton.LeftButton and self.rect().contains(ev.position().toPoint()):
            self.opened.emit()
            return
        super().mouseReleaseEvent(ev)


class Chips(QWidget):
    """The chips in one line: the ones that do not fit hide, and "+3 more" says so (a link to the sheet). When not
    even one fits, the names in words: "Update kio-fuse, Update vlc… and 2 more"."""
    open_sheet = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.h = QHBoxLayout(self)
        self.h.setContentsMargins(0, 0, 0, 0)
        self.h.setSpacing(6)
        self.chips = []
        self.more = QToolButton(self)
        self.more.setStyleSheet(MORE_STYLE)
        self.more.setAutoRaise(True)
        self.more.setCursor(Qt.CursorShape.PointingHandCursor)
        self.more.setToolTip(_("Every prepared change, in the order they run, with its command; take some out."))
        self.more.clicked.connect(self.open_sheet.emit)
        self.more.hide()
        self.h.addWidget(self.more)
        self.h.addStretch(1)
        # once the bar has its final width (its buttons appear after the chips): fit again
        self._again = QTimer(self)
        self._again.setSingleShot(True)
        self._again.setInterval(0)
        self._again.timeout.connect(self._fit)

    def set_chips(self, chips):
        for c in self.chips:
            discard(c)
        self.chips = list(chips)
        for i, c in enumerate(self.chips):
            c.setParent(self)
            # measured with its style sheet applied, and never squeezed by the layout (it would cut the words)
            c.ensurePolished()
            c.setMinimumWidth(c.sizeHint().width())
            self.h.insertWidget(i, c)
        self._fit()
        self._again.start()

    def _more_room(self, text):
        self.more.ensurePolished()
        return QFontMetrics(self.more.font()).horizontalAdvance(text) + 16  # its border and padding

    def _fit(self):
        room = self.width()
        used, shown = 0, 0
        more_w = self._more_room(_("+{n} more").format(n=888))
        for i, c in enumerate(self.chips):
            w = c.minimumWidth() + (self.h.spacing() if i else 0)
            rest = len(self.chips) - i - 1
            if used + w + (more_w if rest else 0) <= room:
                used += w
                shown += 1
                c.show()
            else:
                break
        for c in self.chips[shown:]:
            c.hide()
        hidden = len(self.chips) - shown
        if not hidden:
            self.more.setText("")
            self.more.hide()
            return
        if shown:
            self.more.setText(_("+{n} more").format(n=hidden))
            self.more.setAccessibleName(ngettext("{n} more prepared change", "{n} more prepared changes",
                                                 hidden).format(n=hidden))
        else:
            text = self._names(room)
            self.more.setText(text)
            self.more.setAccessibleName(text)
        self.more.show()

    def _names(self, room):
        """The changes' words that fit in room, then how many more ("… and 2 more"); else how many there are."""
        names = [c.title for c in self.chips]
        fm = QFontMetrics(self.more.font())
        pad = self._more_room("")
        for k in range(len(names), 0, -1):
            rest = len(names) - k
            joined = ", ".join(names[:k])
            text = joined if not rest else ngettext("{names} and {n} more", "{names} and {n} more", rest).format(
                names=joined, n=rest)
            if fm.horizontalAdvance(text) + pad <= room:
                return text
        rest = len(names) - 1
        tail = ngettext("{names} and {n} more", "{names} and {n} more", rest).format(names="", n=rest) if rest else ""
        budget = room - pad - fm.horizontalAdvance(tail)
        if budget >= fm.horizontalAdvance("…") * 6:
            first = fm.elidedText(names[0], Qt.TextElideMode.ElideRight, budget)
            return ngettext("{names} and {n} more", "{names} and {n} more", rest).format(
                names=first, n=rest) if rest else first
        return ngettext("{n} change", "{n} changes", len(names)).format(n=len(names))

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        self._fit()

    def sizeHint(self):
        return QSize(0, 28)


class PreparedBar(QFrame):
    """The bar at the bottom. win: the main window (its queue, its catalogue of icons and its actions)."""

    def __init__(self, win, parent=None):
        super().__init__(parent)
        self.win = win
        self.queue = win.queue
        self.setObjectName("preparedbar")
        self.setStyleSheet(BAR_STYLE)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        h = QHBoxLayout(self)
        h.setContentsMargins(12, 6, 12, 6)
        h.setSpacing(10)
        self.pic = QLabel(self)
        self.pic.setPixmap(icon("view-task", "document-edit", "view-list-details").pixmap(22, 22))
        h.addWidget(self.pic)
        self.count = QLabel(self)
        self.count.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.count.setFixedSize(26, 26)
        self.count.setStyleSheet(f"background: {GREEN_FILL}; color: white; border-radius: 13px; font-weight: 700;")
        h.addWidget(self.count)
        tv = QVBoxLayout()
        tv.setSpacing(0)
        self.q_title = QLabel(self)
        f = self.q_title.font()
        f.setBold(True)
        self.q_title.setFont(f)
        tv.addWidget(self.q_title)
        self.q_summary = QLabel(self)
        fs = self.q_summary.font()
        fs.setPointSizeF(fs.pointSizeF() * 0.9)
        self.q_summary.setFont(fs)
        self.q_summary.setStyleSheet("color: palette(placeholder-text);")
        tv.addWidget(self.q_summary)
        h.addLayout(tv)
        self.empty_lbl = QLabel(_("No prepared changes."), self)
        self.empty_lbl.setStyleSheet("color: palette(placeholder-text);")
        self.empty_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        h.addWidget(self.empty_lbl, 1)
        self.chips = Chips(self)
        self.chips.open_sheet.connect(lambda: self.sheet.open_sheet())
        h.addWidget(self.chips, 1)
        self.b_review = QToolButton(self)
        self.b_review.setStyleSheet(LINK_STYLE)
        self.b_review.setCursor(Qt.CursorShape.PointingHandCursor)
        self.b_review.setToolTip(_("Every prepared change, in the order they run, with its command; take some out."))
        self.b_review.setAccessibleDescription(self.b_review.toolTip())
        h.addWidget(self.b_review)
        # while something runs: stop it, at once and safely (zypper finishes the package it is on)
        self.b_stop = button(_("Stop now"), None, win.stop_now)
        self.b_stop.setObjectName("stopnow")
        self.b_stop.setStyleSheet(f"QPushButton#stopnow {{ background: {RED_FILL}; color: white; font-weight: bold;"
                                  " border: 1px solid #b8303f; border-radius: 6px; padding: 4px 12px; }"
                                  "QPushButton#stopnow:focus { border: 2px solid palette(window-text);"
                                  " padding: 3px 11px; }"
                                  f"QPushButton#stopnow:disabled {{ background: rgba(246,116,0,0.15); color: {ORANGE};"
                                  " border-color: #f67400; }")
        self.b_stop.setToolTip(_("Stops the command that is running, safely: zypper finishes the package it is "
                                 "installing or removing and does no more. The commands after it do not run. What "
                                 "was already done stays done, and “Undo…” can put the packages back."))
        self.b_stop.hide()
        h.addWidget(self.b_stop)
        self.b_sim = button(pgettext("prepared", "Simulate"), "media-playback-start", lambda: win.simulate_queue())
        self.b_sim.setToolTip(_("zypper --dry-run of the prepared changes: what would be installed, updated or "
                                "removed, without changing anything (with the administrator password)."))
        h.addWidget(self.b_sim)
        self.b_apply = button(_("Do it now…"), "dialog-ok-apply", lambda: win.apply_queue(), primary=True)
        self.b_apply.setToolTip(_("Makes the prepared changes: Zypp Desk asks first, and the question says whether "
                                  "it will ask for the administrator password."))
        h.addWidget(self.b_apply)
        # the buttons side by side, one height (the green one has its own padding)
        for b in (self.b_stop, self.b_sim, self.b_apply):
            b.ensurePolished()
        tall = max(b.sizeHint().height() for b in (self.b_stop, self.b_sim, self.b_apply))
        for b in (self.b_stop, self.b_sim, self.b_apply):
            b.setFixedHeight(tall)
        # what takes a change out: another button comes under the pointer, and a double click must not press it too
        self.one_click = NoSecondClick(self)
        # Enter: "Show them" only shows; the others say that Space chooses them (Enter never makes a change)
        question.enter_presses(self.b_review)
        question.enter_never(self.b_stop, self.b_sim, self.b_apply)
        self.sheet = PreparedSheet(win, self, parent=win.centralWidget() or win)
        self.sheet.hide()
        self._clicked_at = QElapsedTimer()
        self.b_review.clicked.connect(self._review_clicked)
        self._redraw = QTimer(self)
        self._redraw.setSingleShot(True)
        self._redraw.setInterval(0)
        self._redraw.timeout.connect(self.refresh)
        self.queue.changed.connect(self._redraw.start)
        self.busy = False
        # the changes "Do it now…" is making right now (ids of their actions): no ✕, and the bar says so
        self.doing = set()
        self._refocus = None  # the ✕ that had the keyboard focus: the next one gets it after the bar draws again
        # "Do it now…" and "Simulate" hide while their job runs, and "Stop now" shows in their place: the focus must
        # never go there by itself (a second Space would stop the job that has just begun). The bar keeps it
        keep(self)
        self.refresh()

    def set_doing(self, actions):
        """The changes that "Do it now…" makes now (empty: none)."""
        self.doing = set(map(id, actions or ()))
        self._redraw.start()

    def is_doing(self, action):
        return self.busy and id(action) in self.doing

    # ------------------------------------------------ what it shows
    def refresh(self):
        acts = self.queue.ordered()
        n = len(acts)
        empty = n == 0
        if bool(self.property("empty")) != empty:
            self.setProperty("empty", empty)
            self.style().unpolish(self)
            self.style().polish(self)
        for w in (self.pic, self.count, self.q_title, self.q_summary, self.chips, self.b_review):
            w.setVisible(not empty)
        self.empty_lbl.setVisible(empty)
        self.layout().setContentsMargins(12, 3 if empty else 6, 12, 3 if empty else 6)
        self.b_sim.setVisible(not empty and not self.busy)
        self.b_apply.setVisible(not empty and not self.busy)
        if empty:
            self.chips.set_chips([])
            if self.sheet.isVisible():
                self.sheet.close_sheet()
            self._review_text()
            self._focus_on()
            return
        rows = grouped(acts, installed=installed_names(TxQueue.update_candidates(acts)), group_from=GROUP_FROM)
        # every change, as the sheet lists them and the question counts them (not the chips: many of a kind share one)
        n = len(acts)
        self.count.setText(str(n) if n < 100 else "99+")
        if getattr(self.win, "remote_mode", None) == "ssh":  # way 2: they are made on the other computer
            self.q_title.setText(ngettext("prepared change for {computer}", "prepared changes for {computer}",
                                          n).format(computer=self.win.computer))
        else:
            self.q_title.setText(ngettext("prepared change", "prepared changes", n))
        doing = [any(self.is_doing(a) for a in members) for _w, members in rows]
        n_doing = sum(doing)
        if not n_doing:
            self.q_summary.setText(_("nothing changes until you press “Do it now…”"))
        elif n_doing == len(rows):
            self.q_summary.setText(ngettext("being done now", "being done now", n_doing))
        else:
            self.q_summary.setText(ngettext("{n} being done now; the others wait for “Do it now…”",
                                            "{n} being done now; the others wait for “Do it now…”",
                                            n_doing).format(n=n_doing))
        self.count.setAccessibleName(f"{self.count.text()} {self.q_title.text()}")
        chips = []
        for (words, members), now in zip(rows, doing):
            tip = words["title"] + (f"\n{words['detail']}" if words.get("detail") else "")
            c = ChangeChip(word_icon(words, self.win.icon_catalog), words["title"], tip, doing=now)
            c.remove.connect(lambda m=members, ch=c: self._remove(m, ch))
            self.one_click.watch(c.x)
            c.opened.connect(lambda m=members: self.sheet.open_sheet(show=m))
            c.menu_requested.connect(lambda at, m=members, ch=c, d=now: self._chip_menu(m, ch, at, d))
            chips.append(c)
        self.chips.set_chips(chips)
        self._review_text()
        for b in (self.b_sim, self.b_apply):
            b.setEnabled(not self.busy)
        self._simulable()
        if self.sheet.isVisible():
            self.sheet.fill()
        self._focus_again()
        self._focus_on()

    def _focus_on(self):
        """The job that a button of the bar started is over and the bar still keeps its focus: back to "Do it now…"
        when it is there, else (the changes are made, the bar is empty) to the page."""
        if self.busy or self.window().focusWidget() is not self:
            return
        framed = self._zd_keep.framed
        if self.b_apply.isVisible() and self.b_apply.isEnabled():
            self.b_apply.setFocus(Qt.FocusReason.ShortcutFocusReason if framed else Qt.FocusReason.OtherFocusReason)
        elif framed and not len(self.queue) and self.win.isActiveWindow() and getattr(self.win, "_current", None):
            self.win._focus_page(self.win._current)  # (only for the keyboard: a click needs no focus anywhere)

    def _simulable(self):
        """"Simulate" only when something can be simulated (packages); else grey, and its tooltip says why."""
        try:
            can = bool(self.queue.simulation_steps())
        except Exception:  # (a queue in an odd state: as before, the button decides when pressed)
            can = True
        self.b_sim.setEnabled(can and not self.busy)
        if can:
            self.b_sim.setToolTip(_("zypper --dry-run of the prepared changes: what would be installed, updated or "
                                    "removed, without changing anything (with the administrator password)."))
        else:
            self.b_sim.setToolTip(_("Nothing prepared can be simulated: changes to repositories, signing keys, "
                                    "locks, languages, zypp.conf, Flatpak apps and firmware run as they are. "
                                    "“Show them ▴” shows their commands."))
        self.b_sim.setAccessibleDescription(self.b_sim.toolTip())

    def _focus_again(self):
        """After ✕ with the keyboard: the focus on the ✕ that took its place, else on "Show them"."""
        i, self._refocus = self._refocus, None
        if i is None:
            return
        shown = [c for c in self.chips.chips if not c.isHidden() and not c.x.isHidden()]
        if shown:
            shown[min(i, len(shown) - 1)].x.setFocus(Qt.FocusReason.TabFocusReason)
        elif self.b_review.isVisibleTo(self):
            self.b_review.setFocus(Qt.FocusReason.TabFocusReason)

    def _review_text(self):
        shown = self.sheet.isVisible()
        self.b_review.setText(pgettext("prepared", "Hide them ▾") if shown else pgettext("prepared", "Show them ▴"))
        self.b_review.setAccessibleName(pgettext("prepared", "Hide the prepared changes") if shown
                                        else pgettext("prepared", "Show the prepared changes"))

    def _chip_menu(self, members, chip, at, doing):
        """The menu of a chip (the right button, the menu key): "Show them" opens the sheet at this change, "Take it
        out" takes it out, as its ✕ does (asking first when others need it)."""
        if QApplication.activePopupWidget() is not None or not shiboken6.isValid(chip):
            return  # a menu is open already (the menu key may come as a key and as a context menu event)
        menu = QMenu(self)
        menu.setToolTipsVisible(True)
        a = menu.addAction(icon("view-list-details", "view-list-text"), pgettext("prepared", "Show them"),
                           lambda m=members: self.sheet.open_sheet(show=m))
        a.setToolTip(_("Shows this change in the list of prepared changes, with its command."))
        a = menu.addAction(icon("edit-delete-remove", "list-remove", "edit-delete"),
                           pgettext("prepared", "Take it out") if len(members) == 1 else
                           pgettext("prepared", "Take them out"),
                           lambda m=members, ch=chip: self._remove(m, ch if shiboken6.isValid(ch) else None))
        if doing:
            a.setEnabled(False)
            a.setToolTip(_("Being done now: it cannot be taken out."))
        else:
            a.setToolTip(_("Takes it out of the prepared changes. Nothing has been done yet, so nothing is undone."))
        # upwards, as "Show them ▴": the bar is at the bottom of the window
        contextmenu.show(menu, chip, QPoint(at.x(), -menu.sizeHint().height()))

    def _remove(self, members, chip=None):
        # after the click has been handled: the chip whose ✕ was pressed is deleted when the bar draws again. If its
        # ✕ had the keyboard focus, the next ✕ gets it (else the focus would be lost with the chip)
        if chip is not None and chip.x.hasFocus():
            shown = [c for c in self.chips.chips if not c.isHidden() and not c.x.isHidden()]
            self._refocus = shown.index(chip) if chip in shown else 0
        QTimer.singleShot(0, lambda: take_out(self.win, self.queue, members))

    def set_busy(self, busy):
        self.busy = busy
        if not busy:
            self.doing = set()
        self.b_stop.setVisible(busy)
        if busy:
            self.b_stop.setEnabled(True)
            self.b_stop.setText(_("Stop now"))
        self.refresh()
        if busy:  # a run that works shows "Stop now" also with no prepared changes
            self.empty_lbl.setText(_("Working…") if not len(self.queue) else self.empty_lbl.text())
        else:
            self.empty_lbl.setText(_("No prepared changes."))

    # ------------------------------------------------ the sheet
    def _review_clicked(self):
        # the second click of a double click would close what the first one has just opened
        if self._clicked_at.isValid() and self._clicked_at.elapsed() < QApplication.doubleClickInterval():
            return
        self._clicked_at.start()
        self.toggle_sheet()

    def toggle_sheet(self):
        if self.sheet.isVisible():
            self.sheet.close_sheet()
        else:
            self.sheet.open_sheet()
        self._review_text()

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        if self.sheet.isVisible():
            self.sheet.place()


class _Shade(QWidget):
    clicked = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet("background: rgba(35,38,41,0.25);")

    def mousePressEvent(self, ev):
        self.clicked.emit()


class PreparedSheet(QFrame):
    """Every prepared change, in the order they run: its icon, its words, its command and its own button to take it
    out. Opens upwards from the bar; Esc or a click outside closes it."""

    def __init__(self, win, bar, parent=None):
        super().__init__(parent)
        self.win = win
        self.bar = bar
        self.queue = win.queue
        self.setObjectName("sheet")
        self.setStyleSheet(SHEET_STYLE)
        self.shade = _Shade(parent)
        self.shade.hide()
        self.shade.clicked.connect(self.close_sheet)
        v = QVBoxLayout(self)
        v.setContentsMargins(16, 12, 16, 8)
        v.setSpacing(6)
        head = QHBoxLayout()
        t = QLabel(_("Prepared changes"), self)
        f = t.font()
        f.setBold(True)
        f.setPointSizeF(f.pointSizeF() * 1.2)
        t.setFont(f)
        head.addWidget(t)
        self.note = QLabel(self)  # (its words: fill())
        self.note.setStyleSheet("color: palette(placeholder-text);")
        self.note.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        head.addWidget(self.note, 1)
        self.b_clear = QToolButton(self)
        self.b_clear.setText(_("Take them all out"))
        self.b_clear.setStyleSheet(LINK_STYLE)
        self.b_clear.setCursor(Qt.CursorShape.PointingHandCursor)
        self.b_clear.setToolTip(_("Takes every change out. Nothing has been done yet, so nothing is undone. With "
                                  "three or more, it asks first."))
        self.b_clear.clicked.connect(self._clear_all)
        bar.one_click.watch(self.b_clear)
        head.addWidget(self.b_clear)
        v.addLayout(head)
        self.scroll = QScrollArea(self)
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)  # not a stop of Tab of its own
        v.addWidget(self.scroll, 1)
        self._esc = QShortcut(QKeySequence(Qt.Key.Key_Escape), win)
        self._esc.setEnabled(False)
        self._esc.activated.connect(self.close_sheet)
        self._holding = 0
        self.rows = []  # (members, row frame, its "Take it out" button), in order

    def open_sheet(self, show=None):
        """Open it; show: the members of one change, scrolled into sight and its "Take it out" with the focus (a
        click on a chip of the bar); else the first one. While it is open, Tab goes round the sheet and the bar
        (MainWindow.focusNextPrevChild); closing it gives the focus back."""
        if not self.isVisible():
            self._before = QApplication.focusWidget()
        self.fill()
        self.place()
        self.shade.show()
        self.shade.raise_()
        self.show()
        self.raise_()
        self._esc.setEnabled(True)
        self.bar._review_text()
        want = set(map(id, show or ()))
        row = next((r for r in self.rows if want and want & set(map(id, r[0]))), None)
        if row is not None:
            QTimer.singleShot(0, lambda f=row[1]: self.isVisible() and self.scroll.ensureWidgetVisible(f))
        self._focus_row(self.rows.index(row) if row is not None else 0)

    def close_sheet(self):
        fw = QApplication.focusWidget()
        inside = fw is None or fw is self or self.isAncestorOf(fw)
        self.hide()
        self.shade.hide()
        self._esc.setEnabled(False)
        self.bar._review_text()
        if not inside:
            return
        # the focus back where it was before (a field of the page), or on "Show them" when it was in the bar
        # (opened with the keyboard) or that widget has gone
        before, self._before = getattr(self, "_before", None), None
        if (before is not None and shiboken6.isValid(before) and before.isVisible() and before.isEnabled()
                and not self.bar.isAncestorOf(before)):
            before.setFocus(Qt.FocusReason.OtherFocusReason)
        elif self.bar.b_review.isVisibleTo(self.bar):
            self.bar.b_review.setFocus(Qt.FocusReason.OtherFocusReason)

    def _focus_row(self, i):
        """The focus on the "Take it out" of row i (or the nearest one that can be pressed)."""
        buttons = [b for _m, _f, b in self.rows]
        if not buttons:
            if self.bar.b_review.isVisibleTo(self.bar):
                self.bar.b_review.setFocus(Qt.FocusReason.OtherFocusReason)
            return
        i = max(0, min(i, len(buttons) - 1))
        order = buttons[i:] + buttons[:i][::-1]
        b = next((x for x in order if x.isEnabled()), None)
        (b or self.b_clear).setFocus(Qt.FocusReason.OtherFocusReason)

    def _clear_all(self):
        """Take every change out (not the ones being done now); with three or more, ask first: the work of
        preparing them would be lost, and there is no undo."""
        acts = [a for a in self.queue.actions if not self.bar.is_doing(a)]
        if not acts:
            return
        n = len(acts)
        if n >= 3 and not question.confirm(
                self.win, ngettext("Take the {n} prepared change out?", "Take the {n} prepared changes out?",
                                   n).format(n=n),
                _("Yes, take them all out"), window_title=_("Prepared changes"), icon_name="edit-clear-all",
                lead=_("They leave the bar at the bottom, and you would have to prepare them again. Nothing has been "
                       "done yet, so nothing changes on the computer."),
                password=False, queue=True,
                buttons=[("no", _("Not yet"), False),
                         ("yes", _("Yes, take them all out"), True,
                          _("Takes every change out of the bar. Nothing changes on the computer."))]):
            return
        if len(acts) == len(self.queue.actions):
            self.queue.clear()
        else:
            self.queue.discard_actions(acts)

    def place(self):
        """Over the page, right above the bar, as wide as the window less a margin, as tall as its rows (at most
        60% of the window)."""
        host = self.parentWidget()
        if host is None:
            return
        top_of_bar = self.bar.mapTo(host, self.bar.rect().topLeft()).y()
        body = self.scroll.widget()
        want = (body.sizeHint().height() if body else 80) + 70
        h = max(140, min(int(host.height() * 0.6), want))
        self.setGeometry(14, max(0, top_of_bar - h), max(200, host.width() - 28), h)
        self.shade.setGeometry(0, 0, host.width(), top_of_bar)

    def fill(self):
        if self._holding:
            return
        # a "Take it out" with the keyboard focus: the one in its place gets it after the rows are made again
        focus_at = next((i for i, (_m, _f, b) in enumerate(self.rows) if b.hasFocus()), None)
        acts = self.queue.ordered()
        rows = grouped(acts, installed=installed_names(TxQueue.update_candidates(acts)),
                       group_from=REVIEW_GROUP_FROM)
        cmds = {}
        for st in self.queue.steps():
            for a in getattr(st, "actions", ()):
                cmds.setdefault(id(a), [])
                if st.display() not in cmds[id(a)]:
                    cmds[id(a)].append(st.display())
        body = QWidget()
        body.setObjectName("sheetbody")
        body.setStyleSheet("QWidget#sheetbody { background: palette(base); }")
        v = QVBoxLayout(body)
        v.setContentsMargins(0, 0, 4, 0)
        v.setSpacing(0)
        self.rows = []
        for i, (words, members) in enumerate(rows):
            lines = []
            for a in members:
                for c in cmds.get(id(a), ()):
                    if c not in lines:
                        lines.append(c)
            v.addWidget(self._row(words, members, lines, last=i == len(rows) - 1))
        v.addStretch(1)
        self.scroll.setWidget(body)
        doing = [self.bar.is_doing(a) for a in acts]
        self.note.setText(_("They are being done now, in this order.") if doing and all(doing) else
                          self.bar.q_summary.text() if any(doing) else
                          _("They run in this order when you press “Do it now…”."))
        self.b_clear.setEnabled(any(not self.bar.is_doing(a) for a in acts))
        if focus_at is not None and self.isVisible():
            self._focus_row(focus_at)

    def _row(self, words, members, cmds, last=False):
        f = QFrame()
        f.setObjectName("srow")
        f.setStyleSheet("QFrame#srow { border: none; border-bottom: 1px solid rgba(127,140,141,0.25); }"
                        if not last else "")
        h = QHBoxLayout(f)
        h.setContentsMargins(4, 8, 4, 8)
        h.setSpacing(12)
        pic = QLabel()
        pic.setPixmap(word_icon(words, self.win.icon_catalog).pixmap(24, 24))
        h.addWidget(pic, 0, Qt.AlignmentFlag.AlignTop)
        tv = QVBoxLayout()
        tv.setSpacing(1)
        tv.addWidget(question.label(words["title"], bold=True))
        if words.get("detail"):
            tv.addWidget(question.label(words["detail"], small=True, muted=True))
        more = words.get("more")
        if more and len(members) > 1:  # the names of a group, under "Show them"
            names = question.label("\n".join(more) if len(more) <= 400 else "\n".join(list(more[:400]) + ["…"]),
                                   small=True, selectable=True, font=mono())
            names.setVisible(False)
            tv.addWidget(question.More(_("▸ Show them ({n})").format(n=QLocale().toString(len(more))), _("▾ Hide them"), names))
            tv.addWidget(names)
        h.addLayout(tv, 1)
        if cmds:
            text = cmds[0] if len(cmds) == 1 else f"{cmds[0]}  (+{len(cmds) - 1})"
            c = QLabel()
            c.setFont(mono())
            c.setStyleSheet(CMD_STYLE)
            # cut in the middle: the end of a command is what it acts on (the names), the start says which command
            c.setText(QFontMetrics(mono()).elidedText(text, Qt.TextElideMode.ElideMiddle, 360))
            c.setToolTip("\n".join(cmds))
            c.setAccessibleName("\n".join(cmds))
            h.addWidget(c, 0, Qt.AlignmentFlag.AlignTop)
        b = QPushButton(pgettext("prepared", "Take it out") if len(members) == 1 else
                        pgettext("prepared", "Take them out"))
        b.setAutoDefault(False)
        b.setAccessibleName(_("Take out: {change}").format(change=words["title"]))
        if any(self.bar.is_doing(a) for a in members):
            b.setEnabled(False)
            b.setToolTip(_("Being done now: it cannot be taken out."))
        else:
            b.setToolTip(_("Takes it out of the prepared changes. Nothing has been done yet, so nothing is undone."))
        b.clicked.connect(lambda _c=False, m=members: self._take_out(m))
        self.bar.one_click.watch(b)
        h.addWidget(b, 0, Qt.AlignmentFlag.AlignTop)
        self.rows.append((members, f, b))
        return f

    def _take_out(self, members):
        # the row's place: after it goes, the focus on the "Take it out" that takes its place (Tab, Space, Space…)
        at = next((i for i, r in enumerate(self.rows) if r[0] is members), 0)
        had_focus = any(b.hasFocus() for _m, _f, b in self.rows)

        def go():
            self._holding += 1
            try:
                take_out(self.win, self.queue, members)
            finally:
                self._holding -= 1
            if self.isVisible():
                self.fill()  # (keeps the focus on the row in the same place; so does the bar's own redraw after)
                self.place()
                if had_focus and not any(b.hasFocus() for _m, _f, b in self.rows):
                    self._focus_row(at)
        QTimer.singleShot(0, go)
