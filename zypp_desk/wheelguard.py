# SPDX-License-Identifier: GPL-3.0-or-later
"""The mouse wheel over a list of choices (a QComboBox) inside a page or a window that scrolls.

Qt gives the wheel to a combo box as soon as the pointer is over it, also when the pointer only passes by while the
page scrolls: a step of the routine or an option changed and the page did not move. After guard(), the wheel changes
a combo box only once it has the keyboard focus (it was clicked or reached with Tab); otherwise the wheel goes on to
what is under it, which scrolls.

    from ..wheelguard import guard
    guard(combo)
"""

from PySide6.QtCore import QEvent, QObject, Qt


class _WheelGuard(QObject):
    def eventFilter(self, obj, ev):
        if ev.type() == QEvent.Type.Wheel and not obj.hasFocus():
            # not taken: QApplication gives an ignored wheel event to the parent (the scroll area scrolls), and
            # the combo box itself never sees it
            ev.ignore()
            return True
        return False


_guard = None


def guard(*widgets):
    """The wheel changes these widgets only when they have the focus. Returns the first one."""
    global _guard
    if _guard is None:
        _guard = _WheelGuard()
    for w in widgets:
        w.setFocusPolicy(Qt.FocusPolicy.StrongFocus)  # the wheel no longer gives them the focus (WheelFocus)
        w.installEventFilter(_guard)
    return widgets[0] if widgets else None
