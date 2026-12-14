# SPDX-License-Identifier: GPL-3.0-or-later
"""The prepared changes (the queue) at the bottom of the window, always in sight (the redesign of 2.0, «1, barra a
baix»): how many, each change as a chip with ✕, "Show them ▴" (a sheet that opens upwards with every change and its
command), "Simulate" and "Do it now…". Empty, it is a thin grey line. While something runs, "Stop now".

Taking out a change that others need asks first (TakeOutDialog), as the review of the queue always did."""

from PySide6.QtCore import QLocale, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QFontMetrics, QIcon, QKeySequence, QShortcut
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea, QSizePolicy, QToolButton,
                               QVBoxLayout, QWidget)

from .. import question
from ..i18n import _, ngettext, pgettext
from ..style import GREEN
from ..txqueue import GROUP_FROM, REVIEW_GROUP_FROM, Action, TxQueue, grouped, installed_names
from ..ui import button, icon, mono

BAR_STYLE = ("QFrame#preparedbar { background: rgba(39,174,96,0.10); border-top: 2px solid rgba(39,174,96,0.55); }"
             "QFrame#preparedbar[empty=\"true\"] { background: palette(window); border-top: 1px solid "
             "rgba(127,140,141,0.30); }")
CHIP_STYLE = ("QFrame#change { border: 1px solid rgba(127,140,141,0.45); border-radius: 13px; background: "
              "palette(base); }")
X_STYLE = ("QToolButton { border: none; padding: 0px 2px; color: palette(placeholder-text); }"
           "QToolButton:hover { color: #da4453; }")
LINK_STYLE = (f"QToolButton {{ border: none; color: {'#2980b9'}; padding: 2px 6px; }}"
              "QToolButton:hover { text-decoration: underline; }"
              "QToolButton:disabled { color: palette(placeholder-text); }")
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
    Returns True when the question was asked (the caller may have to draw its rows again afterwards)."""
    members = [members] if isinstance(members, Action) else list(members)
    queued = set(map(id, queue.actions))
    members = [a for a in members if id(a) in queued]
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
    """One prepared change in the bar: its icon, its words (shortened) and ✕."""
    remove = Signal()

    def __init__(self, ic, title, tip, parent=None):
        super().__init__(parent)
        self.setObjectName("change")
        self.setStyleSheet(CHIP_STYLE)
        self.setFixedHeight(28)
        h = QHBoxLayout(self)
        h.setContentsMargins(9, 0, 3, 0)
        h.setSpacing(5)
        pic = QLabel(self)
        pic.setPixmap(ic.pixmap(16, 16))
        pic.setStyleSheet("border: none;")
        h.addWidget(pic)
        lbl = QLabel(self)
        lbl.setStyleSheet("border: none;")
        lbl.setText(QFontMetrics(lbl.font()).elidedText(title, Qt.TextElideMode.ElideRight, CHIP_TEXT_CAP))
        h.addWidget(lbl)
        self.x = QToolButton(self)
        self.x.setText("✕")
        self.x.setStyleSheet(X_STYLE)
        self.x.setCursor(Qt.CursorShape.PointingHandCursor)
        self.x.setToolTip(_("Takes it out of the prepared changes. Nothing has been done yet, so nothing is "
                            "undone."))
        self.x.clicked.connect(self.remove.emit)
        h.addWidget(self.x)
        self.setToolTip(tip)


class Chips(QWidget):
    """The chips in one line: the ones that do not fit hide, and "+3 more" says so."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.h = QHBoxLayout(self)
        self.h.setContentsMargins(0, 0, 0, 0)
        self.h.setSpacing(6)
        self.chips = []
        self.more = QLabel(self)
        self.more.setStyleSheet("color: palette(placeholder-text);")
        self.h.addWidget(self.more)
        self.h.addStretch(1)

    def set_chips(self, chips):
        for c in self.chips:
            c.setParent(None)
            c.deleteLater()
        self.chips = list(chips)
        for i, c in enumerate(self.chips):
            c.setParent(self)
            self.h.insertWidget(i, c)
        self._fit()

    def _fit(self):
        room = self.width()
        used, shown = 0, 0
        more_w = QFontMetrics(self.more.font()).horizontalAdvance(_("+{n} more").format(n=888)) + 6
        for i, c in enumerate(self.chips):
            w = c.sizeHint().width() + (self.h.spacing() if i else 0)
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
        self.more.setText(_("+{n} more").format(n=hidden) if hidden else "")
        self.more.setVisible(bool(hidden))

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
        self.count.setStyleSheet(f"background: {GREEN}; color: white; border-radius: 13px; font-weight: 700;")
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
        self.empty_lbl = QLabel(_("No prepared changes. The buttons that prepare a change put it here, and nothing "
                                  "changes until you press “Do it now…”."), self)
        self.empty_lbl.setStyleSheet("color: palette(placeholder-text);")
        self.empty_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        h.addWidget(self.empty_lbl, 1)
        self.chips = Chips(self)
        h.addWidget(self.chips, 1)
        self.b_review = QToolButton(self)
        self.b_review.setStyleSheet(LINK_STYLE)
        self.b_review.setCursor(Qt.CursorShape.PointingHandCursor)
        self.b_review.setToolTip(_("Every prepared change, in the order they run, with its command; take some out."))
        h.addWidget(self.b_review)
        # while something runs: stop it, at once and safely (zypper finishes the package it is on)
        self.b_stop = button(_("Stop now"), "process-stop", win.stop_now)
        self.b_stop.setObjectName("stopnow")
        self.b_stop.setStyleSheet("QPushButton#stopnow { background: #da4453; color: white; font-weight: bold;"
                                  " border: 1px solid #b8303f; border-radius: 6px; padding: 4px 12px; }"
                                  "QPushButton#stopnow:disabled { background: rgba(246,116,0,0.15); color: #a65200;"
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
        self.b_apply.setToolTip(_("Makes the prepared changes: Zypp Desk asks first, and the question says how many "
                                  "times it will ask for the administrator password."))
        h.addWidget(self.b_apply)
        self.sheet = PreparedSheet(win, self, parent=win.centralWidget() or win)
        self.sheet.hide()
        self.b_review.clicked.connect(self.toggle_sheet)
        self._redraw = QTimer(self)
        self._redraw.setSingleShot(True)
        self._redraw.setInterval(0)
        self._redraw.timeout.connect(self.refresh)
        self.queue.changed.connect(self._redraw.start)
        self.busy = False
        self.refresh()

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
            return
        rows = grouped(acts, installed=installed_names(TxQueue.update_candidates(acts)), group_from=GROUP_FROM)
        self.count.setText(str(len(rows)) if len(rows) < 100 else "99+")
        if getattr(self.win, "remote_mode", None) == "ssh":  # way 2: they are made on the other computer
            self.q_title.setText(ngettext("prepared change for {computer}", "prepared changes for {computer}",
                                          len(rows)).format(computer=self.win.computer))
        else:
            self.q_title.setText(ngettext("prepared change", "prepared changes", len(rows)))
        self.q_summary.setText(_("nothing changes until you press “Do it now…”"))
        chips = []
        for words, members in rows:
            tip = words["title"] + (f"\n{words['detail']}" if words.get("detail") else "")
            c = ChangeChip(word_icon(words, self.win.icon_catalog), words["title"], tip)
            c.remove.connect(lambda m=members: self._remove(m))
            chips.append(c)
        self.chips.set_chips(chips)
        self._review_text()
        for b in (self.b_sim, self.b_apply):
            b.setEnabled(not self.busy)
        if self.sheet.isVisible():
            self.sheet.fill()

    def _review_text(self):
        self.b_review.setText(pgettext("prepared", "Hide them ▾") if self.sheet.isVisible()
                              else pgettext("prepared", "Show them ▴"))

    def _remove(self, members):
        # after the click has been handled: the chip whose ✕ was pressed is deleted when the bar draws again
        QTimer.singleShot(0, lambda: take_out(self.win, self.queue, members))

    def set_busy(self, busy):
        self.busy = busy
        self.b_stop.setVisible(busy)
        if busy:
            self.b_stop.setEnabled(True)
            self.b_stop.setText(_("Stop now"))
        self.refresh()
        if busy:  # a run that works shows "Stop now" also with no prepared changes
            self.empty_lbl.setText(_("Working…") if not len(self.queue) else self.empty_lbl.text())
        else:
            self.empty_lbl.setText(_("No prepared changes. The buttons that prepare a change put it here, and "
                                     "nothing changes until you press “Do it now…”."))

    # ------------------------------------------------ the sheet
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
        note = QLabel(_("They run in this order when you press “Do it now…”."), self)
        note.setStyleSheet("color: palette(placeholder-text);")
        note.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        head.addWidget(note, 1)
        self.b_clear = QToolButton(self)
        self.b_clear.setText(_("Take them all out"))
        self.b_clear.setStyleSheet(LINK_STYLE)
        self.b_clear.setCursor(Qt.CursorShape.PointingHandCursor)
        self.b_clear.setToolTip(_("Takes every change out. Nothing has been done yet, so nothing is undone."))
        self.b_clear.clicked.connect(self.queue.clear)
        head.addWidget(self.b_clear)
        v.addLayout(head)
        self.scroll = QScrollArea(self)
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        v.addWidget(self.scroll, 1)
        self._esc = QShortcut(QKeySequence(Qt.Key.Key_Escape), win)
        self._esc.setEnabled(False)
        self._esc.activated.connect(self.close_sheet)
        self._holding = 0

    def open_sheet(self):
        self.fill()
        self.place()
        self.shade.show()
        self.shade.raise_()
        self.show()
        self.raise_()
        self._esc.setEnabled(True)
        self.bar._review_text()

    def close_sheet(self):
        self.hide()
        self.shade.hide()
        self._esc.setEnabled(False)
        self.bar._review_text()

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
        for i, (words, members) in enumerate(rows):
            lines = []
            for a in members:
                for c in cmds.get(id(a), ()):
                    if c not in lines:
                        lines.append(c)
            v.addWidget(self._row(words, members, lines, last=i == len(rows) - 1))
        v.addStretch(1)
        self.scroll.setWidget(body)
        self.b_clear.setEnabled(bool(acts))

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
            c.setText(QFontMetrics(mono()).elidedText(text, Qt.TextElideMode.ElideRight, 360))
            c.setToolTip("\n".join(cmds))
            h.addWidget(c, 0, Qt.AlignmentFlag.AlignTop)
        b = QPushButton(pgettext("prepared", "Take it out") if len(members) == 1 else
                        pgettext("prepared", "Take them out"))
        b.setAutoDefault(False)
        b.setToolTip(_("Takes it out of the prepared changes. Nothing has been done yet, so nothing is undone."))
        b.clicked.connect(lambda _c=False, m=members: self._take_out(m))
        h.addWidget(b, 0, Qt.AlignmentFlag.AlignTop)
        return f

    def _take_out(self, members):
        def go():
            self._holding += 1
            try:
                take_out(self.win, self.queue, members)
            finally:
                self._holding -= 1
            if self.isVisible():
                self.fill()
                self.place()
        QTimer.singleShot(0, go)
