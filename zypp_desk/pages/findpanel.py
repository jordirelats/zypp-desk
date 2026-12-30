# SPDX-License-Identifier: GPL-3.0-or-later
"""The results of the search of “What do you want to do?” (the redesign of 2.0): while there is text in its field,
they take the place of the start. At the left one list, in groups: PROGRAMS (the catalogues of the repositories and
of Flatpak, read once), TASKS WITH the program found, TASKS (finder.py), OPTIONS of Settings with their switch,
PACKAGES (zypper search, in a thread, after a longer pause or Enter) and, at the end, “Also online…”. At the right
the card of the chosen row: a task's own card (what it does, the command, whether it can be undone, “Prepare it”
and “Do it now…”), an option's, or the package card of pkgdetails for a program or a package.

↑ ↓ choose (the field keeps the keyboard), Enter does what is chosen (the first row when nothing is), Esc goes back
to the start and empties the field (from the list, the card or the field). Enter and a double click never run
anything and never change anything: they open a program or a page, prepare a change in the bar at the bottom, or,
for a task that does something now, take the keyboard to its button on the card, which is the only way to do it
(finder.Task.default). While typing, nothing runs zypper: the packages are searched once you stop (PACKAGE_PAUSE_MS)
or press Enter, one search at a time (backend.ZYPPER_SLOTS limits the window's zypper)."""

import html

from PySide6.QtCore import QEvent, QRect, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QIcon, QPainter, QPainterPath, QPalette
from PySide6.QtWidgets import (QApplication, QFrame, QGridLayout, QHBoxLayout, QLabel, QListWidget,
                               QListWidgetItem, QPushButton, QScrollArea, QStackedWidget, QStyle, QStyledItemDelegate,
                               QVBoxLayout, QWidget)

from .. import backend, finder
from ..i18n import _, ngettext
from ..style import BLUE, GREEN, GREY, PURPLE, RED, pill_fill, row_hover, row_selected, title_grey
from ..tasks import run_async
from ..ui import (Card, FlowLayout, RoomSplitter, button, discard, heading, icon, mono, muted, paint_switch,
                  stop_only_if_it_scrolls, tip_text)
from .pkgdetails import ABOUT, PackageDetails
from .programlist import first_last

ROW_ROLE = Qt.ItemDataRole.UserRole + 21
LOCAL_PAUSE_MS = 250  # programs, tasks and options: once you stop typing for a moment
PACKAGE_PAUSE_MS = 900  # the packages (zypper): after a longer pause, or Enter
PACKAGE_LETTERS = 3  # fewer letters find thousands of packages: only with Enter
FIRST_PACKAGES = 4
CARD_PAUSE_MS = 300  # a package card asks zypper and rpm: it waits until the selection stops moving
LOCKS_TTL = 60


def prepared_line():
    return _("Each button prepares the change in the bar at the bottom; nothing changes until you confirm it.")


def _icon(spec, fallback="package-x-generic"):
    """An icon from 'a|b' theme names, a file path, or a QIcon."""
    if isinstance(spec, QIcon):
        return spec
    spec = spec or ""
    if spec.startswith("/"):
        ic = QIcon(spec)
        if not ic.isNull():
            return ic
        return icon(fallback)
    return icon(*[s for s in spec.split("|") if s], fallback)


def keyboard_to(w):
    """The keyboard on w, with the focus frame. A button made just now is not shown until the event loop runs, and
    until then it cannot take the keyboard (Qt gives it later, without the frame): it is shown first, unless it
    was hidden on purpose or its parent is not shown."""
    hidden = w.isHidden() and w.testAttribute(Qt.WidgetAttribute.WA_WState_ExplicitShowHide)
    parent = w.parentWidget()
    if not hidden and not w.isVisible() and parent is not None and parent.isVisible():
        w.show()
    w.setFocus(Qt.FocusReason.TabFocusReason)


def _place_name(page_key):
    from . import frame
    place = frame.PLACE_OF.get(page_key)
    return frame.NAMES.get(place, "") if place and place != "home" else ""


# ------------------------------------------------------------------ the rows
class ResultDelegate(QStyledItemDelegate):
    """A row of the list. The rows of a group are drawn as one card: its title in small grey capitals in a band at
    the top, a thin line between the rows, rounded corners at the top and the bottom."""

    RADIUS = 10

    def __init__(self, panel):
        super().__init__(panel)
        self.panel = panel

    def sizeHint(self, option, index):
        row = index.data(ROW_ROLE) or {}
        fm = option.fontMetrics
        t = row.get("type")
        if t == "gap":
            return QSize(100, 10)
        if t == "header":
            return QSize(100, max(28, int(fm.height() * 1.9)))
        if t in ("note", "more"):
            return QSize(100, max(30, fm.height() + 16))
        return QSize(100, max(50, fm.height() * 2 + 18))

    @staticmethod
    def switch_rect(rect):
        return QRect(rect.right() - 54, rect.center().y() - 12, 40, 24)

    def _frame(self, p, r, row, pal):
        """The piece of the card this row is: its background and its border, rounded at the ends of the group."""
        rad = self.RADIUS
        top = row.get("type") == "header"
        bottom = row.get("last", False)
        shape = QRectF(r).adjusted(0.5, 0.5 if top else -rad - 2, -0.5, -0.5 if bottom else rad + 2)
        p.save()
        p.setClipRect(r)
        p.setPen(QColor(127, 140, 141, 90))
        p.setBrush(pal.base())
        p.drawRoundedRect(shape, rad, rad)
        if top:  # the title's band, a little grey
            band = QPainterPath()
            band.addRoundedRect(shape.adjusted(0.5, 0.5, -0.5, 0), rad, rad)
            p.fillPath(band, QColor(127, 140, 141, 22))
        if not bottom:  # the line under the row
            p.setPen(QColor(127, 140, 141, 45))
            p.drawLine(r.left() + (1 if top else 12), r.bottom(), r.right() - (1 if top else 12), r.bottom())
        p.restore()

    def paint(self, p, option, index):
        row = index.data(ROW_ROLE) or {}
        t = row.get("type")
        if t == "gap" or not t:
            return
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        pal = option.palette
        r = option.rect.adjusted(1, 0, -2, 0)
        self._frame(p, r, row, pal)
        if t == "header":
            f = QFont(option.font)
            f.setPointSizeF(option.font.pointSizeF() * 0.82)
            f.setBold(True)
            f.setCapitalization(QFont.Capitalization.AllUppercase)
            f.setLetterSpacing(QFont.SpacingType.PercentageSpacing, 106)
            p.setFont(f)
            p.setPen(title_grey(pal))
            p.drawText(r.adjusted(12, 0, -10, 0), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                       QFontMetrics(f).elidedText(row["text"], Qt.TextElideMode.ElideRight, r.width() - 24))
            p.restore()
            return
        inner = r.adjusted(2, 1, -2, -2 if row.get("last") else -1)
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        if selected:
            path = QPainterPath()
            path.addRoundedRect(QRectF(inner), 7, 7)
            p.fillPath(path, row_selected())
        elif option.state & QStyle.StateFlag.State_MouseOver and t not in ("note",):
            path = QPainterPath()
            path.addRoundedRect(QRectF(inner), 7, 7)
            p.fillPath(path, row_hover())
        small = QFont(option.font)
        small.setPointSizeF(option.font.pointSizeF() * 0.88)
        sfm = QFontMetrics(small)
        bold = QFont(option.font)
        bold.setBold(True)
        bfm = QFontMetrics(bold)
        tx = r.left() + 48
        right = r.right() - 10
        if t == "note":  # (it cannot be chosen, but it has to be read: not in the grey of what is disabled)
            p.setFont(small)
            p.setPen(pal.color(QPalette.ColorGroup.Active, QPalette.ColorRole.PlaceholderText))
            p.drawText(QRect(r.left() + 14, r.top(), r.width() - 24, r.height()),
                       Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                       sfm.elidedText(row["text"], Qt.TextElideMode.ElideRight, r.width() - 24))
            p.restore()
            return
        if t == "more":
            p.setFont(small)
            p.setPen(pal.link().color())
            text = row["text"]
            if selected:
                right = self._enter_hint(p, r, right, small, sfm, pal)
            p.drawText(QRect(tx, r.top(), right - tx, r.height()),
                       Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                       sfm.elidedText(text, Qt.TextElideMode.ElideRight, right - tx))
            p.restore()
            return
        # the icon
        size = 28 if t in ("program", "package") else 22
        ic = self.panel.row_icon(row)
        if ic is not None and not ic.isNull():
            ic.paint(p, QRect(r.left() + 12 + (28 - size) // 2, r.center().y() - size // 2, size, size))
        # the right end: a switch, the pills and the state, "Enter", "›"
        if t == "option":
            paint_switch(p, self.switch_rect(r), self.panel.option_on(row["opt"]), pal,
                         hover=bool(option.state & QStyle.StateFlag.State_MouseOver))
            right = self.switch_rect(r).left() - 10
        elif t == "online":
            p.setPen(pal.placeholderText().color())
            p.drawText(QRect(right - 12, r.top(), 12, r.height()), Qt.AlignmentFlag.AlignCenter, "›")
            right -= 18
        if selected and t != "option":
            right = self._enter_hint(p, r, right, small, sfm, pal)
        if t in ("program", "package"):
            pill, color = self.panel.row_pill(row)
            state, scolor = self.panel.row_state(row)
            col_w = 0
            if pill:
                pill = sfm.elidedText(pill, Qt.TextElideMode.ElideRight, 130)
                pw = sfm.horizontalAdvance(pill) + 16
                col_w = max(col_w, pw)
            if state:
                state = sfm.elidedText("● " + state, Qt.TextElideMode.ElideRight, 190)
                col_w = max(col_w, sfm.horizontalAdvance(state))
            if pill:
                pr = QRect(right - pw, r.top() + 6 if state else r.center().y() - 10, pw, 20)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(pill_fill(color))
                p.drawRoundedRect(pr, 10, 10)
                p.setPen(QColor(color))
                p.setFont(small)
                p.drawText(pr, Qt.AlignmentFlag.AlignCenter, pill)
            if state:
                p.setFont(small)
                p.setPen(QColor(scolor) if scolor else pal.placeholderText().color())
                p.drawText(QRect(right - col_w, r.bottom() - 4 - sfm.height() - (0 if pill else r.height() // 2 - 12),
                                 col_w, sfm.height() + 2),
                           Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, state)
            right -= col_w + 10
        # the title and its line
        room = max(40, right - tx - 6)
        title, sub = self.panel.row_texts(row)
        p.setFont(bold)
        p.setPen(pal.link().color() if t == "online" else pal.text().color())
        p.drawText(QRect(tx, r.top() + 6, room, bfm.height() + 2), Qt.AlignmentFlag.AlignLeft |
                   Qt.AlignmentFlag.AlignVCenter, bfm.elidedText(title, Qt.TextElideMode.ElideRight, room))
        p.setFont(small)
        p.setPen(pal.placeholderText().color())
        p.drawText(QRect(tx, r.top() + 8 + bfm.height(), room, sfm.height() + 2), Qt.AlignmentFlag.AlignLeft |
                   Qt.AlignmentFlag.AlignVCenter, sfm.elidedText(sub, Qt.TextElideMode.ElideRight, room))
        p.restore()

    @staticmethod
    def _enter_hint(p, r, right, small, sfm, pal):
        """'Enter' at the right of the chosen row: what Enter does now."""
        text = _("Enter")
        w = sfm.horizontalAdvance(text) + 12
        box = QRect(right - w, r.center().y() - 10, w, 20)
        p.setPen(QColor(127, 140, 141, 140))
        p.setBrush(pal.base())
        p.drawRoundedRect(QRectF(box).adjusted(0.5, 0.5, -0.5, -0.5), 4, 4)
        p.setFont(small)
        p.setPen(pal.placeholderText().color())
        p.drawText(box, Qt.AlignmentFlag.AlignCenter, text)
        return box.left() - 8


class ResultList(QListWidget):
    """The list of results. The field keeps the keyboard while you type; when the list has it, letters go back to
    the field, Enter does what is chosen and Esc goes back to the start."""

    def __init__(self, panel):
        super().__init__(panel)
        self.panel = panel
        self.setObjectName("findlist")
        self.setItemDelegate(ResultDelegate(panel))
        self.setMouseTracking(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setUniformItemSizes(False)
        self.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        self.setStyleSheet("QListWidget#findlist { background: transparent; border: none; outline: 0; }"
                           "QListWidget#findlist::item, QListWidget#findlist::item:selected,"
                           " QListWidget#findlist::item:hover { background: transparent; border: none; }")
        self.viewport().setAutoFillBackground(False)
        self._press = None

    def mouseMoveEvent(self, ev):
        """The hand over the rows that open with one click (“Also online…”, “and N more packages…”): links."""
        item = self.itemAt(ev.position().toPoint())
        row = item.data(ROW_ROLE) if item is not None else None
        if row and row.get("type") in ("more", "online"):
            self.viewport().setCursor(Qt.CursorShape.PointingHandCursor)
        else:
            self.viewport().unsetCursor()
        super().mouseMoveEvent(ev)

    def mousePressEvent(self, ev):
        self._press = ev.position().toPoint()
        super().mousePressEvent(ev)

    def mouseReleaseEvent(self, ev):
        super().mouseReleaseEvent(ev)
        pos = ev.position().toPoint()
        item = self.itemAt(pos)
        if item is None or ev.button() != Qt.MouseButton.LeftButton or self._press is None \
                or self.itemAt(self._press) is not item:
            return
        row = item.data(ROW_ROLE) or {}
        if row.get("type") == "option" and ResultDelegate.switch_rect(
                self.visualItemRect(item).adjusted(1, 0, -2, 0)).adjusted(-4, -4, 4, 4).contains(pos):
            self.panel.toggle_option(row["opt"])
        elif row.get("type") in ("more", "online"):  # links: one click
            self.panel.activate(row)

    def mouseDoubleClickEvent(self, ev):
        """As Enter: a program opens in Programs, a page opens, a change is prepared; a task that does something now
        only gets its button on the card the keyboard (FindPanel.activate): a double click never runs it."""
        item = self.itemAt(ev.position().toPoint())
        row = item.data(ROW_ROLE) if item is not None else None
        if row and row.get("type") not in ("option", "more", "online", "header", "gap", "note"):
            self.panel.activate(row)
            return
        super().mouseDoubleClickEvent(ev)

    def keyPressEvent(self, ev):
        k = ev.key()
        if k in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.panel.activate_current()
            return
        if k == Qt.Key.Key_Escape:
            self.panel.escape()
            return
        if k in (Qt.Key.Key_Up, Qt.Key.Key_Down, Qt.Key.Key_PageUp, Qt.Key.Key_PageDown):
            self.panel.move(k)
            return
        if k in (Qt.Key.Key_Home, Qt.Key.Key_End) and not ev.modifiers() & ~Qt.KeyboardModifier.KeypadModifier:
            item = first_last(self, k == Qt.Key.Key_End)
            if item is not None:
                self.setCurrentItem(item)
                self.scrollToItem(item)
            return
        if k == Qt.Key.Key_Space:
            row = self.panel.current_row()
            if row and row.get("type") == "option":
                self.panel.toggle_option(row["opt"])
                return
        text = ev.text()
        if text and text.isprintable() and not (ev.modifiers() & (Qt.KeyboardModifier.ControlModifier |
                                                                  Qt.KeyboardModifier.AltModifier)):
            self.panel.field.setFocus()
            self.panel.field.insert(text)
            return
        super().keyPressEvent(ev)


# ------------------------------------------------------------------ the cards
def _kv_grid(parent):
    g = QGridLayout()
    g.setContentsMargins(0, 4, 0, 0)
    g.setHorizontalSpacing(18)
    g.setVerticalSpacing(8)
    g.setColumnStretch(1, 1)
    return g


def _figure_box(big, small, parent):
    box = QFrame(parent)
    box.setObjectName("card")
    box.setFrameShape(QFrame.Shape.StyledPanel)
    v = QVBoxLayout(box)
    v.setContentsMargins(12, 8, 12, 8)
    v.setSpacing(0)
    b = QLabel(big, box)
    f = b.font()
    f.setBold(True)
    f.setPointSizeF(f.pointSizeF() * 1.45)
    b.setFont(f)
    b.setTextFormat(Qt.TextFormat.PlainText)
    v.addWidget(b)
    s = muted(small, box)
    s.setTextFormat(Qt.TextFormat.PlainText)
    v.addWidget(s)
    return box


class TaskCard(QWidget):
    """The card of a task: its icon and title, figures when they are cheap to know, what it does, its command,
    whether it can be undone, and its buttons at the bottom."""

    def __init__(self, panel):
        super().__init__(panel)
        self.panel = panel
        self.task = None
        self.target_btn = None  # the button that does the task: where Enter takes the keyboard (FindPanel.focus_card)
        self.prep_btn = self.now_btn = None
        v = QVBoxLayout(self)
        v.setContentsMargins(6, 4, 6, 4)
        v.setSpacing(12)
        top = QHBoxLayout()
        top.setSpacing(14)
        self.pic = QLabel(self)
        self.pic.setFixedSize(52, 52)
        top.addWidget(self.pic, 0, Qt.AlignmentFlag.AlignTop)
        names = QVBoxLayout()
        names.setSpacing(2)
        self.title = heading("", 1.3, self)
        self.title.setTextFormat(Qt.TextFormat.PlainText)
        self.title.setWordWrap(True)
        self.summary = muted("", self)
        self.summary.setTextFormat(Qt.TextFormat.PlainText)
        names.addWidget(self.title)
        names.addWidget(self.summary)
        top.addLayout(names, 1)
        v.addLayout(top)
        # what it says scrolls when there is no room for it (a low window with the terminal open): its lines are never cut
        self.scroll = QScrollArea(self)
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.says = QWidget()
        sv = QVBoxLayout(self.says)
        sv.setContentsMargins(0, 0, 0, 0)
        sv.setSpacing(12)
        self.figs_host = QWidget(self.says)
        self.figs = QHBoxLayout(self.figs_host)
        self.figs.setContentsMargins(0, 0, 0, 0)
        self.figs.setSpacing(10)
        sv.addWidget(self.figs_host)
        self.grid = _kv_grid(self.says)
        sv.addLayout(self.grid)
        sv.addStretch(1)
        self.scroll.setWidget(self.says)
        self.scroll.viewport().setAutoFillBackground(False)
        self.says.setAutoFillBackground(False)
        stop_only_if_it_scrolls(self.scroll)
        v.addWidget(self.scroll, 1)
        self.btn_host = QWidget(self)
        self.btns = FlowLayout(self.btn_host, spacing=8)
        v.addWidget(self.btn_host)
        self.note = muted("", self)
        self.note.setTextFormat(Qt.TextFormat.PlainText)
        v.addWidget(self.note)

    def _clear(self, lay):
        focus = QApplication.focusWidget()
        if focus is not None and self.isAncestorOf(focus):
            # the keyboard leaves first (to the list): a widget with the keyboard that goes away makes Qt look for
            # the next one, in the middle of taking it out
            self.panel.list.setFocus(Qt.FocusReason.OtherFocusReason)
        while lay.count():
            it = lay.takeAt(0)
            w = it.widget()
            if w is not None:
                discard(w)

    def _row(self, n, key, widget):
        k = muted(key, self.says)
        k.setTextFormat(Qt.TextFormat.PlainText)
        self.grid.addWidget(k, n, 0, Qt.AlignmentFlag.AlignTop)
        self.grid.addWidget(widget, n, 1)

    def show_task(self, task, line=""):
        # the card is drawn again (the list was filled again): the keyboard on one of its buttons stays there
        had = QApplication.focusWidget()
        self._had = had.text() if isinstance(had, QPushButton) and self.btn_host.isAncestorOf(had) else None
        self.task = task
        self.pic.setPixmap(_icon(task.icon, "system-run").pixmap(48, 48))
        self.title.setText(task.title)
        sub = task.summary or line
        self.summary.setText(sub[:1].upper() + sub[1:])
        self.summary.setVisible(bool(sub))
        self._clear(self.grid)
        n = 0
        for key, text in ((_("What it does"), task.what), (_("The command"), task.command),
                          (_("Can it be undone?"), task.undo)):
            if not text:
                continue
            w = QLabel(text, self.says)
            w.setTextFormat(Qt.TextFormat.PlainText)
            w.setWordWrap(True)
            w.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            if key == _("The command"):
                w.setFont(mono())
            self._row(n, key, w)
            n += 1
        place = _place_name(task.page) if task.page else ""
        page = self.panel.ctx.pages.get(task.page) if task.page else None
        if task.card and page is not None:  # on a card of Settings: “Settings › The routine”
            w = QLabel(finder.card_where(self.panel.ctx, task.card), self.says)
            w.setTextFormat(Qt.TextFormat.PlainText)
            self._row(n, _("Where"), w)
        elif place and page is not None and getattr(page, "title", ""):
            w = QLabel(f"{place} › {page.title}" if place != page.title else place, self.says)
            w.setTextFormat(Qt.TextFormat.PlainText)
            self._row(n, _("Where"), w)
        self.show_figures(task)
        self._buttons(task)

    def show_figures(self, task):
        self._clear(self.figs)
        figs = finder.figures_known(task.id) if task.id in ("clean", "purge") else None
        if task.id in ("clean", "purge") and figs is None:
            self.panel.want_figures(task.id)
        for big, small in (figs or [])[:3]:
            self.figs.addWidget(_figure_box(big, small, self.figs_host), 1)
        if figs:
            self.figs.addStretch(0 if len(figs) > 1 else 1)
        self.figs_host.setVisible(bool(figs))

    def _buttons(self, task):
        """Open its page (when it has one), prepare it, do it now (green when it changes the computer; the page's
        own question comes first, when it has one). A grey line says what the buttons do, and what “Do it now”
        does first (task.note): it is the only way to do the task (Enter only brings the keyboard here)."""
        had, self._had = getattr(self, "_had", None), None  # (show_task: the button that had the keyboard)
        self._clear(self.btns)
        ctx = self.panel.ctx
        notes = []
        made = []
        self.target_btn = None
        if task.buttons:
            for label, ic, key in task.buttons:
                b = button(label, ic.split("|")[0], lambda _c=False, k=key: self.panel.download(task.program, k))
                b.setToolTip(task.what)
                self.btns.addWidget(b)
                made.append(b)
            notes.append(_("Nothing is installed and nothing is prepared: the file goes to the folder you choose."))
        if task.open:
            page = ctx.pages.get(task.open)
            name = getattr(page, "title", "") or _place_name(task.open)
            b = button(_("Open {place}").format(place=name), "go-next",
                       lambda _c=False, k=task.open: self.panel.open_page(k))
            b.setToolTip(_("Opens {place}, where the rest of it is.").format(place=name))
            self.btns.addWidget(b)
            made.append(b)
        if task.prepare:
            b = button(task.prepare_label, "list-add" if task.prepare_label == _("Prepare it") else None)
            self.prep_btn = b  # (the slot does not hold its own button: a cycle the garbage collector cannot see)
            b.clicked.connect(lambda _c=False: self.panel.run_task(task, "prepare", self.prep_btn))
            b.setToolTip(task.what or task.prepare_label)
            self.btns.addWidget(b)
            made.append(b)
            notes.append(prepared_line())
        if task.now:
            b = button(task.now_label, None, primary=task.green)
            self.now_btn = b
            b.clicked.connect(lambda _c=False: self.panel.run_task(task, "now", self.now_btn))
            b.setToolTip((task.what + "\n" if task.what else "") + (task.command or ""))
            self.btns.addWidget(b)
            made.append(b)
            if task.note:  # what it does first, as it is (“Update everything” asks only when rows are unticked)
                notes = ([prepared_line()] if task.prepare else []) + [task.note]
            elif task.green:
                notes = [_("“Prepare it” puts it with the other prepared changes; “Do it now” asks first, then does "
                           "it.")] if task.prepare else [_("It asks first: nothing changes until you answer.")]
            if not task.opens:
                self.target_btn = b
        if self.target_btn is None and task.buttons and made:
            self.target_btn = made[0]
        if not notes and task.open:
            notes.append(_("Nothing changes until you choose something there."))
        self.note.setText(" ".join(dict.fromkeys(notes)))
        self.note.setVisible(bool(notes))
        # the keyboard: from the list of results to these buttons, left to right (they are made again for each task,
        # and new widgets go to the end of the window's Tab chain)
        prev = self.panel.list
        for b in made:
            QWidget.setTabOrder(prev, b)
            prev = b
        if had is not None:
            again = next((b for b in made if b.text() == had), self.target_btn)
            if again is not None:
                keyboard_to(again)


class OptionCard(QWidget):
    """The card of an option of Settings: its switch, what it does, and where it is."""

    def __init__(self, panel):
        super().__init__(panel)
        self.panel = panel
        self.opt = None
        from .zyppconf import Switch
        v = QVBoxLayout(self)
        v.setContentsMargins(6, 4, 6, 4)
        v.setSpacing(12)
        top = QHBoxLayout()
        top.setSpacing(14)
        self.pic = QLabel(self)
        self.pic.setFixedSize(52, 52)
        top.addWidget(self.pic, 0, Qt.AlignmentFlag.AlignTop)
        names = QVBoxLayout()
        self.title = heading("", 1.3, self)
        self.title.setTextFormat(Qt.TextFormat.PlainText)
        self.title.setWordWrap(True)
        self.where = muted("", self)
        self.where.setTextFormat(Qt.TextFormat.PlainText)
        names.addWidget(self.title)
        names.addWidget(self.where)
        top.addLayout(names, 1)
        self.switch = Switch(self)
        self.switch.toggled.connect(self._switched)
        QWidget.setTabOrder(panel.list, self.switch)
        top.addWidget(self.switch, 0, Qt.AlignmentFlag.AlignTop)
        v.addLayout(top)
        self.tip = QLabel(self)
        self.tip.setTextFormat(Qt.TextFormat.PlainText)
        self.tip.setWordWrap(True)
        v.addWidget(self.tip)
        v.addStretch(1)
        row = QHBoxLayout()
        self.b_open = button(_("Open Settings"), "configure", lambda: self.panel.open_settings(self.opt))
        self.b_open.setToolTip(_("Opens Settings at the card of this option, with the options next to it."))
        row.addWidget(self.b_open)
        row.addStretch(1)
        v.addLayout(row)
        self.note = muted(_("The switch changes the option at once, as in Settings."), self)
        v.addWidget(self.note)

    def show_option(self, opt):
        self.opt = opt
        self.pic.setPixmap(_icon(opt.icon, "configure").pixmap(48, 48))
        self.title.setText(opt.title)
        self.where.setText(_("Option · {where}").format(where=finder.option_where(self.panel.ctx, opt)))
        self.switch.blockSignals(True)
        self.switch.setChecked(self.panel.option_on(opt))
        self.switch.blockSignals(False)
        self.switch.setAccessibleName(opt.title)
        self.switch.setToolTip(_("On: a click turns it off.") if self.switch.isChecked() else
                               _("Off: a click turns it on."))
        tip = finder.option_tip(self.panel.ctx, opt)
        self.tip.setText(tip)
        self.tip.setVisible(bool(tip))

    def _switched(self, on):
        if self.opt is not None:
            self.panel.toggle_option(self.opt, on)


class NoteCard(QWidget):
    """The card of “and N more packages…”, of “Also online…” and of a search that found nothing."""

    def __init__(self, panel):
        super().__init__(panel)
        self.panel = panel
        v = QVBoxLayout(self)
        v.setContentsMargins(6, 4, 6, 4)
        v.setSpacing(12)
        top = QHBoxLayout()
        top.setSpacing(14)
        self.pic = QLabel(self)
        self.pic.setFixedSize(52, 52)
        top.addWidget(self.pic, 0, Qt.AlignmentFlag.AlignTop)
        self.title = heading("", 1.3, self)
        self.title.setTextFormat(Qt.TextFormat.PlainText)
        self.title.setWordWrap(True)
        top.addWidget(self.title, 1)
        v.addLayout(top)
        self.text = QLabel(self)
        self.text.setTextFormat(Qt.TextFormat.PlainText)
        self.text.setWordWrap(True)
        v.addWidget(self.text)
        v.addStretch(1)
        self.btn_host = QWidget(self)
        self.btns = FlowLayout(self.btn_host, spacing=8)
        v.addWidget(self.btn_host)

    def show_note(self, icon_name, title, text, buttons=()):
        self.pic.setPixmap(_icon(icon_name, "edit-find").pixmap(48, 48))
        self.title.setText(title)
        self.text.setText(text)
        while self.btns.count():
            w = self.btns.takeAt(0).widget()
            if w is not None:
                discard(w)
        for label, ic, slot, tip in buttons:
            b = button(label, ic, slot)
            b.setToolTip(tip)
            self.btns.addWidget(b)
        self.btn_host.setVisible(bool(buttons))


class FoundDetails(PackageDetails):
    """The package card (pkgdetails) of a program or a package found: one button, which opens the window that says what
    will happen, and "More ▾" with the rest, as in Programs. For a Flatpak app of the
    catalogue (FindPanel._show_flatpak) whose change is prepared, its “Leave as it is” takes that change out, as it
    does for a package."""

    flatpak_app = None  # the Flatpak app the card shows (its prepared change), or None
    compact = "main"

    def load(self, d, overrides=None):
        self.flatpak_app = None
        super().load(d, overrides)

    def show_simple(self, title, summary, qicon, info_html, tabs=(), about=None):
        self.flatpak_app = None
        super().show_simple(title, summary, qicon, info_html, tabs, about)

    def keep_flatpak(self, app):
        """The card of a Flatpak app whose change is prepared: “Leave as it is”."""
        self.flatpak_app = app
        self.set_buttons(None)

    def _flatpak_actions(self):
        app = self.flatpak_app
        q = self.ctx.queue
        return [a for k in ("flatpak-install", "flatpak-uninstall", "flatpak-update") for a in q.of(k)
                if app and a.target == app]

    def set_buttons(self, d):
        super().set_buttons(d)
        if d is None and self.flatpak_app and self._flatpak_actions():
            self.b_keep.setToolTip(tip_text(_("Takes the change of {name} out of the prepared changes: nothing will be done to "
                                     "it.").format(name=self.d_name.text() or self.flatpak_app)))
            self.b_keep.setVisible(True)
            self._compact()

    def unqueue_current(self):
        if self.current is None and self.flatpak_app:
            self.ctx.queue.discard_actions(self._flatpak_actions())
            return
        super().unqueue_current()


# ------------------------------------------------------------------ the panel
USER_FOCUS = (Qt.FocusReason.MouseFocusReason, Qt.FocusReason.TabFocusReason, Qt.FocusReason.BacktabFocusReason,
              Qt.FocusReason.ShortcutFocusReason)


class FindPanel(QWidget):
    """The search's results and the card of the one chosen. `field` is the search field of the start: the panel
    follows its text and takes its keys (↑ ↓ Enter Esc). active(bool): there is something to show (the start hides
    its own parts while it is True)."""
    active = Signal(bool)

    def __init__(self, ctx, field, parent=None, flatpaks=None):
        super().__init__(parent)
        self.ctx = ctx
        self.field = field
        self._flatpaks = flatpaks or (lambda: [])  # the installed Flatpak apps the start already read
        self.text = ""
        self.is_active = False
        self.rows = []
        self.programs, self.tasks, self.ptasks, self.options = [], [], [], []
        self.nearly = []  # programs that have only some of the words, when nothing has them all
        self.programs_first = False  # a program is called what you typed ("vlc"): it goes before the tasks
        self.subject = None  # the program of TASKS WITH …
        self._split_moved = False
        self.packages = None  # the packages found for pkg_term (None: not searched)
        self.pkg_term = ""
        self.pkg_error = ""
        self._pkg_busy = False
        self._pkg_wanted = None
        self.catalogue_loading = False
        self.locked_names = set()
        self._locks_at = 0.0
        self._icons = {}
        self._inst_cache = (None, {})
        self._filled_text = None
        self._figs_asked = set()
        self.busy_button = None  # while a task's button runs it: that button (operations.undo says it is looking)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.split = RoomSplitter(Qt.Orientation.Horizontal, self)
        self.split.setChildrenCollapsible(False)
        self.list = ResultList(self)
        self.list.setMinimumWidth(330)
        self.list.currentItemChanged.connect(lambda cur, _prev: self._picked(cur))
        self.split.addWidget(self.list)
        self.card = Card(parent=self)
        self.card.lay.setContentsMargins(16, 14, 16, 12)
        self.cards = QStackedWidget(self.card)
        self.task_card = TaskCard(self)
        self.option_card = OptionCard(self)
        self.details = FoundDetails(self, ctx, self)
        self.note_card = NoteCard(self)
        for w in (self.task_card, self.option_card, self.details, self.note_card):
            self.cards.addWidget(w)
        self.card.lay.addWidget(self.cards)
        self.card.setMinimumWidth(360)
        self.split.addWidget(self.card)
        self.split.setStretchFactor(0, 4)
        self.split.setStretchFactor(1, 6)
        self.split.splitterMoved.connect(lambda *_a: setattr(self, "_split_moved", True))
        lay.addWidget(self.split, 1)

        self._local_timer = QTimer(self)
        self._local_timer.setSingleShot(True)
        self._local_timer.setInterval(LOCAL_PAUSE_MS)
        self._local_timer.timeout.connect(self._look_local)
        self._pkg_timer = QTimer(self)
        self._pkg_timer.setSingleShot(True)
        self._pkg_timer.setInterval(PACKAGE_PAUSE_MS)
        self._pkg_timer.timeout.connect(lambda: self.search_packages(self.text))
        self._card_timer = QTimer(self)
        self._card_timer.setSingleShot(True)
        self._card_timer.setInterval(CARD_PAUSE_MS)
        self._card_timer.timeout.connect(self._load_card)
        self._refill_timer = QTimer(self)
        self._refill_timer.setSingleShot(True)
        self._refill_timer.setInterval(0)
        self._refill_timer.timeout.connect(self._refill)

        field.textChanged.connect(self._typed)
        field.installEventFilter(self)
        queue = getattr(ctx, "queue", None)
        if queue is not None and hasattr(queue, "changed"):
            queue.changed.connect(self._queue_changed)
        self.hide()

    # ------------------------------------------------------------ the host of the package card (pkgdetails)
    @property
    def updates(self):
        up = getattr(self.ctx, "pages", {}).get("updates")
        return getattr(up, "updates", None) or {}

    def pkg_icon(self, d):
        name = d["name"]
        if name in self._icons:
            return self._icons[name]
        ic = QIcon()
        found = getattr(self.ctx, "icon_catalog", {}).get(name)
        if found and found[0] == "file":
            ic = QIcon(found[1])
        elif found and found[0] == "theme":
            ic = QIcon.fromTheme(found[1])
        if ic.isNull():
            return icon("application-x-sharedlib" if name.startswith("lib") else "package-x-generic",
                        "package-x-generic")
        self._icons[name] = ic
        return ic

    # ------------------------------------------------------------ typing
    def _typed(self, text):
        self.text = finder.meant(self.ctx, text)  # ("install vlc" looks for vlc)
        if not self.text:
            self._local_timer.stop()
            self._pkg_timer.stop()
            self._set_active(False)
            return
        self._set_active(True)
        self._local_timer.start()
        if len(self.text) >= PACKAGE_LETTERS:
            self._pkg_timer.start()
        else:
            self._pkg_timer.stop()

    def _set_active(self, on):
        if on == self.is_active:
            return
        self.is_active = on
        if on:
            self._prepare()
            self._fill()  # at once: the start makes room for the results
        else:
            self.rows = []
            self.list.clear()
            self._filled_text = None
        self.setVisible(on)
        self.active.emit(on)

    def _prepare(self):
        """What the search needs, read once (the catalogue) or again after a while (the locks)."""
        self.preload()
        import time
        page = getattr(self.ctx, "pages", {}).get("packages")
        if getattr(page, "locked_names", None):
            self.locked_names = set(page.locked_names)
        if time.monotonic() - self._locks_at > LOCKS_TTL:
            self._locks_at = time.monotonic()
            run_async(backend.locks, on_done=self._locks_loaded)

    def preload(self):
        """Read the catalogue of programs now (the field got the keyboard): it takes a few seconds the first time."""
        if finder.catalogue_now(self.ctx) is None and not self.catalogue_loading:
            self.catalogue_loading = True
            finder.load_catalogue(self.ctx, self._catalogue_loaded)
        # what you have (the menu's programs and where each one comes from), when Programs has not read it yet: a
        # program you have goes first, and the same one from another place says so
        page = getattr(self.ctx, "pages", {}).get("programs")
        if getattr(page, "installed", 0) is None and not getattr(self, "_have_asked", False):
            self._have_asked = True
            from .. import apps
            run_async(apps.installed, on_done=self._have_loaded)

    def _have_loaded(self, res, err):
        page = getattr(self.ctx, "pages", {}).get("programs")
        if not err and res is not None and hasattr(page, "have_read"):
            page.have_read(res)
        if self.is_active:
            self._look_local()

    def _catalogue_loaded(self, _cat):
        self.catalogue_loading = False
        if self.is_active:
            self._look_local()

    def _locks_loaded(self, locks, err):
        if err or locks is None:
            return
        self.locked_names = {lk["name"] for lk in locks}
        if self.is_active:
            self._refill_timer.start()

    def eventFilter(self, obj, ev):
        if obj is self.field:
            # the person goes into the field (a click, Tab, Ctrl+K): the catalogue is read now, ready for the first
            # letters; not when the window puts the keyboard there by itself as it opens (every start would read it)
            if ev.type() == QEvent.Type.FocusIn and ev.reason() in USER_FOCUS:
                self.preload()
            elif ev.type() == QEvent.Type.KeyPress and self.is_active:
                k = ev.key()
                if k in (Qt.Key.Key_Up, Qt.Key.Key_Down, Qt.Key.Key_PageUp, Qt.Key.Key_PageDown):
                    self.move(k)
                    return True
                if k in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                    self.activate_current()
                    return True
                if k == Qt.Key.Key_Escape:
                    self.escape()
                    return True
        return super().eventFilter(obj, ev)

    def keyPressEvent(self, ev):
        """Esc from anywhere in the results (the list, the card and its buttons): back to the start."""
        if ev.key() == Qt.Key.Key_Escape and self.is_active:
            self.escape()
            return
        super().keyPressEvent(ev)

    def escape(self):
        """Back to the start: the field empties (and keeps the keyboard)."""
        self.field.clear()
        self.field.setFocus(Qt.FocusReason.ShortcutFocusReason)

    # ------------------------------------------------------------ looking
    def _installed(self):
        snap = getattr(self.ctx, "_pkgs", None)
        if self._inst_cache[0] is not snap:
            self._inst_cache = (snap, finder.installed_rpms(self.ctx))
        return self._inst_cache[1]

    def _installed_flatpaks(self):
        out = {}
        for r in self._flatpaks() or []:
            app = r.get("application")
            if app and app not in out:
                out[app] = r.get("installation") or "system"
        return out

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        if not self._split_moved:  # the list about two fifths of the width, the card the rest
            w = self.split.width()
            left = max(330, min(520, int(w * 0.38)))
            self.split.setSizes([left, max(360, w - left - self.split.handleWidth())])

    def _look_local(self):
        """Programs, tasks and options: no zypper, at once. A program called what you typed goes first, with its
        tasks; else the tasks go first, and only the three best programs."""
        if not self.is_active:
            return
        text = self.text
        q = finder.fold(text)
        self.programs = finder.find_programs(self.ctx, text, self._installed(), self._installed_flatpaks())
        self.tasks = finder.find_tasks(self.ctx, text)
        self.options = finder.find_options(self.ctx, text)
        self.nearly = [] if self.programs or self.tasks or self.options else finder.close_programs(
            self.ctx, text, self._installed(), self._installed_flatpaks())
        exact = [p for p in self.programs if q in (finder.fold(p["name"]), finder.fold(p["package"]))]
        self.programs_first = bool(exact) or not self.tasks
        if not self.programs_first:
            self.programs = self.programs[:3]
        self.subject = exact[0] if exact else (
            self.programs[0] if self.programs and not self.tasks and
            finder.fold(self.programs[0]["name"]).startswith(q) else None)
        self._program_tasks()
        self._fill()

    def _program_tasks(self):
        """The tasks of the program called what you typed (or of the only one that starts like it)."""
        self.ptasks = []
        prog = self.subject
        if prog is None:
            return
        d = self._package_of(prog["package"]) if prog["kind"] == "rpm" else None
        if d is not None:
            prog["pkg"] = d
        prog["qicon"] = self.row_icon(dict(type="program", prog=prog))
        q = self.ctx.queue
        state = q.state_of(prog["package"]) if prog["kind"] == "rpm" else q.flatpak_state(prog["package"])
        self.ptasks = finder.program_tasks(self.ctx, prog, self.locked_names, state)

    def _package_of(self, name):
        for d in self.packages or ():
            if d["name"] == name:
                return d
        return None

    def search_packages(self, text):
        """zypper search, in a thread, one at a time: the newest text waits for the search before it."""
        text = (text or "").strip()
        if not text or not self.is_active or text == self.pkg_term and self.packages is not None:
            return
        if self._pkg_busy:
            self._pkg_wanted = text
            return
        self._pkg_busy = True
        self._pkg_wanted = None
        self.pkg_term = text
        self.packages = None
        self.pkg_error = ""
        self._fill(keep=True)
        run_async(backend.search, text, on_done=lambda res, err, t=text: self._packages_found(t, res, err))

    def _packages_found(self, text, res, err):
        self._pkg_busy = False
        wanted, self._pkg_wanted = self._pkg_wanted, None
        if text == self.pkg_term:
            self.packages = list(res or []) if not err else []
            self.pkg_error = str(err)[:200] if err else ""
        if wanted and wanted != text and wanted == self.text:
            self.search_packages(wanted)
            return
        if self.is_active and text == self.text:
            self._program_tasks()
            self._fill(keep=True)

    # ------------------------------------------------------------ the list
    def _refill(self):
        """The same text, again: the queue or the locks changed. The tasks of the program follow (“Install X” goes
        once it is prepared)."""
        if not self.is_active:
            return
        self._program_tasks()
        self._fill(keep=True)

    def _fill(self, keep=False):
        """The rows, in groups. keep: the same text (the packages arrived, the queue changed): the chosen row stays
        chosen; else the first row is chosen."""
        if not self.is_active:
            return
        same = keep and self._filled_text == self.text
        cur = self.current_row()
        cur_key = cur.get("key") if cur and same else None
        picked = getattr(self, "_picked_in", None) == self.text
        if cur_key and not picked and (cur_key == ("online",) or cur.get("close")):
            # chosen on its own while there was nothing else: the packages have come, and Enter is for the first one
            cur_key, same = None, False
        # a task of the program that went (“Install X”, once it is prepared): its program is chosen, and its card
        # says what is prepared, with “Leave as it is”
        then_key = None
        if cur_key and cur.get("type") == "task" and cur["task"].program and self.subject:
            then_key = ("program", self.subject["kind"], self.subject["package"])
        rows = []

        def group(title, items):
            if not items:
                return
            if rows:
                rows.append(dict(type="gap"))
            rows.append(dict(type="header", text=title))
            rows.extend(items)
            rows[-1]["last"] = True

        text = self.text
        progs = [dict(type="program", prog=p, key=("program", p["kind"], p["package"])) for p in self.programs]
        if not progs and self.catalogue_loading:
            progs = [dict(type="note", text=_("Reading the catalogue of programs…"))]
        ptasks = [dict(type="task", task=t, key=("task", t.id)) for t in self.ptasks]
        tasks = [dict(type="task", task=t, key=("task", t.id)) for t in self.tasks]
        opts = [dict(type="option", opt=o, key=("option", o.key)) for o in self.options]
        pkgs = self._package_rows()
        with_name = _("Tasks with {name}").format(name=self.subject["name"]) if self.subject else ""
        if self.programs_first:
            group(_("Programs"), progs)
            group(with_name, ptasks)
            group(_("Tasks"), tasks)
        else:
            group(_("Tasks"), tasks)
            group(_("Programs"), progs)
            group(with_name, ptasks)
        group(_("Options"), opts)
        nothing = not (self.programs or tasks or opts)
        # nothing has all the words: the programs that have some, or nearly (they go when the packages have them)
        close = [dict(type="program", prog=p, key=("program", p["kind"], p["package"]), close=True)
                 for p in self.nearly if nothing and (not self.packages or picked and cur_key and cur.get("close"))]
        if pkgs is not None:
            group(_("Packages") if not nothing or self.packages else _("Programs and packages"), pkgs)
        elif nothing and not self.catalogue_loading:
            hint = (_("Searching the packages of your repositories…") if self._pkg_busy else
                    _("Nothing found yet. Enter searches the packages of your repositories too."))
            group(_("Programs and packages"), [dict(type="note", text=hint)])
        group(_("Perhaps you are looking for"), close)
        online = dict(type="online", key=("online",))
        if rows:
            rows.append(dict(type="gap"))
        rows.append(dict(online, last=True, solo=True))
        self.rows = rows
        self._filled_text = text
        self.list.blockSignals(True)
        try:
            self.list.clear()
            choose = then_item = None
            for row in rows:
                it = QListWidgetItem(self.list)
                it.setData(ROW_ROLE, row)
                if row["type"] != "gap":  # what a screen reader says of the row (the delegate draws it)
                    it.setData(Qt.ItemDataRole.AccessibleTextRole, self.row_name(row))
                if row["type"] in ("header", "gap", "note"):
                    it.setFlags(Qt.ItemFlag.NoItemFlags)
                else:
                    it.setToolTip(tip_text(self._row_tip(row)))
                    it.setData(Qt.ItemDataRole.AccessibleDescriptionRole, self.row_description(row))
                    if choose is None and (cur_key is None or row.get("key") == cur_key):
                        choose = it
                    if then_key and row.get("key") == then_key:
                        then_item = it
            if choose is None:
                choose = then_item
            if choose is None:
                choose = next((self.list.item(i) for i in range(self.list.count())
                               if self.list.item(i).flags() & Qt.ItemFlag.ItemIsSelectable), None)
            if choose is not None:
                self.list.setCurrentItem(choose)
        finally:
            self.list.blockSignals(False)
        self._chosen(self.list.currentItem(), quiet=same)

    def _package_rows(self):
        """The first packages found (not the programs already shown), then “and N more packages…”; None while
        they are not searched; a grey line while zypper looks or when it found nothing."""
        waiting = self._pkg_wanted == self.text or self._pkg_busy and self.pkg_term == self.text
        if waiting:
            return [dict(type="note", text=_("Searching the packages of your repositories…"))]
        if self.packages is None or self.pkg_term != self.text:
            return None
        if self.pkg_error:
            return [dict(type="note", text=_("The search failed: {error}").format(error=self.pkg_error))]
        shown = {p["package"] for p in self.programs if p["kind"] == "rpm"}
        q = finder.fold(self.text)
        found = sorted(self.packages, key=lambda d: (finder.fold(d["name"]) != q,
                                                     not finder.fold(d["name"]).startswith(q),
                                                     not d.get("installed"), d["name"]))
        rest = [d for d in found if d["name"] not in shown]
        if not self.packages:
            return [dict(type="note", text=(_("No package is called “{text}”.") if self.nearly else _(
                "No package is called “{text}”. The names of packages are in English.")).format(text=self.text))]
        rows = [dict(type="package", d=d, key=("package", d["name"])) for d in rest[:FIRST_PACKAGES]]
        more = len(rest) - FIRST_PACKAGES
        if more > 0:
            rows.append(dict(type="more", n=more, key=("more",), text=ngettext(
                "and {n} more package…", "and {n} more packages…", more).format(n=QLocaleNum(more))))
        if not rows:
            rows = [dict(type="note", text=_("Every package found is in Programs above."))]
        return rows

    def current_row(self):
        it = self.list.currentItem()
        return it.data(ROW_ROLE) if it is not None else None

    def move(self, key):
        """↑ ↓ (and the pages) over the rows that can be chosen, skipping titles and grey lines."""
        n = self.list.count()
        if not n:
            return
        cur = self.list.currentRow()
        step = -1 if key in (Qt.Key.Key_Up, Qt.Key.Key_PageUp) else 1
        jumps = 5 if key in (Qt.Key.Key_PageUp, Qt.Key.Key_PageDown) else 1
        i = cur
        found = cur
        while jumps:
            i += step
            if i < 0 or i >= n:
                break
            if self.list.item(i).flags() & Qt.ItemFlag.ItemIsSelectable:
                found = i
                jumps -= 1
        if found != cur and found >= 0:
            self.list.setCurrentRow(found)
            self.list.scrollToItem(self.list.item(found))

    # ------------------------------------------------------------ what a row says (the delegate asks)
    def row_icon(self, row):
        t = row.get("type")
        if t == "program":
            p = row["prog"]
            key = ("prog", p["kind"], p["package"])
            if key not in self._icons:
                ic = QIcon()
                spec = p.get("icon") or ""
                if spec.startswith("/"):
                    ic = QIcon(spec)
                elif spec:
                    ic = QIcon.fromTheme(spec)
                if ic.isNull() and p["kind"] == "rpm":
                    ic = self.pkg_icon(dict(name=p["package"]))
                if ic.isNull():
                    ic = icon("application-vnd.flatpak.ref" if p["kind"] == "flatpak" else "package-x-generic",
                              "package-x-generic")
                self._icons[key] = ic
            return self._icons[key]
        if t == "package":
            return self.pkg_icon(row["d"])
        if t == "task":
            return _icon(row["task"].icon, "system-run")
        if t == "option":
            return _icon(row["opt"].icon, "configure")
        if t == "online":
            return icon("internet-services", "internet-web-browser", "applications-internet")
        return None

    def row_texts(self, row):
        t = row.get("type")
        if t == "program":
            p = row["prog"]
            if p.get("twin"):  # the same program as one you have: the row says it
                return p.get("shown_name") or p["name"], finder.twin_text(p["twin"])
            return p.get("shown_name") or p["name"], p.get("summary") or p["package"]
        if t == "package":
            d = row["d"]
            return d["name"], d.get("summary") or ""
        if t == "task":
            return row["task"].title, self.task_line(row["task"])
        if t == "option":
            return row["opt"].title, _("Option · {where}").format(where=finder.option_where(self.ctx, row["opt"]))
        if t == "online":
            return (_("Also online: “{text}”…").format(text=self.text),
                    _("The openSUSE Build Service, Fedora COPR, Flathub and its authors' web site: what each one is "
                      "good for"))
        return row.get("text", ""), ""

    def task_line(self, task):
        """The grey line of a task: a figure when it is known (what it frees…), else what it is; and its place."""
        extra = ""
        if task.id in ("clean", "purge"):
            figs = finder.figures_known(task.id)
            if figs is None:
                self.want_figures(task.id)
            elif task.id == "clean" and figs:
                extra = _("frees {size}").format(size=figs[0][0])
            elif task.id == "purge" and len(figs) > 1:
                n = int(figs[1][0])
                extra = ngettext("{n} can go", "{n} can go", n).format(n=n) if n else _("none to remove")
        elif task.id == "update_all":
            n = self._update_count()
            if n:
                extra = ngettext("{n} to update", "{n} to update", n).format(n=n)
        elif task.id == "keys_unused":
            page = self.ctx.pages.get("keys")
            if getattr(page, "keys", None):
                n = len(page.unused())
                extra = ngettext("{n} key", "{n} keys", n).format(n=n) if n else _("none now")
        elif task.id == "undo_last":
            op = finder.last_operation()
            if op is not None:
                from .operations import what_text, when_text
                extra = (what_text(op) or op.get("title", "")) + ", " + when_text(op["time"])
        if task.program is not None:  # TASKS WITH …: what it does, in a few words
            return extra or task.summary
        place = _place_name(task.page) if task.page else ""
        return " · ".join(x for x in (extra, place) if x) or task.summary

    def _update_count(self):
        up = self.ctx.pages.get("updates")
        found = getattr(up, "up_found", None) or {}
        if getattr(up, "up_pending", None):
            return 0
        try:
            return sum(len([r for r in v or [] if not r.get("error")]) for v in found.values())
        except (AttributeError, TypeError):
            return 0

    def row_pill(self, row):
        """Where a program or a package comes from, and the colour of its pill."""
        if row["type"] == "program":
            p = row["prog"]
            if p["kind"] == "flatpak":
                return p.get("origin_name") or p.get("remote") or "Flatpak", BLUE
            d = self._package_of(p["package"])
            repo = self._repo_of(d) if d else ""
            if not repo and "origin" in (p.get("entry") or ()):  # one you have: its pill of Programs
                text, color = finder.badge(self.ctx, p["entry"])
                if text:
                    return text, color or self._repo_color(text)
            return repo or p.get("origin_name") or "openSUSE", self._repo_color(repo or "openSUSE")
        repo = self._repo_of(row["d"])
        return repo, self._repo_color(repo)

    @staticmethod
    def _repo_of(d):
        v = (d.get("installed") or d.get("best") or (d.get("versions") or [None])[0]) or {}
        repo = v.get("repo") or ""
        if repo in ("@System", "(System Packages)"):
            return _("no repository")
        return repo

    @staticmethod
    def _repo_color(repo):
        r = (repo or "").lower()
        if r.startswith(("repo-", "opensuse", "update", "download.opensuse")) or r in ("oss", "non-oss"):
            return GREEN
        if r == _("no repository").lower():
            return GREY
        return PURPLE

    def row_state(self, row):
        """Installed, Prepared…, Locked, Update available: what a program or a package is now."""
        q = self.ctx.queue
        if row["type"] == "program" and row["prog"]["kind"] == "flatpak":
            p = row["prog"]
            st = q.flatpak_state(p["package"])
            if st == "flatpak-install":
                return _("Prepared"), BLUE
            if st == "flatpak-uninstall":
                return _("Prepared: to be removed"), RED
            if st == "flatpak-update":
                return _("Prepared: to be updated"), BLUE
            return (_("Installed"), GREEN) if p.get("installed") else ("", None)
        if row["type"] == "program":
            name = row["prog"]["package"]
            installed = bool(row["prog"].get("installed"))
        else:
            name = row["d"]["name"]
            installed = bool(row["d"].get("installed"))
        st = q.state_of(name)
        if st == "install":
            return (_("Prepared: to be updated") if installed else _("Prepared")), BLUE
        if st == "remove":
            return _("Prepared: to be removed"), RED
        if any(a.target == name for a in q.of("lock")):
            return _("Prepared: to be locked"), BLUE
        if any(a.target == name for a in q.of("unlock")):
            return _("Prepared: to be unlocked"), BLUE
        if name in self.locked_names:
            return _("Locked"), None
        if installed and name in self.updates:
            return _("Update available"), BLUE
        return (_("Installed"), GREEN) if installed else ("", None)

    def option_on(self, opt):
        return opt.value(getattr(self.ctx, "settings", {}))

    def _row_tip(self, row):
        title, sub = self.row_texts(row)
        how = self._row_how(row)
        return "\n".join(x for x in (title, sub, how) if x)

    def row_name(self, row):
        """The row in words, for a screen reader: its title and its line (a group's title, a grey line)."""
        if row.get("type") in ("header", "note"):
            return row.get("text", "")
        title, sub = self.row_texts(row)
        return ", ".join(x for x in (title, sub) if x)

    def row_description(self, row):
        """How the row is (where it comes from, installed, prepared; an option on or off) and what Enter does."""
        t = row.get("type")
        parts = []
        if t in ("program", "package"):
            pill = self.row_pill(row)[0]
            state = self.row_state(row)[0]
            parts += [x for x in (pill, state) if x]
        elif t == "option":
            parts.append(_("Switched on") if self.option_on(row["opt"]) else _("Switched off"))
        parts.append(self._row_how(row))
        return ". ".join(x for x in parts if x)

    def _row_how(self, row):
        t = row["type"]
        if t in ("program", "package"):
            return _("Enter or a double click: open it in Programs, with every place it comes from.")
        if t == "task":
            task = row["task"]
            how = task.default()
            if how == "card":  # it does something now: only its button on the card does it
                label = task.now_label if task.now else (task.buttons[0][0] if task.buttons else "")
                return _("Enter or a double click takes you to “{what}” on the card: only that button does it.").format(
                    what=label.rstrip("…").rstrip())
            what = {"now": task.now_label, "prepare": task.prepare_label}.get(how, "")
            if how == "open":
                page = self.ctx.pages.get(task.open)
                what = _("Open {place}").format(place=getattr(page, "title", "") or task.open)
            return _("Enter or a double click: {what}").format(what=what.rstrip("…").rstrip()) if what else ""
        if t == "option":
            return _("A click on the switch or Space turns it on or off; Enter takes you to its switch on the card.")
        if t == "more":
            return _("Opens Programs with every package found.")
        if t == "online":
            return _("Opens “Search online…” at its Compare tab. Only the name is sent.")
        return ""

    # ------------------------------------------------------------ the card
    def _picked(self, item):
        """Someone chose a row (the arrows, a click): it stays chosen while more results arrive."""
        self._picked_in = self.text
        self._chosen(item)

    def _chosen(self, item, quiet=False):
        row = item.data(ROW_ROLE) if item is not None else None
        self.list.viewport().update()  # "Enter" moves with the chosen row
        if not row:
            return
        t = row["type"]
        if t in ("program", "package"):
            if quiet and self.cards.currentWidget() is self.details and self.details.current and \
                    self.details.current["name"] == self._name_of(row):
                d = self._package_of(self._name_of(row))
                if d is not None and row["type"] == "program" and row["prog"]["kind"] == "rpm":
                    self.details.refine(d)
                else:
                    self.details.refresh()
                return
            self._card_timer.start()  # the card asks zypper and rpm: once the selection stops moving
            return
        self._card_timer.stop()
        if t == "task":
            self.task_card.show_task(row["task"], self.task_line(row["task"]))
            self.cards.setCurrentWidget(self.task_card)
        elif t == "option":
            self.option_card.show_option(row["opt"])
            self.cards.setCurrentWidget(self.option_card)
        elif t == "more":
            n = row["n"]
            self.note_card.show_note("system-software-install", ngettext(
                "{n} more package", "{n} more packages", n).format(n=QLocaleNum(n)), _(
                "Programs shows every package found for “{text}”, each with its card.").format(text=self.text),
                [(_("Show them in Programs"), "go-next", lambda: self.activate(row),
                  _("Opens Programs with this search."))])
            self.cards.setCurrentWidget(self.note_card)
        elif t == "online":
            self.note_card.show_note(
                "internet-services", _("Also online: “{text}”").format(text=self.text),
                _("Zypp Desk looks for it in the openSUSE Build Service, in Fedora COPR, in Flathub and on its "
                  "authors' web site, and says what is good and bad about each place. Only the name you typed is "
                  "sent. Nothing changes until you prepare something there and confirm it."),
                [(_("Search online…"), "internet-services", lambda: self.activate(row),
                  _("Look for it in the openSUSE Build Service, in Fedora COPR and on Flathub"))])
            self.cards.setCurrentWidget(self.note_card)

    @staticmethod
    def _name_of(row):
        return row["prog"]["package"] if row["type"] == "program" else row["d"]["name"]

    def _load_card(self):
        row = self.current_row()
        if not row or row["type"] not in ("program", "package"):
            return
        self.cards.setCurrentWidget(self.details)
        if row["type"] == "package":
            self.details.set_custom(None)
            self.details.load(row["d"])
            return
        p = row["prog"]
        if p["kind"] == "rpm":
            d = self._package_of(p["package"]) or finder.package_dict(p)
            self.details.set_custom(None)
            # the program's name for the title and the buttons, as its row says it ("Kdenlive" for kdenlive)
            self.details.load(d, {"title": p["name"]} if p.get("name") else None)
            return
        self._show_flatpak(p)

    def _show_flatpak(self, p):
        """A Flatpak app of the catalogue: Information and its own button (Install or Uninstall), prepared."""
        e = html.escape
        installed = bool(p.get("installed"))
        st, _c = self.row_state(dict(type="program", prog=p))
        rows = [(_("Comes from"), e(p.get("origin_name") or p.get("remote") or "")),
                (_("App ID"), e(p["package"])),
                (_("State"), e(st or (_("Installed") if installed else finder.twin_text(p["twin"]) if p.get("twin")
                                      else _("Not installed"))))]
        from .pkgdetails import table
        body = table(rows) + ABOUT + f"<p style='color:{GREY}'>" + e(_("Flatpak apps run isolated from the system and bring what they need with "
                                         "them; they take more space and are updated apart from zypper.")) + "</p>"
        self.details.set_custom(None)
        self.details.show_simple(p.get("shown_name") or p["name"], p.get("summary") or "",
                                 self.row_icon(dict(type="program", prog=p)), body,
                                 about=("flatpak", p["package"]))
        q = self.ctx.queue.flatpak_state(p["package"])
        if q:  # prepared already: “Leave as it is”, as on a package's card
            self.details.keep_flatpak(p["package"])
            return
        task = next((t for t in finder.program_tasks(self.ctx, p, (), q) if t.id in ("p_install", "p_uninstall")),
                    None)
        if task is not None:
            self.details.set_custom(task.now_label, lambda t=task: self.run_task(t, "now"),
                                    task.what + ("\n" + task.command if task.command else ""), queue=True, asks=True,
                                    install=task.id == "p_install")
        # (the card's grey line shows with that button: PackageDetails.set_custom → set_buttons)

    def want_figures(self, tid):
        """Work out the figures of a task (the size of the cache…) in a thread, once a minute at most."""
        if tid in self._figs_asked:
            return
        self._figs_asked.add(tid)

        def done(_res, _err, t=tid):
            self._figs_asked.discard(t)
            if not self.is_active:
                return
            self.list.viewport().update()
            row = self.current_row()
            if row and row["type"] == "task" and row["task"].id == t:
                self.task_card.show_figures(row["task"])
                self.task_card.summary.setText(row["task"].summary or self.task_line(row["task"]))
        run_async(finder.figures, tid, on_done=done)

    # ------------------------------------------------------------ doing
    def activate_current(self):
        """Enter: what is chosen (the first row when nothing is). With no row at all, the packages are searched."""
        if self._local_timer.isActive():  # typed just now: the results first
            self._local_timer.stop()
            self._look_local()
        row = self.current_row()
        if row is None:
            first = next((self.list.item(i) for i in range(self.list.count())
                          if self.list.item(i).flags() & Qt.ItemFlag.ItemIsSelectable), None)
            row = first.data(ROW_ROLE) if first is not None else None
        close = row is not None and row.get("close") and getattr(self, "_picked_in", None) != self.text
        if row is None or ((row["type"] == "online" or close) and not (self.programs or self.tasks or self.options)
                           and self.packages is None and len(self.text) >= finder.MIN_LETTERS):
            self._pkg_timer.stop()
            self.search_packages(self.text)
            return
        self.activate(row)

    def activate(self, row):
        """Enter, a double click, or a click on a link row (“Also online…”, “and N more…”). It never runs anything
        and never changes anything: a program opens in Programs, a page opens, a change is prepared (after the
        page's question when it has one); a task that does something now (finder.Task.default: 'card') and an
        option only get the keyboard on their button or switch on the card, which is the only way to do them."""
        t = row.get("type")
        if t in ("program", "package"):
            self.open_programs(self._name_of(row))
        elif t == "task":
            task = row["task"]
            how = task.default()
            if how == "open":
                self.open_page(task.open)
            elif how == "card":
                self.focus_card(row)
            elif how in ("now", "prepare"):  # ('now': only when it opens a page, a list or a window)
                self.run_task(task, how)
        elif t == "option":
            self.focus_card(row)
        elif t == "more":
            self.open_programs(self.text)
        elif t == "online":
            from .findrepo import FindRepoDialog
            FindRepoDialog(self.ctx, term=self.text, parent=self).exec()  # (it deletes itself when it closes)

    def _show_row(self, row):
        """Choose this row (its card shows), when it is not the chosen one. (An item gives a copy of its row: rows
        are compared by what they hold.)"""
        cur = self.list.currentItem()
        if cur is not None and cur.data(ROW_ROLE) == row:
            return
        for i in range(self.list.count()):
            it = self.list.item(i)
            if it.data(ROW_ROLE) == row:
                self.list.setCurrentItem(it)
                return

    def focus_card(self, row):
        """The keyboard on the button that does the task (or on the option's switch), on its card. Nothing runs:
        Space or a click on that button does it."""
        self._show_row(row)
        if row.get("type") == "option":
            target = self.option_card.switch
        else:
            if self.cards.currentWidget() is not self.task_card or self.task_card.task is not row.get("task"):
                self.task_card.show_task(row["task"], self.task_line(row["task"]))
                self.cards.setCurrentWidget(self.task_card)
            target = self.task_card.target_btn
        if target is not None:
            keyboard_to(target)

    def run_task(self, task, how, sender=None):
        """A button of the task's card (or Enter, for a change that is only prepared, or a page that opens)."""
        fn = task.now if how == "now" else task.prepare
        self.busy_button = sender if isinstance(sender, QPushButton) else None
        try:
            if fn is not None:
                fn(self.ctx, self)
        finally:
            self.busy_button = None
        if self.is_active:
            self._refill_timer.start()

    def open_page(self, key):
        self.ctx.go(key)
        focus = getattr(self.ctx, "_focus_page", None)
        if focus is not None:  # and the keyboard goes to it too, not to the first button of the window
            focus(key)

    def open_settings(self, opt):
        """Settings, at the card of the option (its pill does the same)."""
        self.ctx.go("settings")
        page = self.ctx.pages.get("settings")
        card = getattr(page, opt.card, None) if opt is not None else None
        show = getattr(page, "show_card", None)
        if card is not None and callable(show):
            QTimer.singleShot(0, lambda: show(card))  # once the page is shown and laid out

    def open_programs(self, term):
        """Programs with this search (its own search when it has one; else Packages)."""
        page = self.ctx.pages.get("programs")
        fn = getattr(page, "search", None)
        if callable(fn):
            self.ctx.go("programs")
            fn(term)
            return
        pk = self.ctx.pages.get("packages")
        if pk is None:
            return
        self.ctx.go("packages")
        pk.term.setText(term)
        pk.search()

    def download(self, prog, which):
        """“Download the package of X”: the card's own Download (it asks where, then zypper download as you)."""
        if not prog:
            return
        d = prog.get("pkg") or self._package_of(prog["package"]) or finder.package_dict(prog)
        if not self.details.current or self.details.current["name"] != d["name"]:
            self.details.set_custom(None)
            self.details.load(d)
        self._card_timer.stop()
        self.cards.setCurrentWidget(self.details)  # its Download button says how the download goes
        self.details.download_current(which == "source")

    def toggle_option(self, opt, on=None):
        on = (not self.option_on(opt)) if on is None else bool(on)
        finder.set_option(self.ctx, opt.key, on)
        self.list.viewport().update()
        row = self.current_row()
        if row and row.get("type") == "option" and row["opt"].key == opt.key:
            self.option_card.show_option(opt)

    def _queue_changed(self):
        if not self.is_active:
            return
        self._refill_timer.start()  # the tasks of the program (Install or Remove) and the states
        if self.cards.currentWidget() is self.details:
            self.details.refresh()


def QLocaleNum(n):
    from PySide6.QtCore import QLocale
    return QLocale().toString(int(n))
