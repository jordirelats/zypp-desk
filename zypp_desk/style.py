# SPDX-License-Identifier: GPL-3.0-or-later
"""The look of Zypp Desk: the Plasma theme, plus the green of the icon and softer, rounder shapes.

Colours that come from the palette (palette(...)) follow the light or dark theme; only the brand
green and the status colours are fixed.

Words must be readable: 4.5 to 1 with what is behind them (WCAG, level AA), also on the selected row of a list. The
colours of the icon and of the states are too light for that on a white card, and some too dark on a black one. So each
comes in two:
 - ICON_…: as it is, for what is not words (a dot, a line, the tint behind a note);
 - GREEN, BLUE, ORANGE, RED, PURPLE, GREY: the same colour for words, only as much darker or lighter as the theme needs
   (ink(): any other colour).
White words go on GREEN_FILL, BLUE_FILL and RED_FILL. The grey and the links of the theme get the same treatment
(readable_palette): a theme whose colours can already be read, as one of high contrast, stays as it is.
"""

from colorsys import hls_to_rgb, rgb_to_hls
from functools import lru_cache

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QGuiApplication, QIcon, QPainter, QPalette, QPixmap

READABLE = 4.5
ICON_GREEN = "#27ae60"
ICON_GREEN_DARK = "#1c9450"
ICON_BLUE = "#1d99f3"
ICON_ORANGE = "#f67400"
ICON_RED = "#da4453"
ICON_PURPLE = "#9b59b6"
ICON_GREY = "#7f8c8d"
# white on them: 4.5 to 1
GREEN_FILL = "#1e864a"
BLUE_FILL = "#0b7aca"
RED_FILL = "#d63243"
GREY_FILL = "#6d797a"
ROOT_RED = "#c0392b"  # the administrator is open (white on it: 5.4 to 1)

# The selected row of every list and table, and the row under the mouse: the soft green of the icon, the same in
# every list (the lists that paint their own rows use row_selected() and row_hover(); the style sheet, the same
# alpha)
ROW_SELECTED_ALPHA = 60
ROW_HOVER_ALPHA = 22
ROW_SELECTED_CSS = f"rgba(39, 174, 96, {ROW_SELECTED_ALPHA / 255:.3f})"
ROW_HOVER_CSS = f"rgba(39, 174, 96, {ROW_HOVER_ALPHA / 255:.3f})"


# ------------------------------------------------------------------ colours that can be read
def _light(rgb):
    """How light a colour is for the eye, from 0 to 1 (WCAG's relative luminance)."""
    r, g, b = (v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in rgb)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _over(top, alpha, under):
    """The colour that is seen: top, as opaque as alpha, over under."""
    return tuple(t * alpha + u * (1 - alpha) for t, u in zip(top, under))


def _rgb(color):
    return QColor(color).getRgbF()[:3]


def contrast(a, b):
    """The contrast between two colours, from 1 (the same) to 21 (black and white)."""
    a, b = (x if isinstance(x, tuple) else _rgb(x) for x in (a, b))
    hi, lo = sorted((_light(a), _light(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def readable(color, grounds, least=READABLE, tint=0.0):
    """color as it is, when words in it can be read on all the grounds; else the same hue, as little darker (or lighter,
    on a dark ground) as it takes. tint: also on a pill tinted with the colour itself, that opaque."""
    grounds = [g if isinstance(g, tuple) else _rgb(g) for g in grounds]
    c = QColor(color)
    rgb = _over(c.getRgbF()[:3], c.alphaF(), grounds[0])  # (some themes make their grey with a half transparent black)
    behind = grounds + ([_over(rgb, tint, grounds[0])] if tint else [])
    if all(contrast(rgb, g) >= least for g in behind):
        return c.name() if c.alpha() == 255 else QColor.fromRgbF(*rgb).name()
    step = -0.004 if _light(grounds[0]) > 0.18 else 0.004
    h, li, sat = rgb_to_hls(*rgb)
    while 0 < li + step < 1:
        li += step
        name = QColor.fromRgbF(*hls_to_rgb(h, li, sat)).name()  # (as it is drawn: in 256 steps)
        if all(contrast(name, g) >= least for g in behind):
            return name
    return "#000000" if step < 0 else "#ffffff"


def _grounds(palette):
    """What is behind the words: a card, the window, and the selected row of a list."""
    base = _rgb(palette.color(QPalette.ColorRole.Base))
    return [base, _rgb(palette.color(QPalette.ColorRole.Window)), _over(_rgb(ICON_GREEN), ROW_SELECTED_ALPHA / 255, base)]


def _palette():
    if isinstance(QGuiApplication.instance(), QGuiApplication):  # (with only a QCoreApplication, palette() crashes)
        return QGuiApplication.palette()
    p = QPalette()  # without an application (a module imported to look at it): a light theme
    p.setColor(QPalette.ColorRole.Base, QColor("#ffffff"))
    p.setColor(QPalette.ColorRole.Window, QColor("#eff0f1"))
    return p


@lru_cache(maxsize=256)
def _ink(color, base, window):
    p = QPalette()
    p.setColor(QPalette.ColorRole.Base, QColor(base))
    p.setColor(QPalette.ColorRole.Window, QColor(window))
    return readable(color, _grounds(p), tint=0.16)


def ink(color):
    """A colour for words, in the theme of now (a list that paints its rows asks each time)."""
    p = _palette()
    return _ink(QColor(color).name(), p.color(QPalette.ColorRole.Base).name(), p.color(QPalette.ColorRole.Window).name())


def pill_fill(color):
    """The fill of a pill with words of this colour: its tint on the colour of a card. Opaque: on the green of the
    selected row its words are read as well as on the others."""
    return QColor.fromRgbF(*_over(_rgb(as_icon(color)), 0.14, _rgb(_palette().color(QPalette.ColorRole.Base))))


GREEN = ink(ICON_GREEN)
GREEN_DARK = ink(ICON_GREEN_DARK)
BLUE = ink(ICON_BLUE)
ORANGE = ink(ICON_ORANGE)
RED = ink(ICON_RED)
PURPLE = ink(ICON_PURPLE)
GREY = ink(ICON_GREY)
_AS_ICON = {GREY: ICON_GREY, PURPLE: ICON_PURPLE, RED: ICON_RED, ORANGE: ICON_ORANGE, BLUE: ICON_BLUE,
            GREEN_DARK: ICON_GREEN_DARK, GREEN: ICON_GREEN}


def as_icon(color):
    """The other way round, for what is not words: the colour of the icon that this colour for words comes from."""
    return _AS_ICON.get(QColor(color).name(), color)


def _chosen():
    """What is chosen among several (a pill, a segment): the theme's highlight, dark (or light) enough for the theme's
    words on it."""
    p = _palette()
    words, fill = (_rgb(p.color(r)) for r in (QPalette.ColorRole.HighlightedText, QPalette.ColorRole.Highlight))
    # the words stay: it is the fill that gives way, away from them
    step = -0.004 if _light(words) > _light(fill) else 0.004
    h, li, sat = rgb_to_hls(*fill)
    while contrast(QColor.fromRgbF(*fill).name(), words) < READABLE and 0 < li + step < 1:
        li += step
        fill = hls_to_rgb(h, li, sat)
    return QColor.fromRgbF(*fill).name()


CHOSEN = _chosen()


def readable_palette(app):
    """The theme's grey (the explanations of every page) and its links, for words that can be read: only in this
    program, and only as much as they lack."""
    app._zd_greying = True  # (putting them on is a change of palette too)
    try:
        theme = app.palette()
        mine = QPalette(theme)
        if not theme.isBrushSet(QPalette.ColorGroup.Active, QPalette.ColorRole.Window):  # (not a palette given to the app)
            app.setPalette(QPalette())  # the theme's own, without what was put over it
            theme, mine = app.palette(), QPalette()
        for group in (QPalette.ColorGroup.Active, QPalette.ColorGroup.Inactive):
            for role in (QPalette.ColorRole.PlaceholderText, QPalette.ColorRole.Link):
                mine.setColor(group, role, QColor(readable(theme.color(group, role), _grounds(theme))))
        app.setPalette(mine)
    finally:
        app._zd_greying = False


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
QPushButton[primary="true"] {{ background: {GREEN_FILL}; color: white; border: 1px solid #186b3b;
  border-radius: 7px; padding: 6px 16px; font-weight: 600; }}
QPushButton[primary="true"]:hover {{ background: #1a7541; }}
QPushButton[primary="true"]:pressed {{ background: #16602f; }}
/* disabled: as pale as the other buttons that cannot be pressed, and not in bold, so that it never looks as if it could
   (light and dark). On white and in bold it was pressed, and nothing happened */
QPushButton[primary="true"]:disabled {{ background: rgba(127, 140, 141, 0.10); color: rgba(127, 140, 141, 0.80);
  border: 1px solid rgba(127, 140, 141, 0.25); font-weight: 400; }}

/* the keyboard focus on the green button must show (visual review 0.5, #14) */
QPushButton[primary="true"]:focus {{ border: 2px solid {ICON_BLUE}; }}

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
QToolButton[chip="true"]:checked {{ background: {CHOSEN}; color: palette(highlighted-text); border-color: {CHOSEN}; }}
/* the keyboard focus: 2 px of the highlight colour, the padding gives 1 px back so that nothing moves */
QToolButton[chip="true"]:focus {{ border: 2px solid palette(highlight); padding: 1px 8px; }}
/* on the blue of what is chosen, the colour of the words: a blue would not show */
QToolButton[chip="true"]:checked:focus {{ border-color: palette(text); }}

/* cards */
QFrame#card {{ border: 1px solid rgba(127, 140, 141, 0.35); border-radius: 12px; background: palette(base); }}
QFrame#tile {{ border: 1px solid rgba(127, 140, 141, 0.30); border-radius: 14px; background: palette(base); }}
QFrame#tile:hover {{ border-color: {ICON_GREEN}; }}
QFrame#tile:focus {{ border: 2px solid {ICON_GREEN}; }}

/* the queue bar */
QFrame#queuebar {{ border: none; border-top: 1px solid rgba(127, 140, 141, 0.35); background: palette(window); }}

/* page header */
QWidget#pageheader {{ border-bottom: 1px solid rgba(127, 140, 141, 0.25); }}

/* big search field on the home page */
QLineEdit#bigsearch {{ border: 2px solid rgba(39, 174, 96, 0.55); border-radius: 22px; padding: 9px 18px;
  font-size: 15px; background: palette(base); }}
QLineEdit#bigsearch:focus {{ border-color: {ICON_GREEN}; }}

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
    p.setBrush(QColor(as_icon(color)))
    off = canvas - diameter
    p.drawEllipse(off, off, diameter * 2, diameter * 2)
    p.end()
    pm.setDevicePixelRatio(2)
    return QIcon(pm)


def apply(app):
    readable_palette(app)
    app.setStyleSheet(STYLESHEET)

    def new_theme():
        readable_palette(app)
        app.setStyleSheet(STYLESHEET)  # every palette(...) again: a label with one kept the colour of the theme before
    later = QTimer(app)  # (Plasma changes the palette several times for one change of theme)
    later.setSingleShot(True)
    later.timeout.connect(new_theme)
    app.paletteChanged.connect(lambda _p: None if app._zd_greying else later.start(0))
