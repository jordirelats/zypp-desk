# SPDX-License-Identifier: GPL-3.0-or-later
"""“Keyboard shortcuts”: the keys of the window, in a small window of their own."""

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import QGridLayout, QLabel, QWidget

from ..i18n import _
from ..question import Question, label


def _key(text):
    """A key as the desktop writes it in the language of the window (“Ctrl+K”)."""
    return QKeySequence(text).toString(QKeySequence.SequenceFormat.NativeText)


def rows():
    """[(title, [(keys, what they do)])]"""
    from .frame import PLACES
    return [
        (_("Go to"), [(_key(f"Alt+{alt}"), name) for _k, name, _i, _p, alt in PLACES]
         + [(f'{_key("Alt+Left")}  {_key("Alt+Right")}', _("The page before, and after")), (_key("F1"), _("Help"))]),
        (_("Find and look"), [
            (_key("Ctrl+K"), _("Search what you want to do")),
            (_key("Ctrl+F"), _("Search a program")),
            (_key("F5"), _("Look for new updates"))]),
        (_("Move and tick"), [
            (_key("F6"), _("From one part of the window to the next")),
            (_key("Space"), _("Tick or untick the row, or press the button")),
            # Translators: {shift} is the key Shift
            (_("{shift}+click").format(shift=_key("Shift+A").rsplit("+", 1)[0]),
             _("On a box: tick every row from the last one you ticked")),
            (_key("Shift+F10"), _("The menu of the row")),
            (_key("Esc"), _("Close or go back"))]),
    ]


def shortcuts_window(parent):
    w = QWidget()
    g = QGridLayout(w)
    g.setContentsMargins(0, 0, 0, 0)
    g.setHorizontalSpacing(16)
    g.setVerticalSpacing(6)
    n = 0
    for title, keys in rows():
        if n:
            g.setRowMinimumHeight(n, 8)
            n += 1
        g.addWidget(label(title, bold=True), n, 0, 1, 2)
        n += 1
        for key, what in keys:
            k = QLabel(key)
            k.setTextFormat(Qt.TextFormat.PlainText)
            k.setStyleSheet("QLabel { background: palette(base); border: 1px solid rgba(127,140,141,0.55); "
                            "border-radius: 4px; padding: 2px 8px; font-weight: 600; }")
            g.addWidget(k, n, 0)
            g.addWidget(label(what), n, 1)
            n += 1
    g.setColumnStretch(1, 1)
    return Question(parent, _("Keyboard shortcuts"), icon_name="input-keyboard", extra=[w], password=False, width=520,
                    buttons=[("no", _("Close"), False, _("Closes this window."))])


def show_shortcuts(parent):
    dlg = shortcuts_window(parent)
    dlg.exec()
    dlg.deleteLater()
