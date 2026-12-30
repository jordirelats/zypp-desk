# SPDX-License-Identifier: GPL-3.0-or-later
"""The frame of the window (the redesign of 2.0): no sidebar. At the top one row with the name, back and forward,
the computer, the places ("What do you want to do?", Programs, Updates, Sources, Computer, History) and, at the
right, Settings and Help. Under it, how the computer is now, in short chips, and "Show the terminal". Each place
holds one page or more (its sections), chosen in a row of tabs at the top of the place.

In a narrow window the places show only their icons (their names in the tooltips), and then the name of the program
goes too: the row never makes the window wider."""

import shutil

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QFontMetrics, QIcon, QPainter, QPalette
from PySide6.QtWidgets import (QAbstractButton, QApplication, QFrame, QHBoxLayout, QLabel, QSizePolicy, QStyle,
                               QStyleOption, QToolButton, QWidget)

from .. import APP_ID, host
from ..i18n import _, ngettext
from ..question import enter_presses
from ..style import BLUE_FILL, GREEN, GREEN_FILL, ORANGE
from ..ui import discard, icon

# (key, name, icon, its sections: the pages it holds, in order; Alt+n). The first is the start, and the search.
PLACES = [
    ("home", _("What do you want to do?"), "edit-find", ["home"], "0"),
    ("programs", _("Programs"), "system-software-install", ["programs", "apps", "packages", "flatpak", "scripts"], "1"),
    ("updates", _("Updates"), "system-software-update", ["updates"], "2"),
    ("sources", _("Sources"), "repository", ["sources", "repos", "keys", "services", "websources"], "3"),
    ("computer", _("Computer"), "computer", ["computer", "maintenance", "drivers", "locks", "locales"], "4"),
    ("history", _("History"), "view-history", ["history"], "5"),
]
# at the right of the row, as icons
CORNER = [
    ("settings", _("Settings"), "configure", ["settings", "expert"], None),
    ("help", _("Help"), "help-contents", ["help", "about"], None),
]
PLACE_OF = {page: key for key, _n, _i, pages, _a in PLACES + CORNER for page in pages}
SECTIONS = {key: pages for key, _n, _i, pages, _a in PLACES + CORNER}
# A place that has its own page holding everything shows only that page as its section; the pages of before open
# from its links ("More in Drivers ›"), and the top row still marks the place, and ‹ comes back.
SECTIONS["programs"] = ["programs"]
SECTIONS["sources"] = ["sources"]
SECTIONS["computer"] = ["computer"]
SECTIONS["settings"] = ["settings"]
NAMES = {key: name for key, name, _i, _p, _a in PLACES + CORNER}
ICONS = {key: ic for key, _n, ic, _p, _a in PLACES + CORNER}

# The icons of the places are all of one kind, the same in the top row and on the cards of the start: the theme's line
# drawings ("-symbolic"), painted with the colour of the text. What a theme gives for the plain name is a line drawing for
# some places and sizes and a picture in colour for others.
# by the icon of the place (PLACES, CORNER): the names to try first, for the places whose own name has no such drawing
LINE = {"system-software-install": ("install-symbolic", "applications-all-symbolic", "package-symbolic")}


def place_pixmap(icon_name, size, fallback="folder"):
    """The picture of a place, `size` px wide: in the top row, on its card of the start, in the title of its pages."""
    names = [n for n in (*LINE.get(icon_name, ()), icon_name + "-symbolic") if QIcon.hasThemeIcon(n)]
    if not names:  # a theme without it gives the usual one, which may be in colour: that one is left as it is
        return icon(icon_name, fallback).pixmap(size, size)
    pm = QIcon.fromTheme(names[0]).pixmap(QSize(size, size), QApplication.instance().devicePixelRatio())
    p = QPainter(pm)
    p.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
    p.fillRect(pm.rect(), QApplication.palette().color(QPalette.ColorRole.WindowText))
    p.end()
    return pm


# the keyboard focus is the same strong ring everywhere (the places, the cards, the green button): 2 px of the
# highlight colour; where the border is 1 px, the padding gives 1 px back so that nothing moves
PLACE_STYLE = (
    "QAbstractButton#place { border: 1px solid rgba(127,140,141,0.40); border-radius: 15px; background: palette(base); }"
    "QAbstractButton#place:hover { background: rgba(39,174,96,0.10); }"
    "QAbstractButton#place:pressed { background: rgba(39,174,96,0.28); }"
    "QAbstractButton#place[current=\"true\"] { background: rgba(39,174,96,0.18); border: 1px solid rgba(39,174,96,0.80); }"
    "QAbstractButton#place[home=\"true\"] { border-color: rgba(29,153,243,0.55); }"
    "QAbstractButton#place[home=\"true\"][current=\"true\"] { background: rgba(29,153,243,0.14);"
    " border: 1px solid rgba(29,153,243,0.85); }"
    "QAbstractButton#place[home=\"true\"]:pressed { background: rgba(29,153,243,0.26); }"
    # after the rules above, so that the place you are in shows the focus too
    "QAbstractButton#place:focus { border: 2px solid palette(highlight); }"
    # (the rule of the start page when you are in it has more in its selector: it would win over the one above)
    "QAbstractButton#place[home=\"true\"][current=\"true\"]:focus { border: 2px solid palette(highlight); }")
BADGE_STYLE = f"background: {GREEN_FILL}; color: white; border-radius: 9px; padding: 0px 6px; font-weight: 600;"
NAV_STYLE = ("QToolButton { border: 1px solid rgba(127,140,141,0.35); border-radius: 6px; padding: 3px; }"
             "QToolButton:hover { background: rgba(39,174,96,0.10); }"
             "QToolButton:pressed { background: rgba(39,174,96,0.28); }"
             "QToolButton:disabled { border-color: rgba(127,140,141,0.18); }"
             "QToolButton:focus { border: 2px solid palette(highlight); padding: 2px; }")
CORNER_STYLE = ("QToolButton { border: 1px solid rgba(127,140,141,0.40); border-radius: 8px; padding: 4px; }"
                "QToolButton:hover { background: rgba(39,174,96,0.10); }"
                "QToolButton:pressed { background: rgba(39,174,96,0.28); }"
                "QToolButton[current=\"true\"] { background: rgba(39,174,96,0.18); border-color: rgba(39,174,96,0.80); }"
                "QToolButton:focus { border: 2px solid palette(highlight); padding: 3px; }")
CHIP_STYLE = ("QLabel { border: 1px solid rgba(127,140,141,0.30); border-radius: 11px; padding: 1px 9px;"
              " background: palette(base); }"
              # a chip that opens a place (the disk, restart, the repositories): it reacts like the pills
              "QLabel[link=\"true\"]:hover { background: rgba(39,174,96,0.10); border-color: rgba(39,174,96,0.60); }")
TERM_STYLE = ("QToolButton { color: palette(placeholder-text); border: 2px solid transparent; border-radius: 6px;"
              " padding: 0px 2px; }"
              "QToolButton:hover { color: palette(text); }"
              "QToolButton:pressed { color: palette(text); background: rgba(127,140,141,0.20); }"
              "QToolButton:focus { border-color: palette(highlight); }")
GAP = 6


def paint_styled(widget):
    """Draw a button of its own with the style sheet's background, border and states (a QAbstractButton draws
    nothing by itself): pressed while the mouse or Space holds it down."""
    opt = QStyleOption()
    opt.initFrom(widget)
    if getattr(widget, "isDown", None) and widget.isDown():
        opt.state |= QStyle.StateFlag.State_Sunken
    p = QPainter(widget)
    widget.style().drawPrimitive(QStyle.PrimitiveElement.PE_Widget, opt, p, widget)
    p.end()


class PlaceButton(QAbstractButton):
    """A place in the top row: its icon, its name and, for Updates, how many there are. A click (or Enter, Space)
    opens it. compact: only the icon, the name in the tooltip. A button, so that a screen reader says what it is and
    its name also when only the icon shows; a click counts only when the mouse is let go on it."""

    def __init__(self, key, name, icon_name, shortcut, parent=None):
        super().__init__(parent)
        self.key = key
        self.name = name
        self.shortcut = shortcut
        self.setObjectName("place")
        self.setProperty("home", key == "home")
        self.setStyleSheet(PLACE_STYLE)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(32)
        self.setAccessibleName(name)
        h = QHBoxLayout(self)
        h.setContentsMargins(9, 0, 9, 0)
        h.setSpacing(6)
        self.pic = QLabel(self)
        self.pic.setPixmap(place_pixmap(icon_name, 18))
        self.pic.setStyleSheet("border: none; background: transparent;")
        h.addWidget(self.pic)
        self.label = QLabel(name, self)
        self.label.setStyleSheet("border: none; background: transparent;")
        h.addWidget(self.label)
        self.badge = QLabel(self)
        self.badge.setStyleSheet(BADGE_STYLE)
        self.badge.setFixedHeight(18)
        self.badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.badge.hide()
        h.addWidget(self.badge)
        tip = name + (f" (Alt+{shortcut})" if shortcut else "")
        if key == "home":
            tip = _("{name}: the start, and the search of programs, packages and tasks (Ctrl+K)").format(name=name)
        self.setToolTip(tip)
        self.compact = False
        self.current = False
        self._describe()
        self._keep_width()

    def _describe(self):
        """What a screen reader says after the name: where you are, how many updates, the shortcut."""
        parts = []
        if self.current:
            parts.append(_("the place you are in"))
        n = self.badge.text() if self.badge.isVisibleTo(self) else ""
        if n:
            parts.append(ngettext("{n} to update", "{n} to update", int(n)).format(n=n) if n.isdigit() else n)
        if self.shortcut:
            parts.append(f"Alt+{self.shortcut}")
        elif self.key == "home":
            parts.append("Ctrl+K")
        self.setAccessibleDescription(" · ".join(parts))

    def set_current(self, on):
        if on == self.current:
            return
        self.current = on
        self.setProperty("current", on)
        f = self.label.font()
        f.setBold(on)
        self.label.setFont(f)
        self.style().unpolish(self)
        self.style().polish(self)
        self._describe()
        self._keep_width()

    def set_badge(self, text):
        self.badge.setText(str(text) if text else "")
        self.badge.setVisible(bool(text))
        if text:
            self.badge.setMinimumWidth(18)
        self._describe()
        self._keep_width()
        self.updateGeometry()

    def set_compact(self, on):
        self.compact = on
        self.label.setVisible(not on)
        self._keep_width()

    def _keep_width(self):
        """Never narrower than what it shows: with its name, the width of the name in bold (the place you are in),
        so that a bigger font does not cut the name ("Actualitzacion")."""
        self.setMinimumWidth(self.compact_width() if self.compact else self.full_width())

    def full_width(self):
        """The width it needs with its name (the label may be hidden now): the name in bold, the borders of the
        style sheet and the 2 px of the focus ring."""
        m = self.layout().contentsMargins()
        f = self.label.font()
        f.setBold(True)  # the widest it gets: its name in bold when it is the current place
        fm = QFontMetrics(f)
        text = max(fm.horizontalAdvance(self.name), fm.boundingRect(self.name).width())
        w = m.left() + m.right() + 18 + self.layout().spacing() + text + 2 + 4
        if self.badge.isVisibleTo(self):
            w += self.layout().spacing() + self.badge.sizeHint().width()
        return w

    def compact_width(self):
        m = self.layout().contentsMargins()
        w = m.left() + m.right() + 18 + 4
        if self.badge.isVisibleTo(self):
            w += self.layout().spacing() + self.badge.sizeHint().width()
        return w

    def paintEvent(self, ev):
        paint_styled(self)

    def keyPressEvent(self, ev):
        # Space presses it like any button (and shows it pressed); Enter too
        if ev.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not ev.isAutoRepeat():
            self.animateClick()
            return
        super().keyPressEvent(ev)


def _corner_button(name, icon_name, parent):
    """Settings or Help, at the right of the top row: an icon. Not a checkable button (a screen reader would call it
    a check box): the place you are in shows with the property "current"."""
    b = QToolButton(parent)
    b.setIcon(QIcon(place_pixmap(icon_name, 20, "configure")))
    b.setIconSize(QSize(20, 20))
    b.setAutoRaise(False)
    b.setStyleSheet(CORNER_STYLE)
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    b.setFixedSize(34, 32)
    b.setAccessibleName(name)
    enter_presses(b)  # it only goes to a place, as the places at its side do with Enter
    return b


def set_current_prop(widget, on):
    if bool(widget.property("current")) == bool(on):
        return
    widget.setProperty("current", bool(on))
    widget.style().unpolish(widget)
    widget.style().polish(widget)


class TopBar(QFrame):
    """The row at the top: the name, ‹ ›, the computer, the places, Settings and Help."""
    place_chosen = Signal(str)
    back = Signal()
    forward = Signal()

    def __init__(self, win, switcher, parent=None):
        super().__init__(parent)
        self.setObjectName("topbar")
        self.setStyleSheet("QFrame#topbar { background: palette(base); border-bottom: 1px solid "
                           "rgba(127,140,141,0.30); }")
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        h = QHBoxLayout(self)
        h.setContentsMargins(12, 8, 10, 8)
        h.setSpacing(GAP)
        self.logo = QLabel(self)
        self.logo.setPixmap(icon(APP_ID, "system-software-install").pixmap(24, 24))
        h.addWidget(self.logo)
        self.brand = QLabel("Zypp Desk", self)
        f = self.brand.font()
        f.setBold(True)
        f.setPointSizeF(f.pointSizeF() * 1.1)
        self.brand.setFont(f)
        h.addWidget(self.brand)
        h.addSpacing(4)
        self.b_back = QToolButton(self)
        self.b_back.setIcon(icon("go-previous"))
        self.b_back.setToolTip(_("Back (Alt+←)"))
        self.b_back.setAccessibleName(_("Back"))
        self.b_back.setAccessibleDescription(_("the page you opened before") + " · Alt+←")
        self.b_fwd = QToolButton(self)
        self.b_fwd.setIcon(icon("go-next"))
        self.b_fwd.setToolTip(_("Forward (Alt+→)"))
        self.b_fwd.setAccessibleName(_("Forward"))
        self.b_fwd.setAccessibleDescription(_("the page you came back from") + " · Alt+→")
        for b, sig in ((self.b_back, self.back), (self.b_fwd, self.forward)):
            enter_presses(b)
            b.setStyleSheet(NAV_STYLE)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setIconSize(QSize(16, 16))
            b.setFixedSize(28, 28)
            b.setEnabled(False)
            b.clicked.connect(sig.emit)
            h.addWidget(b)
        h.addSpacing(4)
        self.switcher = switcher
        h.addWidget(switcher)
        h.addSpacing(4)
        self.places = {}
        for key, name, ic, _pages, alt in PLACES:
            b = PlaceButton(key, name, ic, alt, self)
            b.clicked.connect(lambda _c=False, k=key: self.place_chosen.emit(k))
            h.addWidget(b)
            self.places[key] = b
        h.addStretch(1)
        self.corner = {}
        for key, name, ic, _pages, _alt in CORNER:
            b = _corner_button(name, ic, self)
            b.setToolTip(_("Help (F1)") if key == "help" else name)
            if key == "help":
                b.setAccessibleDescription("F1")
            b.clicked.connect(lambda _c=False, k=key: self.place_chosen.emit(k))
            h.addWidget(b)
            self.corner[key] = b
        self._compact = None

    def set_current(self, place):
        for k, b in self.places.items():
            b.set_current(k == place)
        for k, b in self.corner.items():
            set_current_prop(b, k == place)
            b.setAccessibleDescription(", ".join(x for x in (_("the place you are in") if k == place else "",
                                                               "F1" if k == "help" else "") if x))

    def set_history(self, can_back, can_fwd):
        self.b_back.setEnabled(can_back)
        self.b_fwd.setEnabled(can_fwd)

    def set_badge(self, place, text):
        b = self.places.get(place)
        if b is not None:
            b.set_badge(text)
            self._fit()

    # ------------------------------------------------ a narrow window: icons only
    def _need(self, compact, brand=True):
        lay = self.layout()
        m = lay.contentsMargins()
        fixed = (self.logo.sizeHint().width() + (self.brand.sizeHint().width() + GAP if brand else 0) + 4
                 + 2 * 28 + 4 + self.switcher.sizeHint().width() + 4
                 + sum(b.width() for b in self.corner.values()))
        places = sum(b.compact_width() if compact else b.full_width() for b in self.places.values())
        n = 2 + 2 + 1 + len(self.places) + len(self.corner)  # the widgets between which the layout puts a gap
        return m.left() + m.right() + fixed + places + GAP * n

    def _fit(self):
        room = self.width()
        if room <= 0:
            return
        compact = room < self._need(False)
        brand = room >= self._need(compact, brand=True) if compact else True
        key = (compact, brand)
        if key == self._compact:
            return
        self._compact = key
        for b in self.places.values():
            b.set_compact(compact and b.key != "home")
        if compact and room < self._need(True) + self.places["home"].full_width() - self.places["home"].compact_width():
            self.places["home"].set_compact(True)
        self.brand.setVisible(brand)

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        self._compact = None
        self._fit()

    def minimumSizeHint(self):
        return QSize(0, super().minimumSizeHint().height())


def dot(color, text):
    """A chip's text: a coloured dot, then the words (escaped)."""
    import html
    return f'<span style="color:{color}">●</span>&nbsp;{html.escape(text)}'


class TextLabel(QLabel):
    """A label whose text() is the plain words, also when it shows them as a chip with a dot (tests and the
    window's title read it). A screen reader hears the plain words, not the dot. set_target(): a click opens a
    place (the hand, and the hover of the pills)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._plain = ""
        self.quiet = False  # it only says that all is well (green): the status line leaves it out
        self._target = None
        self._target_tip = ""

    def text(self):  # noqa: D401
        return self._plain

    def set_target(self, slot, tip=""):
        """A click on the chip calls slot (None: it is only a label)."""
        self._target, self._target_tip = slot, tip
        self.setProperty("link", slot is not None)
        self.setCursor(Qt.CursorShape.PointingHandCursor if slot is not None else Qt.CursorShape.ArrowCursor)
        self.style().unpolish(self)
        self.style().polish(self)

    def set_plain(self, color, text, tip=""):
        self._plain = text
        self.quiet = color == GREEN
        if not text:
            self.hide()
            return
        super().setText(dot(color, text))
        tip = tip or text
        self.setToolTip(tip + ("\n" + self._target_tip if self._target is not None and self._target_tip else ""))
        self.setAccessibleName(text)
        self.setAccessibleDescription(self._target_tip if self._target is not None else "")
        self.setVisible(not self.quiet)

    def mouseReleaseEvent(self, ev):
        if (self._target is not None and ev.button() == Qt.MouseButton.LeftButton
                and self.rect().contains(ev.position().toPoint())):
            self._target()
            return
        super().mouseReleaseEvent(ev)

    def setText(self, text):  # (as a QLabel: the words, with the usual green dot)
        self.set_plain(GREEN, text)


def _chip(parent):
    lbl = TextLabel(parent)
    lbl.setStyleSheet(CHIP_STYLE)
    lbl.setTextFormat(Qt.TextFormat.RichText)
    lbl.hide()
    return lbl


class StatusLine(QFrame):
    """What there is to know about the computer now, in short chips (the package manager in use, a restart, a disk
    nearly full), and "Show the terminal" at the right. A chip that would only say that all is well does not show:
    Computer says it."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("statusline")
        self.setStyleSheet("QFrame#statusline { background: palette(window); border-bottom: 1px solid "
                           "rgba(127,140,141,0.25); }")
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        h = QHBoxLayout(self)
        h.setContentsMargins(12, 4, 10, 4)
        h.setSpacing(6)
        self.manager = _chip(self)  # the package manager free or in use; "Working · 2 min" while a run works
        self.restart = _chip(self)
        self.repos = _chip(self)
        self.disk = _chip(self)
        self.again = _chip(self)  # a newer Zypp Desk on disk: open the window again
        self.chips = [self.manager, self.restart, self.repos, self.disk, self.again]
        for c in self.chips:
            h.addWidget(c)
        h.addStretch(1)
        self.term = QToolButton(self)
        self.term.setCheckable(True)
        self.term.setAutoRaise(True)
        self.term.setCursor(Qt.CursorShape.PointingHandCursor)
        self.term.setStyleSheet(TERM_STYLE)
        self.term.toggled.connect(self._term_text)
        enter_presses(self.term)  # (it only shows or hides)
        self._term_text(False)
        h.addWidget(self.term)

    def _term_text(self, on):
        """The words say what a click does: they follow whether the terminal shows (MainWindow keeps the button
        checked exactly while it shows)."""
        self.term.setText(_("Hide the terminal ▾") if on else _("Show the terminal ▴"))
        self.term.setAccessibleName(_("Hide the terminal") if on else _("Show the terminal"))
        self.term.setToolTip(_("zypper's own output, under the page: what it says, line by line."))

    def set_targets(self, open_place):
        """A click on a chip opens the place where it is looked after: the restart and the disk in Computer, the
        repositories in Sources (the package manager and "open the window again" are only words)."""
        for chip, place in ((self.restart, "computer"), (self.disk, "computer"), (self.repos, "sources")):
            chip.set_target(lambda p=place: open_place(p), _("Click: opens {place}.").format(place=NAMES[place]))

    def set_chip(self, chip, color, text, tip=""):
        chip.set_plain(color, text, tip)
        self._fit()

    def show_disk(self):
        """The fuller of / and /home, in short (this computer only: another one's disk is not read from here)."""
        if host.is_remote():
            self.disk.hide()
            return
        worst = None
        for path in ("/", "/home"):
            try:
                u = shutil.disk_usage(path)
            except OSError:
                continue
            pc = round(100 * u.used / u.total) if u.total else 0
            if worst is None or pc > worst[1]:
                worst = (path, pc, u.free)
        if worst is None:
            self.disk.hide()
            return
        path, pc, free = worst
        gib = free / 1024 ** 3
        text = _("{path} {pct}% full · {free} GiB free").format(path=path, pct=pc, free=f"{gib:.0f}")
        self.set_chip(self.disk, ORANGE if pc >= 85 else GREEN, text)
        self._fit()

    def _fit(self):
        """The chips that fit, in order; the others hide (the window is never made wider by them)."""
        lay = self.layout()
        m = lay.contentsMargins()
        room = self.width() - m.left() - m.right() - self.term.sizeHint().width() - lay.spacing()
        used = 0
        for c in self.chips:
            if not c.text() or c.quiet:
                c.hide()
                continue
            w = c.sizeHint().width() + lay.spacing()
            if used + w <= room:
                used += w
                c.show()
            else:
                c.hide()

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        self._fit()


SECTION_STYLE = ("QToolButton { border: 1px solid rgba(127,140,141,0.45); border-radius: 14px; padding: 3px 12px;"
                 " background: palette(base); }"
                 "QToolButton:hover { background: rgba(29,153,243,0.10); }"
                 "QToolButton:pressed { background: rgba(29,153,243,0.26); }"
                 f"QToolButton:checked {{ background: {BLUE_FILL}; color: white; border-color: {BLUE_FILL}; }}"
                 "QToolButton:disabled { color: palette(placeholder-text); }"
                 "QToolButton:focus { border: 2px solid palette(highlight); padding: 2px 11px; }"
                 "QToolButton:checked:focus { border-color: palette(text); }")


class Sections(QWidget):
    """The sections of a place, as pills in one line that wraps: the current one blue. chosen(key)."""
    chosen = Signal(str)

    def __init__(self, win, parent=None):
        super().__init__(parent)
        self.win = win
        from ..ui import FlowLayout
        self.flow = FlowLayout(self, spacing=6)
        self.buttons = {}
        self.badges = {}
        self.place = None

    def set_place(self, place, current):
        if place != self.place:
            self.place = place
            while self.flow.count():
                w = self.flow.takeAt(0).widget()
                if w:
                    discard(w)
            self.buttons = {}
            for key in SECTIONS.get(place, ()):
                page = self.win.pages[key]
                b = QToolButton(self)
                b.setCheckable(True)
                b.setAutoExclusive(False)
                b.setStyleSheet(SECTION_STYLE)
                b.setCursor(Qt.CursorShape.PointingHandCursor)
                b.setIcon(icon(page.icon_name, "folder"))
                b.setIconSize(QSize(16, 16))
                b.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
                b.clicked.connect(lambda _c=False, k=key: self.chosen.emit(k))
                enter_presses(b)  # (it only shows another section)
                if key in getattr(self.win, "unavailable", ()):
                    b.setEnabled(False)
                    b.setToolTip(_("Not from afar yet: open the window of {computer} instead (the first way of "
                                   "“Another computer…”).").format(computer=self.win.computer))
                self.flow.addWidget(b)
                self.buttons[key] = b
                self._label(key)
            self.flow.invalidate()
        for k, b in self.buttons.items():
            b.setChecked(k == current)

    def _label(self, key):
        b = self.buttons.get(key)
        if b is None:
            return
        title = self.win.pages[key].title
        n = self.badges.get(key)
        b.setText(f"{title} ({n})" if n else title)
        if b.isEnabled():
            b.setToolTip(title)

    def set_badge(self, key, text):
        self.badges[key] = text
        self._label(key)

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, w):
        return self.flow.heightForWidth(w)

    def sizeHint(self):
        return self.flow.sizeHint()

    def minimumSizeHint(self):
        return self.flow.minimumSize()
