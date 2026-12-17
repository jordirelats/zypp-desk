# SPDX-License-Identifier: GPL-3.0-or-later
"""Sources (2.0): the list at the left. Rows in groups (openSUSE · 4, Companies and projects · 15…), each with a dot
(works, does not answer, disabled), its name in bold, its server in grey, and pills at the right ("signed ✓", the
priority, "Prepared: …"). A group title can say "and 12 more ›": a click shows them all.

The rows are plain dicts (made by the page); this file only draws them."""

from PySide6.QtCore import QRect, QSize, Qt, Signal
from PySide6.QtGui import QColor, QContextMenuEvent, QFont, QFontMetrics, QPainter, QPalette
from PySide6.QtWidgets import QFrame, QListWidget, QListWidgetItem, QStyle, QStyledItemDelegate

from ..style import row_hover, row_selected
from .programlist import menu_key

ROW_ROLE = Qt.ItemDataRole.UserRole


def plain(text):
    """A text of a row without its signs (✓, ›, →), for a screen reader."""
    return " ".join(text.replace("✓", "").replace("›", "").replace("→", "-").split())


class RowDelegate(QStyledItemDelegate):
    def sizeHint(self, option, index):
        row = index.data(ROW_ROLE) or {}
        return QSize(200, 30 if row.get("kind") == "header" else 34)

    def paint(self, p, option, index):
        row = index.data(ROW_ROLE)
        if not row:
            return super().paint(p, option, index)
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        pal = option.palette
        r = option.rect
        small = QFont(option.font)
        small.setPointSizeF(option.font.pointSizeF() * 0.86)
        sfm = QFontMetrics(small)
        if row.get("kind") == "header":
            # a band in the colour of the page's background, the title in small grey capitals
            p.fillRect(r, QColor(127, 140, 141, 18))
            p.setPen(QColor(127, 140, 141, 60))
            p.drawLine(r.left(), r.top(), r.right(), r.top())
            f = QFont(small)
            f.setBold(True)
            f.setCapitalization(QFont.Capitalization.AllUppercase)
            f.setLetterSpacing(QFont.SpacingType.PercentageSpacing, 106)
            p.setFont(f)
            right = r.right() - 12
            more = row.get("more_text") or ""
            if more:
                p.setFont(small)
                mw = sfm.horizontalAdvance(more)
                p.setPen(pal.color(QPalette.ColorRole.Link))  # a link to the rest: the theme's colour
                p.drawText(QRect(right - mw, r.top(), mw, r.height()), Qt.AlignmentFlag.AlignVCenter, more)
                right -= mw + 12
                p.setFont(f)
            p.setPen(pal.placeholderText().color())
            p.drawText(QRect(r.left() + 12, r.top(), max(10, right - r.left() - 12), r.height()),
                       Qt.AlignmentFlag.AlignVCenter, QFontMetrics(f).elidedText(
                           row.get("title") or "", Qt.TextElideMode.ElideRight, max(10, right - r.left() - 12)))
            p.restore()
            return
        if option.state & QStyle.StateFlag.State_Selected:
            p.fillRect(r, row_selected())
        elif option.state & QStyle.StateFlag.State_MouseOver:
            p.fillRect(r, row_hover())
        p.setPen(QColor(127, 140, 141, 40))
        p.drawLine(r.left(), r.bottom(), r.right(), r.bottom())
        # the dot
        dot = QColor(row.get("dot") or "#95a5a6")
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(dot)
        cy = r.center().y()
        p.drawEllipse(r.left() + 12, cy - 4, 9, 9)
        # the pills, from the right
        right = r.right() - 10
        for text, color in reversed(row.get("pills") or []):
            text = sfm.elidedText(text, Qt.TextElideMode.ElideRight, 210)
            pw = sfm.horizontalAdvance(text) + 16
            if right - pw < r.left() + 140:
                break
            pr = QRect(right - pw, cy - 10, pw, 20)
            fill = QColor(color)
            fill.setAlpha(34)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(fill)
            p.drawRoundedRect(pr, 10, 10)
            p.setPen(QColor(color))
            p.setFont(small)
            p.drawText(pr, Qt.AlignmentFlag.AlignCenter, text)
            right = pr.left() - 6
        if row.get("arrow"):
            p.setFont(option.font)
            p.setPen(pal.placeholderText().color())
            p.drawText(QRect(right - 14, r.top(), 14, r.height()), Qt.AlignmentFlag.AlignCenter, "›")
            right -= 20
        # the name in bold, then the server in grey
        x = r.left() + 30
        room = max(20, right - x - 8)
        bold = QFont(option.font)
        bold.setBold(True)
        bold.setItalic(bool(row.get("italic")))
        bold.setStrikeOut(bool(row.get("strike")))
        bfm = QFontMetrics(bold)
        title = bfm.elidedText(row.get("title") or "", Qt.TextElideMode.ElideRight, int(room * 0.7))
        p.setFont(bold)
        p.setPen(QColor(row["title_color"]) if row.get("title_color") else pal.text().color())
        tw = bfm.horizontalAdvance(title)
        p.drawText(QRect(x, r.top(), tw + 2, r.height()), Qt.AlignmentFlag.AlignVCenter, title)
        sub = row.get("sub") or ""
        if sub and room - tw - 8 > 30:
            p.setFont(option.font)
            p.setPen(pal.placeholderText().color())
            p.drawText(QRect(x + tw + 8, r.top(), room - tw - 8, r.height()), Qt.AlignmentFlag.AlignVCenter,
                       QFontMetrics(option.font).elidedText(sub, Qt.TextElideMode.ElideRight, room - tw - 8))
        p.restore()


class SourceList(QListWidget):
    """The rows of the page; header_clicked(group) when a group title with "more" is clicked; menu_requested(where)
    for the right button (a QPoint in the viewport) or the menu key and Shift+F10 (None: the row chosen)."""
    header_clicked = Signal(str)
    menu_requested = Signal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setItemDelegate(RowDelegate(self))
        self.setMouseTracking(True)
        self.setUniformItemSizes(False)
        self.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        self.setStyleSheet("QListWidget { background: transparent; }")
        self.itemClicked.connect(self._clicked)
        self.items = {}

    def fill(self, rows, current=None):
        """Show these rows; the one with the key current stays selected. Returns its item, or None."""
        self.blockSignals(True)
        self.clear()
        self.items = {}
        chosen = None
        for row in rows:
            it = QListWidgetItem(row.get("title") or "")  # to find a row by typing
            it.setData(ROW_ROLE, row)
            if row.get("tip"):
                it.setToolTip(row["tip"])
            # what a screen reader says: the name and the server, then the dot and the pills in words
            spoken = ", ".join(x for x in (row.get("title"), row.get("sub")) if x)
            if row.get("kind") == "header" and row.get("more_text"):
                spoken = ", ".join(x for x in (row.get("title"), plain(row["more_text"])) if x)
            it.setData(Qt.ItemDataRole.AccessibleTextRole, spoken)
            said = row.get("said")
            if said is None:
                said = ", ".join(plain(t) for t, _c in row.get("pills") or ())
            it.setData(Qt.ItemDataRole.AccessibleDescriptionRole, said)
            if row.get("kind") == "header":
                it.setFlags(Qt.ItemFlag.ItemIsEnabled if row.get("more_text") else Qt.ItemFlag.NoItemFlags)
            else:
                it.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
                self.items[row["key"]] = it
                if row["key"] == current:
                    chosen = it
            self.addItem(it)
        if chosen is not None:
            self.setCurrentItem(chosen)
            chosen.setSelected(True)
        self.blockSignals(False)
        return chosen

    def _first_last(self, last):
        rows = range(self.count() - 1, -1, -1) if last else range(self.count())
        for i in rows:
            it = self.item(i)
            if it.flags() & Qt.ItemFlag.ItemIsSelectable and not it.isHidden():
                return it
        return None

    def keyPressEvent(self, ev):
        if menu_key(ev):
            self.menu_requested.emit(None)  # the menu of the row chosen, as the right button gives it
            ev.accept()
            return
        key, mods = ev.key(), ev.modifiers() & ~Qt.KeyboardModifier.KeypadModifier
        if key in (Qt.Key.Key_Home, Qt.Key.Key_End) and not mods:
            # the first or last row that can be chosen (Qt's own stop on the group titles)
            it = self._first_last(key == Qt.Key.Key_End)
            if it is not None:
                self.setCurrentItem(it)
                self.scrollToItem(it)
            ev.accept()
            return
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space) and not mods:
            it = self.currentItem()
            row = it.data(ROW_ROLE) if it is not None else None
            if row and row.get("kind") == "header" and row.get("more_text"):
                self.header_clicked.emit(row.get("group") or "")  # "and 12 more ›" by keyboard
                ev.accept()
                return
        super().keyPressEvent(ev)

    def contextMenuEvent(self, ev):
        """The right button on a row (menu_requested with where, in the viewport), or the menu key (None): the page
        chooses the row and opens the menu of its card (the review of 2.0, R-20)."""
        self.menu_requested.emit(ev.pos() if ev.reason() == QContextMenuEvent.Reason.Mouse else None)
        ev.accept()

    def mouseMoveEvent(self, ev):
        super().mouseMoveEvent(ev)
        it = self.itemAt(ev.position().toPoint())
        row = it.data(ROW_ROLE) if it is not None else None
        link = bool(row) and row.get("kind") == "header" and bool(row.get("more_text"))
        self.viewport().setCursor(Qt.CursorShape.PointingHandCursor if link else Qt.CursorShape.ArrowCursor)

    def current_row(self):
        it = self.currentItem()
        row = it.data(ROW_ROLE) if it is not None and it.isSelected() else None
        return row if row and row.get("kind") != "header" else None

    def _clicked(self, it):
        row = it.data(ROW_ROLE) or {}
        if row.get("kind") == "header" and row.get("more_text"):
            self.header_clicked.emit(row.get("group") or "")
