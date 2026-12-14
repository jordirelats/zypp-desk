"""The menu of the right mouse button: the buttons a card already has, never anything else.

A right click on a row (a program, an update, a repository) or on a chip of the bottom bar shows the same buttons the
card of that row shows, with the same words, icons and tooltips, and choosing one presses that button. So the menu
can never do something the card does not, and a change is still only prepared: the green buttons (they change the
computer now) are left out, as the review of 2.0 asked."""
from PySide6.QtCore import QPoint
from PySide6.QtWidgets import QAbstractButton, QMenu, QWidget


def is_green(b):
    return bool(b.property("primary"))


def from_buttons(parent, buttons, *, keep_green=False):
    """A menu with the visible, enabled buttons of `buttons` (None: a separator). A button with a menu of its own
    ("Download it ▾") becomes a submenu with the same entries. Green buttons are left out unless keep_green.
    Returns None when nothing is left."""
    menu = QMenu(parent)
    menu.setToolTipsVisible(True)
    sep = False
    for b in buttons:
        if b is None:
            sep = bool(menu.actions())
            continue
        if not isinstance(b, QAbstractButton) or not (b.isVisibleTo(b.window()) and b.isEnabled()):
            continue
        if is_green(b) and not keep_green:
            continue
        if sep:
            menu.addSeparator()
            sep = False
        text = b.text() or b.toolTip().split("\n")[0]
        own = getattr(b, "menu", None) and b.menu()
        if own is not None:
            sub = menu.addMenu(b.icon(), text)
            sub.setToolTipsVisible(True)
            for a in own.actions():
                if a.isSeparator():
                    sub.addSeparator()
                elif a.isVisible():
                    sub.addAction(a)
            continue
        a = menu.addAction(b.icon(), text)
        a.setToolTip(b.toolTip())
        a.setEnabled(b.isEnabled())
        a.triggered.connect(b.click)
    if not menu.actions():
        menu.deleteLater()
        return None
    return menu


def show(menu, widget: QWidget, pos: QPoint):
    """Opens the menu at pos (in widget's coordinates) and lets Qt delete it when it closes."""
    if menu is None:
        return None
    menu.aboutToHide.connect(menu.deleteLater)
    menu.popup(widget.mapToGlobal(pos))
    return menu
