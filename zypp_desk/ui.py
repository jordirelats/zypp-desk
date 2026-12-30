# SPDX-License-Identifier: GPL-3.0-or-later
"""Small shared widgets and helpers."""

import html

import shiboken6
from PySide6 import QtGui
from PySide6.QtCore import (QCoreApplication, QElapsedTimer, QEvent, QObject, QPoint, QPointF, QRect, QRectF, QSize, Qt,
                            QUrl)
from PySide6.QtGui import QColor, QDesktopServices, QFontDatabase, QIcon, QPainter, QPalette, QPen
from PySide6.QtWidgets import (QAbstractButton, QAbstractItemView, QApplication, QComboBox, QFrame, QHBoxLayout, QHeaderView,
                               QLabel, QLayout, QListView, QMessageBox, QPushButton, QSizePolicy, QSplitter,
                               QSplitterHandle, QStyle, QStyleOptionComboBox, QStylePainter, QTabWidget, QTextBrowser,
                               QToolButton, QVBoxLayout, QWidget)

from .i18n import _
from .style import ICON_GREEN

# The room between a page and the edges of the window (left, top, right, bottom): the same on every page, so that
# the cards do not move from one page to the next. (The start page, "What do you want to do?", has its own wider
# room around its big search.)
PAGE_MARGINS = (12, 10, 12, 8)

# A link that takes you to another place of the app, or opens one of its windows: the theme's link colour (readable
# in the dark theme too), without the underline. Addresses of the web keep theirs. APP_LINK goes in the <a> of a
# rich text label (app_link() writes the whole <a>); APP_LINK_COLOR is the colour of a flat button that works as
# such a link.
APP_LINK = 'style="text-decoration: none;"'
APP_LINK_COLOR = "palette(link)"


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


def tip_text(text):
    """Text that may come from outside (a package, a web site, another computer), for a tooltip or a message box: Qt
    reads as HTML what looks like HTML, with its pictures and line breaks. This is shown as it is written."""
    text = text or ""
    if not QtGui.Qt.mightBeRichText(text):  # (QtCore's Qt does not have it)
        return text
    return "<qt>" + html.escape(text).replace("\n", "<br>") + "</qt>"


def is_web(url):
    """An http or https address with a host: what the web browser may be asked to open."""
    u = url if isinstance(url, QUrl) else QUrl(str(url or "").strip())
    return u.isValid() and u.scheme().lower() in ("http", "https") and bool(u.host())


def open_web(url):
    """Opens a web address in the browser, and only that: an address that comes from outside (a page, a package, a file
    of another computer) never opens a file, a folder of the network or a program's own scheme. False when not opened."""
    if not is_web(url):
        return False
    return QDesktopServices.openUrl(url if isinstance(url, QUrl) else QUrl(str(url).strip()))


def web_link(url, text=None):
    """<a href> for rich text, only for an http or https address; any other is written as plain words."""
    shown = html.escape(text or url or "")
    return f"<a href='{html.escape(url, quote=True)}'>{shown}</a>" if is_web(url) else shown


def mono():
    return QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)


def app_link(href, text):
    """The <a> of a link to another place of the app, for a rich text label (APP_LINK). text is escaped."""
    return f'<a href="{html.escape(href, quote=True)}" {APP_LINK}>{html.escape(text)}</a>'


class LinkButton(QToolButton):
    """A link of its own (it opens a page or a window), as a button for the mouse, the keyboard and a screen reader.
    It draws only its words, from its very left: under or over other text of a card, both start at the same place
    (the style's buttons keep some room at each side, a different one in each style)."""

    def __init__(self, text="", slot=None, tip="", parent=None):
        super().__init__(parent)
        self.setText(text)
        self.setAutoRaise(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        if tip:
            self.setToolTip(tip)
        if slot is not None:
            self.clicked.connect(lambda _c=False: slot())

    def _words(self):
        return self.text().replace("&&", "&")

    def sizeHint(self):
        fm = self.fontMetrics()
        return QSize(fm.horizontalAdvance(self._words()) + 2, fm.height() + 6)

    def minimumSizeHint(self):
        return self.sizeHint()

    def keyPressEvent(self, ev):
        if ev.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):  # as a link in a text does (Qt's buttons: only Space)
            ev.accept()
            if not ev.isAutoRepeat():
                self.click()
            return
        super().keyPressEvent(ev)

    def paintEvent(self, _ev):
        p = QPainter(self)
        pal = self.palette()
        # where the keyboard is (not after a click, nor when a page opens by itself: as the style's buttons)
        if self.hasFocus() and self.window().testAttribute(Qt.WidgetAttribute.WA_KeyboardFocusChange):
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            c = QColor(pal.color(QPalette.ColorRole.Highlight))
            c.setAlphaF(0.22)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(c)
            p.drawRoundedRect(self.rect(), 4, 4)
        f = self.font()
        f.setUnderline(self.isEnabled() and (self.underMouse() or self.isDown()))
        p.setFont(f)
        p.setPen(pal.color(QPalette.ColorRole.Link) if self.isEnabled() else
                 pal.color(QPalette.ColorRole.PlaceholderText))
        fm = self.fontMetrics()
        words = fm.elidedText(self._words(), Qt.TextElideMode.ElideRight, self.width())
        p.drawText(self.rect(), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, words)


class NoSecondClick(QObject):
    """For buttons whose place is taken by another one as soon as they are clicked (the ✕ of the prepared changes): the
    second click of a double click would press that one. After a click on a button it watches, the mouse presses none of
    them until the time of a double click is over. The keyboard is free: its focus shows where it is."""

    def __init__(self, parent):
        super().__init__(parent)
        self._last = QElapsedTimer()
        self._drop = False

    def watch(self, button):
        button.installEventFilter(self)

    def eventFilter(self, obj, ev):
        if ev.type() in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonDblClick):
            drop = self._drop = self._last.isValid() and self._last.elapsed() < QApplication.doubleClickInterval()
        elif ev.type() == QEvent.Type.MouseButtonRelease:  # (dropped too: the button's parent would take it as a click)
            drop, self._drop = self._drop, False
            if not drop and obj.isDown():
                self._last.start()
        else:
            return False
        if drop:
            ev.accept()
        return drop


class FitCombo(QComboBox):
    """A list to choose from in a row that can be narrow: it asks for the room of what is chosen (at most `most`
    letters), and with less than that its text ends in "…" instead of being cut."""

    def __init__(self, parent=None, least=5, most=28):
        super().__init__(parent)
        self._least, self._most = least, most
        self.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.setMinimumContentsLength(least)
        self.currentTextChanged.connect(self._changed)

    def _changed(self, text):
        self.setToolTip(text)
        self.updateGeometry()

    def _frame(self):
        """What the style adds at the sides of the text."""
        return super().minimumSizeHint().width() - self.fontMetrics().horizontalAdvance("X") * self._least

    def sizeHint(self):
        fm = self.fontMetrics()
        want = min(fm.horizontalAdvance(self.currentText()), fm.averageCharWidth() * self._most)
        least = super().minimumSizeHint()
        return QSize(max(least.width(), want + self._frame() + 4), least.height())

    def paintEvent(self, _ev):
        p = QStylePainter(self)
        opt = QStyleOptionComboBox()
        self.initStyleOption(opt)
        p.drawComplexControl(QStyle.ComplexControl.CC_ComboBox, opt)
        room = self.style().subControlRect(QStyle.ComplexControl.CC_ComboBox, opt,
                                           QStyle.SubControl.SC_ComboBoxEditField, self).width()
        opt.currentText = self.fontMetrics().elidedText(opt.currentText, Qt.TextElideMode.ElideRight, room - 2)
        p.drawControl(QStyle.ControlElement.CE_ComboBoxLabel, opt)


def heading(text, scale=1.15, parent=None):
    lbl = QLabel(text, parent)
    lbl.setTextFormat(Qt.TextFormat.PlainText)  # often the name of a program, a repository or a key: never read as HTML
    f = lbl.font()
    f.setBold(True)
    f.setPointSizeF(f.pointSizeF() * scale)
    lbl.setFont(f)
    return lbl


class CappedLabel(QLabel):
    """A label that a layout measures at the width it will really have. Qt's layouts ask a label how tall it is at
    the whole width of the page, even when it has a maximum width (the intros: 800 px, short lines): at 800 px the
    text takes more lines than they counted, and the room missing was taken from what came below it (the cards of
    "Own installers" got 18 px less than they need, and their rows overlapped)."""

    def heightForWidth(self, w):
        return super().heightForWidth(min(w, self.maximumWidth()))


def muted(text, parent=None, wrap=True):
    lbl = CappedLabel(text, parent)
    lbl.setTextFormat(Qt.TextFormat.PlainText)  # often names and errors from outside: never read as HTML
    lbl.setWordWrap(wrap)
    lbl.setForegroundRole(lbl.foregroundRole())
    lbl.setStyleSheet("color: palette(placeholder-text);")
    return lbl


def middle_hint(text, parent=None):
    """The grey line of a card with nothing chosen yet ("Choose … on the left"), in its middle as on the card of a
    package: short lines (room at each side), a third of the way down. Returns (box, label): show or hide the box
    (give it the room of the card: a stretch factor in its layout); the label takes the text."""
    box = QWidget(parent)
    lay = QVBoxLayout(box)
    lay.setContentsMargins(40, 0, 40, 0)
    lbl = muted(text, box)
    lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
    lay.addStretch(1)
    lay.addWidget(lbl)
    lay.addStretch(2)
    return box, lbl


def _one_colour(ic):
    """Whether an icon is a drawing in one colour (Breeze's small ones), that can be painted in another."""
    im = ic.pixmap(16, 16).toImage()
    seen = [c for c in (im.pixelColor(x, y) for x in range(im.width()) for y in range(im.height())) if c.alpha() > 200]
    return bool(seen) and all(max(f(c) for c in seen) - min(f(c) for c in seen) < 24
                              for f in (QColor.red, QColor.green, QColor.blue))


class _Button(QPushButton):
    """The button of button(). While it is green ("primary"), an icon in one colour is white, as its words are."""

    _given = None

    def setIcon(self, ic):
        self._given = ic
        if self.property("primary") and not ic.isNull() and _one_colour(ic):
            white = QIcon()
            for px in (16, 22, 32):
                white.addPixmap(white_pixmap(ic, px))
                white.addPixmap(ic.pixmap(px, px, QIcon.Mode.Disabled), QIcon.Mode.Disabled)
            ic = white
        super().setIcon(ic)

    def setProperty(self, name, value):
        done = super().setProperty(name, value)
        if name == "primary" and self._given is not None:
            self.setIcon(self._given)
        return done


def button(text, icon_name=None, slot=None, primary=False, parent=None):
    b = _Button(text, parent)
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


def white_pixmap(ic, px, color="white"):
    """An icon painted white (or of another colour), for a background that is not the theme's."""
    pm = ic.pixmap(px, px)
    p = QPainter(pm)
    p.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
    p.fillRect(pm.rect(), QColor(color))
    p.end()
    return pm


class ElidedLabel(QLabel):
    """One line that gives way with "…" when there is no room, instead of making the window wider: a command of an
    update in parts, with hundreds of package names, made the window as wide as two screens. The whole text is in
    its tooltip when it is cut or long (and set_full_text() keeps it); a tooltip of its own (setToolTip) stays."""

    def __init__(self, text="", parent=None, mode=Qt.TextElideMode.ElideRight):
        super().__init__(parent)
        self._full = ""
        self._auto_tip = True
        self._mode = mode
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setMinimumWidth(40)
        self.set_full_text(text)

    def set_full_text(self, text):
        self._full = text or ""
        self._auto_tip = True
        self._elide()

    def full_text(self):
        return self._full

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        self._elide()

    def setToolTip(self, text):
        self._auto_tip = False
        super().setToolTip(text)

    def _elide(self):
        shown = self.fontMetrics().elidedText(self._full, self._mode, max(20, self.width()))
        self.setText(shown)
        if self._auto_tip:
            super().setToolTip(tip_text(self._full) if shown != self._full or len(self._full) > 60 else "")


def focus_chain(window):
    """Every widget of a window, in the order of Tab (Qt's focus chain), the window itself left out.

    The only place that asks Qt for the next widget: PySide6 takes the widget that nextInFocusChain(), focusProxy() and
    the like return for a child of the one they were asked of. When that one is deleted (a row drawn again), Python loses
    what the other one has inside: "Internal C++ object already deleted", for buttons and menus that are still there.
    findChildren() puts that right: it makes the window the parent of all of them (for Python: nothing for Qt), and the
    window is there until the end. (Giving each one its parentWidget() is not enough: the inside of a scroll area is an
    object Python forgets at once, and what was under it is lost.)"""
    last = window.previousInFocusChain()
    out = []
    w = window.nextInFocusChain() if last is not None and last is not window else None
    while w is not None and w is not window and len(out) < 100000:
        out.append(w)
        if w is last:  # (the window has no parent to give back: the walk never asks for the one after the last)
            break
        w = w.nextInFocusChain()
    window.findChildren(QWidget)
    return out


def discard(w):
    """Take a widget away for good. Hidden first: a layout shows what was just put in it with a queued call, and by then
    a widget without a parent would open as a window of its own, for an instant, and take the keyboard."""
    w.hide()
    w.setParent(None)
    w.deleteLater()


def announce(widget, text):
    """A screen reader says it, wherever the keyboard is (nothing before Qt 6.8)."""
    try:
        from PySide6.QtGui import QAccessible, QAccessibleAnnouncementEvent
    except ImportError:
        return
    said = QAccessibleAnnouncementEvent(widget, text)
    said.setPoliteness(QAccessible.AnnouncementPoliteness.Assertive)
    QAccessible.updateAccessibility(said)


def name_views(page, title):
    """What a screen reader calls the lists, the tables and the texts of a page that say no name of their own: the tab they
    are in, or the page."""
    for v in page.findChildren(QAbstractItemView) + page.findChildren(QTextBrowser):
        p = v.parentWidget()
        if v.accessibleName() or isinstance(v, QHeaderView) or p is not None and p.inherits("QComboBoxPrivateContainer"):
            continue
        name = title
        inner = v
        while p is not None and p is not page:
            if isinstance(p, QTabWidget):
                name = next((p.tabText(i) for i in range(p.count()) if p.widget(i) is inner or p.widget(i).isAncestorOf(inner)),
                            title)
                break
            p = p.parentWidget()
        v.setAccessibleName(name.replace("&", ""))


def take_out(w):
    """Take a widget that is used again out of where it is (what the layout still had to show is shown first: see
    discard())."""
    QCoreApplication.sendPostedEvents(w, QEvent.Type.MetaCall.value)
    w.setParent(None)


class _BodyKeys(QObject):
    """Home and End on the body of a window (QScrollArea itself only knows the arrows and the pages)."""

    def eventFilter(self, obj, ev):
        if ev.type() == QEvent.Type.KeyPress and ev.key() in (Qt.Key.Key_Home, Qt.Key.Key_End):
            bar = obj.verticalScrollBar()
            bar.setValue(bar.minimum() if ev.key() == Qt.Key.Key_Home else bar.maximum())
            return True
        return False


_body_keys = None


def see_through(scroll):
    """The body of a scroll area on what is under it (a card): without this, its own grey shows, also behind the scroll
    bar (Breeze gives it the colour of the viewport). After setWidget(), which turns the grey on."""
    scroll.viewport().setAutoFillBackground(False)
    scroll.viewport().setBackgroundRole(QPalette.ColorRole.Base)
    scroll.widget().setAutoFillBackground(False)


def stop_only_if_it_scrolls(scroll):
    """The body of a window is a stop of Tab only when it does not fit, so that the arrows, Home and End can move it:
    otherwise the keyboard would be on something that shows nothing and does nothing."""
    global _body_keys
    if _body_keys is None:
        _body_keys = _BodyKeys()
    scroll.installEventFilter(_body_keys)
    if not scroll.accessibleName():
        scroll.setAccessibleName(_("What this window says"))
    def look(low, high, s=scroll):
        s.setFocusPolicy(Qt.FocusPolicy.StrongFocus if high > low else Qt.FocusPolicy.NoFocus)
    bar = scroll.verticalScrollBar()
    look(bar.minimum(), bar.maximum())
    bar.rangeChanged.connect(look)


class Chip(QToolButton):
    """A small checkable rounded button, used for search options."""

    def __init__(self, text, checked=False, parent=None):
        super().__init__(parent)
        self.setText(text)
        self.setCheckable(True)
        self.setChecked(checked)
        self.setProperty("chip", True)  # the look is in style.py (QToolButton[chip="true"])
        self.setCursor(Qt.CursorShape.PointingHandCursor)


# ------------------------------------------------------------------ the on/off switch
SWITCH_TRACK = QSize(36, 20)  # Plasma's size; the widget is 2 px larger on each side, for the light around it


def paint_switch(p, rect, on, pal, enabled=True, hover=False, down=False, focus=False):
    """An on/off switch like Plasma's, in the middle of rect: a pill, green when on, with a white knob. Under the
    mouse the knob gets a ring of the highlight colour and the pill a soft one around it; while pressed the knob
    grows a little; with the keyboard focus, a ring of the highlight colour. The window's switches (Switch) and
    the ones a list draws in its rows use this, so that they all look the same."""
    w, h = SWITCH_TRACK.width(), SWITCH_TRACK.height()
    c = QRectF(rect).center()
    r = QRectF(c.x() - w / 2, c.y() - h / 2, w, h)
    radius = h / 2
    hi = pal.color(QPalette.ColorRole.Highlight)
    lit = enabled and (hover or down)
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    if on:
        track = QColor(ICON_GREEN).darker(112) if (down and enabled) else QColor(ICON_GREEN)
    else:
        track = pal.color(QPalette.ColorRole.PlaceholderText)
        track.setAlpha(150 if lit else 110)
    if not enabled:
        track.setAlpha(60)
    if lit and not focus:  # the soft ring around the pill (the focus ring takes its place)
        ring = QColor(hi)
        ring.setAlpha(110 if down else 80)
        p.setPen(QPen(ring, 2))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(r.adjusted(-1, -1, 1, 1), radius + 1, radius + 1)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(track)
    p.drawRoundedRect(r, radius, radius)
    if focus:
        p.setPen(QPen(hi, 1.5))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(r.adjusted(-1, -1, 1, 1), radius + 1, radius + 1)
    d = h - 2 if (down and enabled) else h - 4  # the knob: 16 px, 18 while pressed
    cx = r.right() - h / 2 if on else r.left() + h / 2
    knob = QRectF(cx - d / 2, c.y() - d / 2, d, d)
    p.setPen(QPen(hi, 1.5) if lit else QPen(QColor(0, 0, 0, 40), 1))
    p.setBrush(QColor(255, 255, 255, 255 if enabled else 170))
    p.drawEllipse(knob)
    p.restore()


class Switch(QAbstractButton):
    """An on/off switch, the only one of the window (Settings, History, the search, the test of the servers): a
    checkable button drawn as Plasma's switch (paint_switch). One size everywhere, and it lights up under the mouse
    and while pressed. The whole widget is the button; Space turns it on and off, and a screen reader hears a
    check box (Qt says so of every checkable button). The focus ring only shows when moving with the keyboard
    (Tab). Not a QCheckBox, as it was in zyppconf.py: Plasma's style puts its own focus circle where a check box has
    its box, and it showed half inside the pill."""

    W, H = SWITCH_TRACK.width() + 4, SWITCH_TRACK.height() + 4

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setFixedSize(self.W, self.H)

    def sizeHint(self):
        return QSize(self.W, self.H)

    def minimumSizeHint(self):
        return QSize(self.W, self.H)

    def enterEvent(self, ev):
        super().enterEvent(ev)
        self.update()

    def leaveEvent(self, ev):
        super().leaveEvent(ev)
        self.update()

    def paintEvent(self, _event):
        p = QPainter(self)
        paint_switch(p, self.rect(), self.isChecked(), self.palette(), enabled=self.isEnabled(),
                     hover=self.underMouse(), down=self.isDown(), focus=self.hasFocus())
        p.end()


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


class RoomHandle(QSplitterHandle):
    """The handle of a RoomSplitter: the room between the list and the card, with three dots in its middle, which
    take the highlight colour (and the room a soft tint of it) while the mouse is over it or drags it. Qt gives it
    the resizing cursor. Before, it was 1 px of Plasma's style with nothing drawn: nobody knew it was there."""

    def __init__(self, orientation, parent):
        super().__init__(orientation, parent)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setToolTip(_("Drag to give the list or the card more room."))
        self._dragging = False

    def enterEvent(self, ev):
        super().enterEvent(ev)
        self.update()

    def leaveEvent(self, ev):
        super().leaveEvent(ev)
        self.update()

    def mousePressEvent(self, ev):
        if ev.button() == Qt.MouseButton.LeftButton:
            self._dragging = True
            self.update()
        super().mousePressEvent(ev)

    def mouseReleaseEvent(self, ev):
        if ev.button() == Qt.MouseButton.LeftButton:
            self._dragging = False
            self.update()
        super().mouseReleaseEvent(ev)

    def lit(self):
        """The mouse is over it, or drags it."""
        return self._dragging or self.underMouse()

    def paintEvent(self, _ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.contentsRect())
        hi = self.palette().color(QPalette.ColorRole.Highlight)
        if self.lit():
            band = QColor(hi)
            band.setAlpha(110 if self._dragging else 70)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(band)
            p.drawRoundedRect(r, 4, 4)
            color = QColor(hi)
        else:
            color = self.palette().color(QPalette.ColorRole.PlaceholderText)
            color.setAlpha(190)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(color)
        c = r.center()
        for k in (-6, 0, 6):  # the three dots, across the length of the room
            at = QPointF(c.x(), c.y() + k) if self.orientation() == Qt.Orientation.Horizontal else \
                QPointF(c.x() + k, c.y())
            p.drawEllipse(at, 1.5, 1.5)
        p.end()


class RoomSplitter(QSplitter):
    """A list | card split that takes the height that is left. A page sits in a scroll area that asks it how
    tall it would like to be: if the splitter said "as tall as the whole list", the page would scroll and the
    buttons under the list would go below the window (a 1100×700 window with the terminal open). The list
    scrolls by itself instead.

    Between the two, HANDLE px of room with a handle that shows (RoomHandle): the room is where the mouse takes it
    (Plasma's style gives 1 px, and Qt 5 px to take it)."""

    HANDLE = 9

    def __init__(self, *args):
        super().__init__(*args)
        self.setHandleWidth(self.HANDLE)

    def createHandle(self):
        return RoomHandle(self.orientation(), self)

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
    """Shows _RowRing on a list that gets the focus from the keyboard (Tab, a shortcut), not from a click.

    Only on the lists of Zypp Desk. The window to choose a file belongs to Qt or to the desktop, and so do its lists:
    PySide lets go of their Python side while they are still on screen, and the frame's goes with it (its attributes
    are gone, but Qt still asks it to draw). Every drawing then failed, and the error came out where the file window had
    been opened from: the file was chosen, and nothing happened."""

    def __init__(self, app):
        super().__init__(app)
        app.focusChanged.connect(self._changed)

    def _changed(self, old, new):
        if not isinstance(new, QAbstractItemView):
            return
        if not shiboken6.createdByPython(new):
            return
        if new.window().windowType() == Qt.WindowType.Popup:  # the list of a combo box or a completer
            return
        ring = getattr(new, "_zd_ring", None)  # kept by the list itself, not only as its child
        if ring is None or not shiboken6.isValid(ring):
            ring = new._zd_ring = _RowRing(new)
        if QApplication.mouseButtons() == Qt.MouseButton.NoButton:
            ring.appear()


def install_focus_rings():
    """Once for the application: lists show where the keyboard is."""
    app = QApplication.instance()
    if app is not None and getattr(app, "_zd_focus_rings", None) is None:
        app._zd_focus_rings = _FocusRings(app)
