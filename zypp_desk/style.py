# SPDX-License-Identifier: GPL-3.0-or-later
"""The look of Zypp Desk: the Plasma theme, plus the green of the icon and softer, rounder shapes.

Colours that come from the palette (palette(...)) follow the light or dark theme; only the brand
green and the status colours are fixed.
"""

from functools import lru_cache

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPalette, QPixmap

GREEN = "#27ae60"
GREEN_DARK = "#1c9450"
BLUE = "#1d99f3"
BLUE_DARK = "#0a5c99"
ORANGE = "#f67400"
RED = "#da4453"
ROOT_RED = "#c0392b"  # the administrator is open (white on it: 5.4 to 1)
PURPLE = "#9b59b6"

# The selected row of every list and table, and the row under the mouse: the soft green of the icon, the same in
# every list (the lists that paint their own rows use row_selected() and row_hover(); the style sheet, the same
# alpha)
ROW_SELECTED_ALPHA = 60
ROW_HOVER_ALPHA = 22
ROW_SELECTED_CSS = f"rgba(39, 174, 96, {ROW_SELECTED_ALPHA / 255:.3f})"
ROW_HOVER_CSS = f"rgba(39, 174, 96, {ROW_HOVER_ALPHA / 255:.3f})"


def title_grey(palette):
    """The grey of the title of a group in a list. The row of a title cannot be chosen, so Qt paints it with the
    colours of what is disabled, too pale to read: these are the ones of the rest of the window."""
    return palette.color(QPalette.ColorGroup.Active, QPalette.ColorRole.PlaceholderText)


def row_selected():
    """The background of the selected row of a list (a new QColor: the caller may change it)."""
    return QColor(39, 174, 96, ROW_SELECTED_ALPHA)


def row_hover():
    """The background of the row under the mouse."""
    return QColor(39, 174, 96, ROW_HOVER_ALPHA)


STYLESHEET = f"""
/* sidebar */
QListWidget#sidebar {{ background: transparent; border: none; outline: 0; }}
QListWidget#sidebar::item {{ padding: 0px 8px; margin: 1px 2px; border-radius: 8px; }}
QListWidget#sidebar::item:hover {{ background: {ROW_HOVER_CSS}; }}
QListWidget#sidebar::item:selected {{ background: {ROW_SELECTED_CSS}; color: palette(text); }}
QListWidget#sidebar::item:disabled {{ color: palette(placeholder-text); padding-top: 10px; }}

/* the main action of each place */
QPushButton[primary="true"] {{ background: {GREEN}; color: white; border: 1px solid {GREEN_DARK};
  border-radius: 7px; padding: 6px 16px; font-weight: 600; }}
QPushButton[primary="true"]:hover {{ background: #2ec36c; }}
QPushButton[primary="true"]:pressed {{ background: {GREEN_DARK}; }}
/* disabled: as pale as the other buttons that cannot be pressed, and not in bold, so that it never looks as if it could
   (light and dark). On white and in bold it was pressed, and nothing happened */
QPushButton[primary="true"]:disabled {{ background: rgba(127, 140, 141, 0.10); color: rgba(127, 140, 141, 0.80);
  border: 1px solid rgba(127, 140, 141, 0.25); font-weight: 400; }}

/* the keyboard focus on the green button must show (visual review 0.5, #14) */
QPushButton[primary="true"]:focus {{ border: 2px solid {BLUE}; }}

/* the sidebar scrolls when the window is low: a thin bar, not the thick black one (visual review 0.5, #1) */
QListWidget#sidebar QScrollBar:vertical {{ width: 8px; background: transparent; margin: 0; }}
QListWidget#sidebar QScrollBar::handle:vertical {{ background: rgba(127, 140, 141, 0.45); border-radius: 4px;
  min-height: 30px; }}
QListWidget#sidebar QScrollBar::add-line:vertical, QListWidget#sidebar QScrollBar::sub-line:vertical {{ height: 0; }}
QListWidget#sidebar QScrollBar::add-page:vertical, QListWidget#sidebar QScrollBar::sub-page:vertical {{
  background: transparent; }}

/* small rounded toggle buttons (search options, filters): a border that shows in light and dark */
QToolButton[chip="true"] {{ border: 1px solid rgba(127, 140, 141, 0.45); border-radius: 10px; padding: 2px 9px; }}
/* they react to the mouse like the pills of the places' sections: a tint on hover, darker while pressed */
QToolButton[chip="true"]:hover {{ background: rgba(29, 153, 243, 0.10); }}
QToolButton[chip="true"]:pressed {{ background: rgba(29, 153, 243, 0.26); }}
QToolButton[chip="true"]:checked {{ background: palette(highlight); color: palette(highlighted-text);
  border-color: palette(highlight); }}
/* the keyboard focus: 2 px of the highlight colour, the padding gives 1 px back so that nothing moves */
QToolButton[chip="true"]:focus {{ border: 2px solid palette(highlight); padding: 1px 8px; }}
QToolButton[chip="true"]:checked:focus {{ border-color: {BLUE_DARK}; }}

/* cards */
QFrame#card {{ border: 1px solid rgba(127, 140, 141, 0.35); border-radius: 12px; background: palette(base); }}
QFrame#tile {{ border: 1px solid rgba(127, 140, 141, 0.30); border-radius: 14px; background: palette(base); }}
QFrame#tile:hover {{ border-color: {GREEN}; }}
QFrame#tile:focus {{ border: 2px solid {GREEN}; }}

/* the queue bar */
QFrame#queuebar {{ border: none; border-top: 1px solid rgba(127, 140, 141, 0.35); background: palette(window); }}

/* page header */
QWidget#pageheader {{ border-bottom: 1px solid rgba(127, 140, 141, 0.25); }}

/* big search field on the home page */
QLineEdit#bigsearch {{ border: 2px solid rgba(39, 174, 96, 0.55); border-radius: 22px; padding: 9px 18px;
  font-size: 15px; background: palette(base); }}
QLineEdit#bigsearch:focus {{ border-color: {GREEN}; }}

/* tables: a little more air */
QTreeView::item {{ padding: 3px 2px; }}

/* the selected row of every list and table: the soft green of the sidebar (B2), not the theme's blue */
QTreeView::item:selected, QListView::item:selected, QTableView::item:selected {{
  background: {ROW_SELECTED_CSS}; color: palette(text); }}
QTreeView::branch:selected {{ background: {ROW_SELECTED_CSS}; }}
"""


@lru_cache(maxsize=64)
def dot(color, canvas=22, diameter=10):
    """A coloured dot in the middle of an icon-sized square, used as the status icon in lists."""
    pm = QPixmap(canvas * 2, canvas * 2)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(color))
    off = canvas - diameter
    p.drawEllipse(off, off, diameter * 2, diameter * 2)
    p.end()
    pm.setDevicePixelRatio(2)
    return QIcon(pm)


def apply(app):
    app.setStyleSheet(STYLESHEET)
