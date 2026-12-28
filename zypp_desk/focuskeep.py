# SPDX-License-Identifier: GPL-3.0-or-later
"""The keyboard when the control that has it greys, hides or is made anew.

Qt then gives the focus to whatever comes next ("Back", the ✕ of the change just prepared, a box to tick), and Space
pressed twice on a button did something else the second time. After keep(page) the page itself takes the focus, where a
key pressed twice does nothing, and gives it back to the control as soon as it can be used again.

    from ..focuskeep import keep
    keep(self)                               # a page, a card or a window: all the controls inside it, also later ones
    keep(self, self.b_again)                 # … and its buttons in the header of the main window
    keep(self, then=lambda: self.list)       # … and where to go when the control is gone and nothing took its place

Nothing else is needed around setEnabled(), hide() or a card drawn again. A control that is made anew says who it is, so
that the new one gets the focus of the old one: b.setProperty("keep_as", "autorefresh"). Only when it does the same
thing: a button that now undoes what the old one did must have another name. Tab goes on from where the control was."""

import shiboken6
from PySide6.QtCore import QEvent, QObject, Qt, QTimer
from PySide6.QtWidgets import QApplication, QWidget

from .ui import focus_chain

NAME = "keep_as"


def _usable(w):
    return w.isVisible() and w.isEnabled()


def _keep_of(w):
    """The nearest one that looks after this control, in its own window."""
    while w is not None:
        k = getattr(w, "_zd_keep", None)
        if k is not None:
            return k
        w = None if w.isWindow() else w.parentWidget()
    return None


class _Keep(QObject):
    def __init__(self, page, then=None):
        super().__init__(page)
        self.page, self.then = page, then
        self.was = None  # the control of the page that has the focus, or had it when it greyed or went
        self.name = None
        self.framed = False  # it had its frame: the keyboard took the focus there, not the mouse
        self.parked = False  # the page has it, for a control that cannot
        QApplication.instance().focusChanged.connect(self._changed)

    def _watch(self, w):
        if self.was is not None and shiboken6.isValid(self.was):
            self.was.removeEventFilter(self)
        self._unpark()
        # (a widget Qt made itself, as the bar of a QTabWidget, has no Python side to hold on to)
        self.was = w if w is not None and shiboken6.createdByPython(w) else None
        self.name = self.was.property(NAME) if self.was is not None else None
        if self.was is not None:
            self.framed = self.was.window().testAttribute(Qt.WidgetAttribute.WA_KeyboardFocusChange)
            self.was.installEventFilter(self)

    def _changed(self, old, new):
        if new is None or not shiboken6.isValid(self.page) or new is self.page:
            return  # (None: another window is in front, a question over this one; the control is still the same)
        if old is not None and old is self.was and not _usable(old) and _usable(self.page):
            self._park()  # Qt has just moved on, from a control that greys
        elif _keep_of(new) is self:
            self._watch(new)
        elif new.window() is self.page.window():
            self._watch(None)

    def eventFilter(self, obj, ev):
        t = ev.type()
        if obj is self.was:
            if t == QEvent.Type.EnabledChange:  # (greyed with a question in front, Qt says nothing in focusChanged)
                self._back() if obj.isEnabled() else self._park()
            elif t == QEvent.Type.Hide and not ev.spontaneous():  # before Qt moves on; (spontaneous: minimized)
                if self.page.window().focusWidget() is obj:
                    self._park()
            elif t == QEvent.Type.Show:
                self._back()
        elif t == QEvent.Type.KeyPress and self.page.hasFocus():
            if ev.key() in (Qt.Key.Key_Tab, Qt.Key.Key_Backtab):
                return self._tab(ev.key() == Qt.Key.Key_Tab)
            # pressed twice: nothing (in a window, Enter would press its default button)
            return ev.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space)
        return False

    def _park(self):
        if self.parked or not _usable(self.page):  # (the whole page goes: another one is shown)
            return
        self.parked = True
        self.page.installEventFilter(self)
        self.page.setFocus(Qt.FocusReason.OtherFocusReason)
        # twice: what a layout gets is shown a moment later (a queued call), and this must come after that
        QTimer.singleShot(0, self, lambda: QTimer.singleShot(0, self, self._back))

    def _unpark(self):
        if self.parked:
            self.parked = False
            self.page.removeEventFilter(self)

    def _back(self):
        if not self.parked:
            return
        if self.page.window().focusWidget() is not self.page:  # it has gone somewhere else meanwhile
            self._unpark()
            return
        was = self.was if self.was is not None and shiboken6.isValid(self.was) else None
        if was is not None and was.isVisible():
            to = was if was.isEnabled() else None  # grey: it gets it when it can be used again
        else:
            same = [w for w in self.page.findChildren(QWidget) if w.property(NAME) == self.name and _usable(w)] \
                if self.name else []
            to = same[0] if len(same) == 1 else self.then() if self.then is not None else None
        if to is not None and _usable(to):
            # (Qt takes the frame away with OtherFocusReason)
            to.setFocus(Qt.FocusReason.ShortcutFocusReason if self.framed else Qt.FocusReason.OtherFocusReason)

    def _tab(self, forward):
        """Tab with the focus on the page: on from where the control was, not from the top. The focus goes to the stop at
        its other side, and the window takes the step from there, as it always does (False: the key goes on)."""
        was = self.was
        if was is None or not shiboken6.isValid(was) or not self.page.isAncestorOf(was):
            return False
        chain = focus_chain(self.page.window())
        if was not in chain:
            return False
        i, tab = chain.index(was), Qt.FocusPolicy.TabFocus.value
        before, after = ([w for w in part if _usable(w) and w.focusPolicy().value & tab and self.page.isAncestorOf(w)]
                         for part in (chain[:i], chain[i + 1:]))
        if forward and before:
            before[-1].setFocus(Qt.FocusReason.OtherFocusReason)
        elif not forward and after:
            after[0].setFocus(Qt.FocusReason.OtherFocusReason)
        elif not forward and before:
            before[-1].setFocus(Qt.FocusReason.BacktabFocusReason)
            return True
        return False


def keep(page, *outside, then=None):
    """Look after the focus of the controls of this page, card or window (see above). outside: its controls that are
    somewhere else in the same window; then: a function that gives the control to go to when the one that had it is
    gone. A card inside a page can have its own: the nearest one counts."""
    k = _Keep(page, then)
    for w in (page, *outside):
        w._zd_keep = k
