# SPDX-License-Identifier: GPL-3.0-or-later
"""Small shared widgets and helpers."""

import html

from PySide6.QtCore import QEvent, QObject, QPoint, QRect, QRectF, QSize, Qt
from PySide6.QtGui import QFontDatabase, QIcon, QPainter, QPalette, QPen
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QFrame, QHBoxLayout, QLabel, QLayout, QListView,
                               QMessageBox, QPushButton, QSizePolicy, QSplitter, QToolButton, QVBoxLayout, QWidget)


def icon(*names):
    for n in names:
        ic = QIcon.fromTheme(n)
        if not ic.isNull():
            return ic
    return QIcon()


def rich_tip(title, summary="", description="", notes=()):
    """A tooltip for a program or package: its name in bold and what it is, its description, then notes in
    italics. Text from outside is escaped; rich text, so that Qt wraps it at a width that reads well."""
    parts = ["<b>" + html.escape(title) + "</b>" + (" — " + html.escape(summary) if summary else "")]
    if description:
        parts.append(html.escape(description).replace("\n", "<br>"))
    parts += ["<i>" + html.escape(n) + "</i>" for n in notes if n]
    return "<qt>" + "<br><br>".join(parts) + "</qt>"


def mono():
    return QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)


def heading(text, scale=1.15, parent=None):
    lbl = QLabel(text, parent)
    f = lbl.font()
    f.setBold(True)
    f.setPointSizeF(f.pointSizeF() * scale)
    lbl.setFont(f)
    return lbl


def muted(text, parent=None, wrap=True):
    lbl = QLabel(text, parent)
    lbl.setWordWrap(wrap)
    lbl.setForegroundRole(lbl.foregroundRole())
    lbl.setStyleSheet("color: palette(placeholder-text);")
    return lbl


def button(text, icon_name=None, slot=None, primary=False, parent=None):
    b = QPushButton(text, parent)
    if icon_name:
        b.setIcon(icon(icon_name))
    if slot:
        b.clicked.connect(slot)
    if primary:
        b.setProperty("primary", True)
    return b


def tool(text, icon_name=None, slot=None, parent=None):
    b = QToolButton(parent)
    b.setText(text)
    if icon_name:
        b.setIcon(icon(icon_name))
        b.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
    b.setAutoRaise(True)
    if slot:
        b.clicked.connect(slot)
    return b


class ElidedLabel(QLabel):
    """One line that gives way with "…" when there is no room, instead of making the window wider: a command of an
    update in parts, with hundreds of package names, made the window as wide as two screens. The whole text is in
    its tooltip (and set_full_text() keeps it)."""

    def __init__(self, text="", parent=None, mode=Qt.TextElideMode.ElideRight):
        super().__init__(parent)
        self._full = ""
        self._mode = mode
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setMinimumWidth(40)
        self.set_full_text(text)

    def set_full_text(self, text):
        self._full = text or ""
        self.setToolTip(self._full if len(self._full) > 60 else "")
        self._elide()

    def full_text(self):
        return self._full

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        self._elide()

    def _elide(self):
        self.setText(self.fontMetrics().elidedText(self._full, self._mode, max(20, self.width())))


class Chip(QToolButton):
    """A small checkable rounded button, used for search options."""

    def __init__(self, text, checked=False, parent=None):
        super().__init__(parent)
        self.setText(text)
        self.setCheckable(True)
        self.setChecked(checked)
        self.setProperty("chip", True)  # the look is in style.py (QToolButton[chip="true"])
        self.setCursor(Qt.CursorShape.PointingHandCursor)


class FlowLayout(QLayout):
    """Widgets in a row that wraps onto the next line when there is no room (chips, the buttons of a card):
    the window can be narrow, and German and French words are long. Hidden widgets take no room. right: each line
    keeps to the right (a row of buttons whose last one is the green one); center: each line in the middle."""

    def __init__(self, parent=None, spacing=6, right=False, center=False):
        super().__init__(parent)
        self._items = []
        self._spacing = spacing
        self._right = right
        self._center = center
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item):
        self._items.append(item)

    def count(self):
        return len(self._items)

    def itemAt(self, i):
        return self._items[i] if 0 <= i < len(self._items) else None

    def takeAt(self, i):
        return self._items.pop(i) if 0 <= i < len(self._items) else None

    def expandingDirections(self):
        return Qt.Orientation(0)

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        return self._arrange(QRect(0, 0, width, 0), apply=False)

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._arrange(rect, apply=True)

    def sizeHint(self):
        if self._right or self._center:  # a row of buttons: one line when there is room for it, wrapped only when there is not
            shown = [it for it in self._items if not it.isEmpty()]
            if shown:
                return QSize(sum(it.sizeHint().width() for it in shown) + self._spacing * (len(shown) - 1),
                             max(it.sizeHint().height() for it in shown))
        return self.minimumSize()

    def minimumSize(self):
        # the widest widget: narrower than that, it would be cut
        size = QSize()
        for it in self._items:
            if not it.isEmpty():
                size = size.expandedTo(it.sizeHint())
        return size

    def _arrange(self, rect, apply):
        # the lines first (which widgets go on each), then where each widget goes
        lines, cur, width = [], [], 0
        for it in self._items:
            if it.isEmpty():
                continue
            w = it.sizeHint().width()
            if cur and width + self._spacing + w > rect.width():
                lines.append((cur, width))
                cur, width = [], 0
            width += (self._spacing if cur else 0) + w
            cur.append(it)
        if cur:
            lines.append((cur, width))
        y = rect.y()
        for n, (items, width) in enumerate(lines):
            room = max(0, rect.width() - width)
            x = rect.x() + (room if self._right else room // 2 if self._center else 0)
            line = max(it.sizeHint().height() for it in items)
            for it in items:
                hint = it.sizeHint()
                if apply:
                    it.setGeometry(QRect(QPoint(x, y + (line - hint.height()) // 2), hint))
                x += hint.width() + self._spacing
            y += line + (self._spacing if n < len(lines) - 1 else 0)
        return y - rect.y()


class RoomSplitter(QSplitter):
    """A list | card split that takes the height that is left. A page sits in a scroll area that asks it how
    tall it would like to be: if the splitter said "as tall as the whole list", the page would scroll and the
    buttons under the list would go below the window (a 1100×700 window with the terminal open). The list
    scrolls by itself instead."""

    def sizeHint(self):
        s = super().sizeHint()
        return QSize(s.width(), self.minimumSizeHint().height())


def hline():
    f = QFrame()
    f.setFrameShape(QFrame.Shape.HLine)
    f.setFrameShadow(QFrame.Shadow.Sunken)
    return f


def plain(box):
    """Show every text of a message box as plain text. Qt guesses "rich text" when a text looks like HTML,
    so a key name or a package name from the network could otherwise draw anything (a fake fingerprint)."""
    for lbl in box.findChildren(QLabel):
        lbl.setTextFormat(Qt.TextFormat.PlainText)
    return box


def error_box(parent, title, text):
    box = QMessageBox(QMessageBox.Icon.Warning, title, text, QMessageBox.StandardButton.Ok, parent)
    plain(box).exec()
    box.deleteLater()


def info_box(parent, title, text):
    box = QMessageBox(QMessageBox.Icon.Information, title, text, QMessageBox.StandardButton.Ok, parent)
    plain(box).exec()
    box.deleteLater()


def ask(parent, title, text, default_no=False):
    """A yes/no question. default_no=True for every question that starts a real change as root (or throws
    something away): then Enter answers No, and only a click (or Alt+Y) on Yes goes on."""
    box = QMessageBox(QMessageBox.Icon.Question, title, text,
                      QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, parent)
    if default_no:
        box.setDefaultButton(QMessageBox.StandardButton.No)
    box.setEscapeButton(QMessageBox.StandardButton.No)
    try:
        return plain(box).exec() == QMessageBox.StandardButton.Yes
    finally:
        box.deleteLater()


class Page(QWidget):
    """A section of the sidebar. 'ctx' is the main window (settings, queue, run…)."""

    key = ""
    title = ""
    icon_name = ""

    def __init__(self, ctx, parent=None):
        super().__init__(parent)
        self.ctx = ctx
        self.loaded = False

    def header_actions(self):
        return []

    def header_filters(self):
        """Widgets for the left of the header, in place of the page's title (filters of the page's own list, as
        pills). The same widgets every time: they are taken out and put back when the page is shown again."""
        return []

    def activated(self):
        if not self.loaded:
            self.loaded = True
            self.reload()

    def reload(self):
        pass


class Card(QFrame):
    def __init__(self, title=None, parent=None):
        super().__init__(parent)
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.setObjectName("card")
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(16, 12, 16, 14)
        if title:
            self.lay.addWidget(heading(title, 1.0))


def row(*widgets, stretch_at=None):
    w = QWidget()
    h = QHBoxLayout(w)
    h.setContentsMargins(0, 0, 0, 0)
    for i, x in enumerate(widgets):
        if x is None:
            h.addStretch(1)
        else:
            h.addWidget(x, 1 if i == stretch_at else 0)
    return w


# ------------------------------------------------------------------ the keyboard focus in lists
class _RowRing(QWidget):
    """Over a list's viewport: a frame of 2 px of the highlight colour around the current row, while the list has
    the keyboard focus (the rows are drawn by delegates of their own, which do not show the focus). It lets the
    mouse through, and it hides when the list is clicked."""

    def __init__(self, view):
        super().__init__(view)
        self.view = view
        self._last = None
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.hide()
        view.installEventFilter(self)
        view.viewport().installEventFilter(self)

    def ring_rect(self):
        view = self.view
        idx = view.currentIndex()
        if not idx.isValid():
            return None
        r = view.visualRect(idx)
        if r.isEmpty():
            return None
        if not isinstance(view, QListView) or view.viewMode() == QListView.ViewMode.ListMode:
            r = QRect(0, r.y(), view.viewport().width(), r.height())  # the whole row
        return r if r.intersects(view.viewport().rect()) else None

    def follow(self):
        self.setGeometry(self.view.viewport().geometry())
        self.raise_()
        self._last = self.ring_rect()
        self.update()

    def appear(self):
        self.follow()
        self.show()

    def eventFilter(self, obj, ev):
        t = ev.type()
        if obj is self.view:
            if t == QEvent.Type.KeyPress and self.view.hasFocus():
                if not self.isVisible():
                    self.appear()
            elif t == QEvent.Type.FocusOut:
                self.hide()
            elif t in (QEvent.Type.Resize, QEvent.Type.Show) and self.isVisible():
                self.follow()
        else:  # the viewport
            if t == QEvent.Type.MouseButtonPress:
                self.hide()
            elif t == QEvent.Type.Paint and self.isVisible():
                # the rows moved (scroll, another current row, a new model): draw the frame again, only when it
                # moves (this frame is not opaque: drawing it paints the viewport under it again)
                if self.ring_rect() != self._last:
                    self._last = self.ring_rect()
                    self.update()
            elif t == QEvent.Type.Resize and self.isVisible():
                self.follow()
        return False

    def paintEvent(self, ev):
        r = self.ring_rect()
        self._last = r
        if r is None:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(self.palette().color(QPalette.ColorRole.Highlight), 2))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(QRectF(r).adjusted(1.5, 1.5, -1.5, -1.5), 4, 4)
        p.end()


class _FocusRings(QObject):
    """Shows _RowRing on a list that gets the focus from the keyboard (Tab, a shortcut), not from a click."""

    def __init__(self, app):
        super().__init__(app)
        app.focusChanged.connect(self._changed)

    def _changed(self, old, new):
        if not isinstance(new, QAbstractItemView):
            return
        if new.window().windowType() == Qt.WindowType.Popup:  # the list of a combo box or a completer
            return
        ring = new.findChild(_RowRing, options=Qt.FindChildOption.FindDirectChildrenOnly)
        if ring is None:
            ring = _RowRing(new)
        if QApplication.mouseButtons() == Qt.MouseButton.NoButton:
            ring.appear()


def install_focus_rings():
    """Once for the application: lists show where the keyboard is."""
    app = QApplication.instance()
    if app is not None and getattr(app, "_zd_focus_rings", None) is None:
        app._zd_focus_rings = _FocusRings(app)
