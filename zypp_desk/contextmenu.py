"""The menu of the right mouse button: the buttons a card already has, never anything else.

A right click on a row (a program, an update, a repository) or on a chip of the bottom bar shows the same buttons the
card of that row shows, with the same words, icons and tooltips, and choosing one presses that button. So the menu
can never do something the card does not. A green button (it changes the computer) is left out, as the review of 2.0
asked, unless it only opens the window that says what will happen and asks."""
from PySide6.QtCore import QPoint
from PySide6.QtWidgets import QAbstractButton, QMenu, QWidget


def is_green(b):
    return bool(b.property("primary"))


def fill(menu, buttons, *, keep_green=False, hidden=False):
    """Put the enabled buttons of `buttons` in the menu (None: a separator). A button with a menu of its own
    ("Download it ▾") becomes a submenu with the same entries. Green buttons are left out unless keep_green, or when
    they only open the window that asks (the property "asks"). hidden: the buttons may be hidden, because the card
    keeps them in its "More ▾"."""
    sep = False
    for b in buttons:
        if b is None:
            sep = bool(menu.actions())
            continue
        if not isinstance(b, QAbstractButton) or not b.isEnabled() or not (hidden or b.isVisibleTo(b.window())):
            continue
        if is_green(b) and not (keep_green or b.property("asks")):
            continue
        if sep:
            menu.addSeparator()
            sep = False
        text = b.text() or b.toolTip().split("\n")[0]
        own = getattr(b, "menu", None) and b.menu()
        # (a green button paints its icon white: in the menu, the icon it was given)
        ic = getattr(b, "_given", None) or b.icon()
        if own is not None:
            sub = menu.addMenu(ic, text)
            sub.setToolTipsVisible(True)
            for a in own.actions():
                if a.isSeparator():
                    sub.addSeparator()
                elif a.isVisible():
                    sub.addAction(a)
            continue
        a = menu.addAction(ic, text)
        a.setToolTip(b.toolTip())
        a.setEnabled(b.isEnabled())
        a.triggered.connect(b.click)


def from_buttons(parent, buttons, *, keep_green=False, hidden=False):
    """A menu with these buttons (fill). Returns None when nothing is left."""
    menu = QMenu(parent)
    menu.setToolTipsVisible(True)
    fill(menu, buttons, keep_green=keep_green, hidden=hidden)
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
