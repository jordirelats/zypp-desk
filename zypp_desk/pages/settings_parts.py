# SPDX-License-Identifier: GPL-3.0-or-later
"""The pieces of Settings (redesign 2.0): a card with an icon and a title, one option per row (what it is at the
left, with a grey line under it, and its control at the right), a grid of cards that wraps into fewer columns when
the window is narrow, and the pills of the page's header."""

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtGui import QPainter, QPalette
from PySide6.QtWidgets import (QComboBox, QFrame, QGridLayout, QHBoxLayout, QLabel, QSizePolicy, QToolButton,
                               QVBoxLayout, QWidget)

from ..i18n import _
from ..question import enter_presses
from ..ui import Card, FlowLayout, heading, icon, muted

PILL_STYLE = ("QToolButton { border: 1px solid rgba(127,140,141,0.45); border-radius: 13px; padding: 2px 9px;"
              " background: palette(base); }"
              "QToolButton:hover { background: rgba(29,153,243,0.10); border-color: rgba(29,153,243,0.55); }"
              "QToolButton:pressed { background: rgba(29,153,243,0.20); }")
FLASH_STYLE = ("QFrame#card { border: 2px solid #1d99f3; border-radius: 12px; background: palette(base); }")


class ClickLabel(QLabel):
    """A label that says when it is clicked: the words of a switch turn it on and off, as in Plasma."""
    clicked = Signal()

    def mouseReleaseEvent(self, ev):
        if ev.button() == Qt.MouseButton.LeftButton and self.rect().contains(ev.position().toPoint()):
            self.clicked.emit()
        super().mouseReleaseEvent(ev)


def small(lbl, scale=0.92):
    f = lbl.font()
    f.setPointSizeF(f.pointSizeF() * scale)
    lbl.setFont(f)
    return lbl


class OptionRow(QWidget):
    """One option: its name and, under it in grey, what it means; its control (a switch, a list, buttons) at the
    right, or under the words when there are several long buttons (below=True). A click on the name of a switch
    turns it on or off, unless title_toggles=False (a switch that runs something as root at once: only the switch
    itself). Without a tip, the name says what its first control says."""

    def __init__(self, title, sub="", controls=(), tip="", below=False, parent=None, title_toggles=True):
        super().__init__(parent)
        self.controls = list(controls)
        h = QHBoxLayout(self)
        h.setContentsMargins(0, 7, 0, 7)
        h.setSpacing(12)
        v = QVBoxLayout()
        v.setSpacing(1)
        self.title = ClickLabel(title, self)
        self.title.setWordWrap(True)
        self.title.setTextFormat(Qt.TextFormat.PlainText)
        v.addWidget(self.title)
        self.sub = small(muted(sub, self))
        self.sub.setTextFormat(Qt.TextFormat.PlainText)
        self.sub.setVisible(bool(sub))
        v.addWidget(self.sub)
        h.addLayout(v, 1)
        if below:
            box = QWidget(self)
            flow = FlowLayout(box, spacing=6)
            for c in self.controls:
                flow.addWidget(c)
            v.addSpacing(4)
            v.addWidget(box)
        else:
            for c in self.controls:
                h.addWidget(c, 0, Qt.AlignmentFlag.AlignVCenter)
        first = self.controls[0] if self.controls else None
        if first is not None and getattr(first, "isCheckable", lambda: False)():
            if title_toggles:
                self.title.clicked.connect(lambda: first.click() if first.isEnabled() else None)
                self.title.setCursor(Qt.CursorShape.PointingHandCursor)
            first.setAccessibleName(title)
        elif isinstance(first, QComboBox) and not first.accessibleName():
            first.setAccessibleName(title)  # a list of choices is read with the name of its option
        if tip:
            self.set_tip(tip)
        elif first is not None and first.toolTip():
            # the name, which a click on it may switch, says what the control says
            self.title.setToolTip(first.toolTip())
            self.sub.setToolTip(first.toolTip())

    def set_tip(self, tip):
        self.title.setToolTip(tip)
        self.sub.setToolTip(tip)
        for c in self.controls:
            if not c.toolTip():
                c.setToolTip(tip)

    def set_sub(self, text, color=None):
        self.sub.setText(text)
        self.sub.setStyleSheet(f"color: {color};" if color else "color: palette(placeholder-text);")
        self.sub.setVisible(bool(text))


def separator(parent=None):
    f = QFrame(parent)
    f.setFixedHeight(1)
    f.setStyleSheet("background: rgba(127, 140, 141, 0.22); border: none;")
    return f


class SettingsCard(Card):
    """A card of Settings: an icon and its title, then its options, with a thin line between them."""

    def __init__(self, title, icon_name, parent=None):
        super().__init__(None, parent)
        self.lay.setContentsMargins(14, 10, 14, 8)
        self.lay.setSpacing(0)
        head = QHBoxLayout()
        head.setSpacing(8)
        pic = QLabel(self)
        pic.setPixmap(icon(icon_name, "configure").pixmap(20, 20))
        head.addWidget(pic)
        head.addWidget(heading(title, 1.0, self))
        head.addStretch(1)
        self.lay.addLayout(head)
        self.lay.addSpacing(6)
        self.rows = []
        self.title_text = title

    def add(self, row):
        self.lay.addWidget(separator(self))
        self.lay.addWidget(row)
        self.rows.append(row)
        return row

    def flash(self):
        """Says "here" for a moment: a pill of the header was pressed."""
        self.setStyleSheet(FLASH_STYLE)
        QTimer.singleShot(1300, lambda: self.setStyleSheet(""))


class CardGrid(QWidget):
    """Cards in equal columns, as many as fit (each at least min_width wide); each card as tall as it needs, at the
    top of its row. Narrower, the cards go into fewer columns: the window is never made wider."""

    def __init__(self, min_width=330, spacing=12, parent=None, top=True):
        super().__init__(parent)
        self.min_width = min_width
        self.top = top  # each card as tall as it needs (else as tall as the tallest of its row)
        self.grid = QGridLayout(self)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setSpacing(spacing)
        self.items = []
        self.left_out = set()  # cards that are not shown (set_shown)
        self.cols = 0
        self.one_row = None  # card -> the width it needs to go with all the others in one row (None: min_width)

    def add(self, w):
        if w.parentWidget() is not self:
            w.setParent(self)
        self.items.append(w)
        self._place(force=True)

    def clear(self):
        """Every card out, and deleted."""
        for w in self.items:
            self.grid.removeWidget(w)
            w.hide()
            w.deleteLater()
        self.items = []
        self.left_out = set()
        self.cols = 0

    def set_shown(self, w, on):
        (self.left_out.discard if on else self.left_out.add)(w)
        self._place(force=True)

    def shown(self):
        return [w for w in self.items if w not in self.left_out]

    def columns_for(self, width):
        """As many as fit, but the rows as even as they can be: 6 cards in 4 columns would leave 2 alone in the
        second row, in 3 columns they make two rows of 3."""
        sp = self.grid.spacing()
        n = len(self.shown()) or 1
        fit = max(1, min(n, (max(0, width) + sp) // (self.min_width + sp)))
        if fit == n > 2 and self.one_row is not None:
            # all in one row only when none is cramped in it (a title in two lines, a word alone): else two rows
            if max(self.one_row(w) for w in self.shown()) > (width - sp * (n - 1)) // n:
                fit = n - 1
        rows = -(-n // fit)
        return -(-n // rows)

    def _place(self, force=False):
        width = self.width() if self.isVisible() else (self.parentWidget().width() if self.parentWidget() else 1000)
        cols = self.columns_for(width)
        if cols == self.cols and not force:
            return
        self.cols = cols
        for w in self.items:
            self.grid.removeWidget(w)
        for i, w in enumerate(self.shown()):
            if self.top:
                self.grid.addWidget(w, i // cols, i % cols, Qt.AlignmentFlag.AlignTop)
            else:
                self.grid.addWidget(w, i // cols, i % cols)
            w.show()  # (a card made while the grid is on screen waits for this)
        for w in self.left_out:
            w.hide()
        for c in range(max(cols, self.grid.columnCount())):
            self.grid.setColumnStretch(c, 1 if c < cols else 0)

    def relayout(self):
        self._place(force=True)

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        self._place()

    def showEvent(self, ev):
        super().showEvent(ev)
        self._place()

    def minimumSizeHint(self):
        s = super().minimumSizeHint()
        return QSize(min(s.width(), self.min_width), s.height())


class AdvancedLine(QToolButton):
    """“▸ Advanced · Downloads · The terminal · For experts”: a line from side to side that shows or hides the cards
    under it. It is checked while they show."""

    def __init__(self, names, parent=None):
        super().__init__(parent)
        self.names = names
        self.setCheckable(True)
        self.setObjectName("advancedline")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setStyleSheet("QToolButton#advancedline { border: 1px solid rgba(127,140,141,0.35); border-radius: 10px;"
                           " background: palette(base); }"
                           "QToolButton#advancedline:hover { background: rgba(29,153,243,0.10); }"
                           "QToolButton#advancedline:focus { border: 2px solid palette(highlight); }")
        self.setToolTip(_("Shows or hides the options that hardly anybody needs to change."))
        enter_presses(self)  # (it only shows or hides)
        self.toggled.connect(self._say)
        self._say(False)

    def _say(self, on):
        self.setAccessibleName(_("Advanced"))
        self.setAccessibleDescription(", ".join(self.names) + ". " + (_("They show.") if on else _("They are hidden.")))
        self.update()

    def sizeHint(self):
        return QSize(self.fontMetrics().horizontalAdvance(_("Advanced")) + 60, self.fontMetrics().height() + 22)

    def minimumSizeHint(self):
        return self.sizeHint()

    def paintEvent(self, ev):
        super().paintEvent(ev)
        p = QPainter(self)
        r = self.rect().adjusted(14, 0, -14, 0)
        p.setPen(self.palette().color(QPalette.ColorRole.WindowText))
        f = self.font()
        bold = self.font()
        bold.setBold(True)
        p.setFont(bold)
        head = ("▾ " if self.isChecked() else "▸ ") + _("Advanced")
        fm = p.fontMetrics()
        p.drawText(r, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, head)
        r.setLeft(r.left() + fm.horizontalAdvance(head) + 14)
        p.setFont(f)
        p.setPen(self.palette().color(QPalette.ColorRole.PlaceholderText))
        p.drawText(r, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                   p.fontMetrics().elidedText(" · ".join(self.names), Qt.TextElideMode.ElideRight, r.width()))
        p.end()


def pill(text, tip, slot, parent=None):
    """A pill of the header: it takes you to a card."""
    b = QToolButton(parent)
    b.setText(text)
    b.setToolTip(tip)
    b.setStyleSheet(PILL_STYLE)
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    if slot is not None:
        b.clicked.connect(slot)
    return b
