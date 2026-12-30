# SPDX-License-Identifier: GPL-3.0-or-later
"""The pieces of Programs (the redesign of 2.0): the rows of its one list, and the card on the right.

- ProgramList is the list: Home and End, the hand on the links, and the menu of a row (the right button, the menu key
  or Shift+F10: ProgramsPage.row_menu).
- ProgramDelegate draws a row of the list: the heading of a group (PROGRAMS, PACKAGES…), a program or a package (its
  icon, its name in bold and what it is; at the right where it comes from, as a pill, and its state under it:
  Installed, Prepared…), the row "Also online" at the end of a search, a link and a grey hint. What each row says
  comes from the page (ProgramsPage.row_*): the list keeps only the number of the row.
- ProgramCard is the package card (pkgdetails.PackageDetails: Information, Versions, Dependencies, Files, Changes)
  with the words of 2.0 (its buttons prepare the change in the bar at the bottom: no "To the queue:"), and room for
  the buttons of the program (Open, Protect…). What is not an RPM package (a Flatpak app, an AppImage, a web app)
  shows on it with show_other().
- CardAdapter lets the Applications page (pages/apps.py) draw an AppImage or a web app on this card: it writes into
  the adapter as into its own card, and the buttons it makes do what they did there.
"""

import html
import re

from PySide6.QtCore import QEvent, QObject, QRect, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QContextMenuEvent, QFont, QFontMetrics, QPainter, QPalette
from PySide6.QtWidgets import QLabel, QListWidget, QStyle, QStyledItemDelegate, QWidget

from ..i18n import _, pgettext
from ..style import ICON_GREY, ink, pill_fill, row_hover, row_selected, title_grey
from ..ui import discard
from .markbar import amp, check_rect, paint_check
from .pkgdetails import NAME_FITS, PackageDetails, table  # noqa: F401 (NAME_FITS: Programs takes it from here)

ROW_ROLE = Qt.ItemDataRole.UserRole + 11  # the number of the row in ProgramsPage.rows

# the kinds of rows
HEAD, APP, PKG, ONLINE, HINT, LINK = "head", "app", "pkg", "online", "hint", "link"


# ------------------------------------------------------------------ what a screen reader says of a row
A11Y_TEXT = Qt.ItemDataRole.AccessibleTextRole
A11Y_DESC = Qt.ItemDataRole.AccessibleDescriptionRole


def speak(item, said):
    """Set what a screen reader says of a row drawn by its delegate: said = (name, description), or None. Only
    when it changes (each change repaints the row). The rows are plain QListWidgetItems: a Python subclass of
    QListWidgetItem made the window crash in Python's collector."""
    name, description = said or (None, None)
    if item.data(A11Y_TEXT) != name:
        item.setData(A11Y_TEXT, name)
    if item.data(A11Y_DESC) != description:
        item.setData(A11Y_DESC, description)


class _LinkKeys(QObject):
    """The keyboard on a label with a link: Tab onto it selects its first link at once (Qt alone needs a second
    Tab), and Enter or Space opens it (Qt: only Enter, and only a selected one)."""

    def eventFilter(self, obj, ev):
        t = ev.type()
        if t == QEvent.Type.KeyPress and (ev.key() == Qt.Key.Key_Space or not obj.selectedText() and ev.key() in (
                Qt.Key.Key_Return, Qt.Key.Key_Enter)):
            links = re.findall(r"""<a\s[^>]*href=['"]([^'"]*)['"][^>]*>(.*?)</a>""", obj.text(), re.S)
            on = obj.selectedText().strip()
            here = [h for h, words in links if html.unescape(re.sub("<[^>]*>", "", words)).strip() == on]
            if links:
                obj.linkActivated.emit(html.unescape(here[0] if on and here else links[0][0]))
                return True
        elif t == QEvent.Type.FocusIn and ev.reason() in (Qt.FocusReason.TabFocusReason,
                                                          Qt.FocusReason.BacktabFocusReason,
                                                          Qt.FocusReason.ShortcutFocusReason):
            on = ev.reason() != Qt.FocusReason.BacktabFocusReason  # backwards: its last link first
            QTimer.singleShot(0, lambda o=obj: self._first(o, on))
        return False

    @staticmethod
    def _first(label, forward=True):
        import shiboken6
        if shiboken6.isValid(label) and label.hasFocus() and not label.selectedText() and "<a " in label.text():
            label.focusNextPrevChild(forward)  # (with a link to go to, the focus stays on the label)


def keyboard_link(label, name):
    """A label whose link opens with the keyboard: a stop of Tab, Enter or Space opens it; name is what a screen
    reader says of it (plain words, no arrows)."""
    label.setTextInteractionFlags(Qt.TextInteractionFlag.LinksAccessibleByMouse
                                  | Qt.TextInteractionFlag.LinksAccessibleByKeyboard)
    label.setAccessibleName(name)
    if not label.findChild(_LinkKeys):
        label.installEventFilter(_LinkKeys(label))


def menu_key(ev):
    """Whether a key press asks for the menu of what has the focus: the menu key, or Shift+F10 (as in Plasma). Qt
    turns only the menu key into a context menu event, and not on every platform: both come here too."""
    mods = ev.modifiers() & ~Qt.KeyboardModifier.KeypadModifier
    return ((ev.key() == Qt.Key.Key_Menu and not mods)
            or (ev.key() == Qt.Key.Key_F10 and mods == Qt.KeyboardModifier.ShiftModifier))


def settling(buttons):
    """Whether some of these buttons were just added to a card in sight and are not shown yet (a layout shows them
    with a queued call): the menu of the right button waits a moment for them, or it would miss them."""
    return any(b is not None and b.isHidden() and not b.testAttribute(Qt.WidgetAttribute.WA_WState_ExplicitShowHide)
               for b in buttons)


def first_last(view, last):
    """The first (or last) row of a list that can be chosen: the group titles cannot, and Qt's Home and End stop
    on them."""
    rows = range(view.count() - 1, -1, -1) if last else range(view.count())
    for i in rows:
        it = view.item(i)
        if it.flags() & Qt.ItemFlag.ItemIsSelectable and not it.isHidden():
            return it
    return None


def a_page_away(view, down):
    """The row a page below (or above) the current one, among the ones that can be chosen; where the page is all
    titles, the nearest one after them. None: there is none."""
    cur = view.currentItem()
    if cur is None:
        return first_last(view, False)
    here = view.visualItemRect(cur)
    page = max(here.height(), view.viewport().height() - here.height())
    step, found = 1 if down else -1, None
    i = view.row(cur) + step
    while 0 <= i < view.count():
        it = view.item(i)
        if it.flags() & Qt.ItemFlag.ItemIsSelectable and not it.isHidden():
            if found is not None and abs(view.visualItemRect(it).top() - here.top()) > page:
                break
            found = it
        i += step
    return found


class _TitledKeys(QObject):
    """Home, End, Page Up and Page Down on a list with group titles (over_titles)."""

    def eventFilter(self, view, ev):
        if ev.type() != QEvent.Type.KeyPress or ev.modifiers() & ~Qt.KeyboardModifier.KeypadModifier:
            return False
        key = ev.key()
        if key in (Qt.Key.Key_Home, Qt.Key.Key_End):
            it = first_last(view, key == Qt.Key.Key_End)
        elif key in (Qt.Key.Key_PageUp, Qt.Key.Key_PageDown):
            it = a_page_away(view, key == Qt.Key.Key_PageDown)
        else:
            return False
        if it is not None:
            view.setCurrentItem(it)
            view.scrollToItem(it)
            if view.row(it) == view.row(first_last(view, False)):
                view.scrollToTop()  # the title over the first one stays in sight
        ev.accept()
        return True


def over_titles(view):
    """A list whose group titles cannot be chosen: Home, End, Page Up and Page Down go to a row that can (Qt's own
    stop at a title, and the page keys go no further)."""
    view.installEventFilter(_TitledKeys(view))


class ProgramList(QListWidget):
    """The list of Programs: Home, End and the page keys go to a row that can be chosen, and the rows that are links
    (“Also online”, “Show it in…”) show the hand."""

    def __init__(self, page, parent=None):
        super().__init__(parent)
        self.page = page
        self.setMouseTracking(True)
        over_titles(self)

    def keyPressEvent(self, ev):
        if menu_key(ev):
            self.page.row_menu(None)  # the menu of the row chosen, as the right button gives it
            ev.accept()
            return
        super().keyPressEvent(ev)

    def contextMenuEvent(self, ev):
        """The right button on a row chooses it and opens a menu with the buttons of its card (the review of 2.0,
        R-20); from the keyboard (the menu key), the menu of the row chosen."""
        mouse = ev.reason() == QContextMenuEvent.Reason.Mouse
        self.page.row_menu(ev.pos() if mouse else None)  # (the position in the viewport, as the event gives it)
        ev.accept()

    def mouseMoveEvent(self, ev):
        super().mouseMoveEvent(ev)
        idx = self.indexAt(ev.position().toPoint())
        e = self.page.row(idx.data(ROW_ROLE)) if idx.isValid() else None
        link = bool(e) and e["t"] in (ONLINE, LINK)
        self.viewport().setCursor(Qt.CursorShape.PointingHandCursor if link else Qt.CursorShape.ArrowCursor)


# ------------------------------------------------------------------ the rows
class ProgramDelegate(QStyledItemDelegate):
    """A row of the list, drawn from what the page says of it (row_icon, row_pill, row_state…)."""

    def __init__(self, page):
        super().__init__(page)
        self.page = page

    def _entry(self, index):
        return self.page.row(index.data(ROW_ROLE))

    def sizeHint(self, option, index):
        e = self._entry(index)
        fm = option.fontMetrics
        t = e["t"] if e else HINT
        if t == HEAD:
            return QSize(200, max(28, int(fm.height() * 1.9)))
        if t == HINT:
            lines = max(1, min(4, len(e.get("text", "")) // 48 + 1)) if e else 1
            return QSize(200, fm.height() * lines + 26)
        return QSize(200, max(52, fm.height() * 2 + 20))

    def paint(self, p, option, index):
        e = self._entry(index)
        if not e:
            return
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        t = e["t"]
        if t == HEAD:
            self._head(p, option, index, e)
        elif t == HINT:
            self._hint(p, option, e)
        else:
            self._item(p, option, e)
        p.restore()

    @staticmethod
    def _grey(option):
        return title_grey(option.palette)

    def _head(self, p, option, index, e):
        r = option.rect
        p.fillRect(r, QColor(127, 140, 141, 22))
        line = QColor(127, 140, 141, 70)
        p.setPen(line)
        if index.row() > 0:
            p.drawLine(r.topLeft(), r.topRight())
        p.drawLine(r.bottomLeft(), r.bottomRight())
        f = QFont(option.font)
        f.setBold(True)
        f.setPointSizeF(option.font.pointSizeF() * 0.82)
        f.setLetterSpacing(QFont.SpacingType.PercentageSpacing, 106)
        p.setFont(f)
        p.setPen(self._grey(option))
        text = e["text"].upper()
        if e.get("count") is not None:
            text += f"  ·  {e['count']}"
        fm = QFontMetrics(f)
        p.drawText(r.adjusted(12, 0, -10, 0), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                   fm.elidedText(text, Qt.TextElideMode.ElideRight, max(20, r.width() - 22)))

    def _hint(self, p, option, e):
        r = option.rect.adjusted(14, 6, -14, -6)
        f = QFont(option.font)
        f.setItalic(True)
        p.setFont(f)
        p.setPen(self._grey(option))
        p.drawText(r, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft | Qt.TextFlag.TextWordWrap,
                   e.get("text", ""))

    def _item(self, p, option, e):
        page = self.page
        r = option.rect.adjusted(4, 2, -4, -2)
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        if selected:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(row_selected())
            p.drawRoundedRect(r, 9, 9)
        elif option.state & QStyle.StateFlag.State_MouseOver:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(row_hover())
            p.drawRoundedRect(r, 9, 9)
        shift = 0
        if page.markable(e):
            paint_check(p, check_rect(r), page.is_marked(e), option.palette)
            shift = 26
        ic = page.row_icon(e)
        if ic is not None and not ic.isNull():
            ic.paint(p, QRect(r.left() + 10 + shift, r.top() + (r.height() - 32) // 2, 32, 32))

        small = QFont(option.font)
        small.setPointSizeF(option.font.pointSizeF() * 0.86)
        sfm = QFontMetrics(small)
        right = r.right() - 8
        col = 0
        t = e["t"]
        if t in (ONLINE, LINK):
            big = QFont(option.font)
            big.setPointSizeF(option.font.pointSizeF() * 1.3)
            p.setFont(big)
            p.setPen(self._grey(option))
            p.drawText(QRect(right - 16, r.top(), 16, r.height()), Qt.AlignmentFlag.AlignCenter, "›")
            col = 20
        else:
            pill = page.row_pill(e)
            state = page.row_state(e)
            cap = int(r.width() * 0.36)  # the name and what it is come first
            pw = min(sfm.horizontalAdvance(pill[0]) + 16, cap) if pill else 0
            sw = min(sfm.horizontalAdvance("● " + state[0]) + 2, cap) if state else 0
            col = max(pw, sw)
            p.setFont(small)
            if pill:
                text, color = pill
                y = r.top() + 7 if state else r.center().y() - 10
                br = QRect(right - pw, y, pw, 20)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(pill_fill(color))
                p.drawRoundedRect(br, 10, 10)
                p.setPen(QColor(ink(color)))
                p.drawText(br, Qt.AlignmentFlag.AlignCenter, sfm.elidedText(text, Qt.TextElideMode.ElideRight, pw - 10))
            if state:
                text, color = state
                y = r.bottom() - 6 - sfm.height() if pill else r.center().y() - sfm.height() // 2
                p.setPen(QColor(ink(color)) if color else self._grey(option))
                p.drawText(QRect(right - sw, y, sw, sfm.height()),
                           Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                           sfm.elidedText("● " + text, Qt.TextElideMode.ElideRight, sw))

        tx = r.left() + 52 + shift
        tw = max(30, right - col - 10 - tx)
        title, line = page.row_texts(e)
        bold = QFont(option.font)
        bold.setBold(True)
        bfm = QFontMetrics(bold)
        p.setFont(bold)
        if t in (ONLINE, LINK):
            p.setPen(option.palette.color(QPalette.ColorRole.Link))
        else:
            p.setPen(option.palette.color(QPalette.ColorRole.Text))
        top = r.top() + (r.height() - bfm.height() - option.fontMetrics.height() - 2) // 2
        p.drawText(QRect(tx, top, tw, bfm.height()), Qt.AlignmentFlag.AlignLeft,
                   bfm.elidedText(title, Qt.TextElideMode.ElideRight, tw))
        p.setFont(option.font)
        p.setPen(QColor(ink(e["line_color"])) if e.get("line_color") else self._grey(option))
        fm = option.fontMetrics
        p.drawText(QRect(tx, top + bfm.height() + 2, tw, fm.height()), Qt.AlignmentFlag.AlignLeft,
                   fm.elidedText(line, Qt.TextElideMode.ElideRight, tw))

    def editorEvent(self, event, model, option, index):
        """A click on the box (or Space on the row) ticks it; a click elsewhere chooses the row."""
        e = self._entry(index)
        if not e or not self.page.markable(e):
            return False
        toggle = False
        if event.type() == QEvent.Type.MouseButtonRelease and event.button() == Qt.MouseButton.LeftButton and \
                check_rect(option.rect.adjusted(4, 2, -4, -2)).adjusted(-5, -5, 5, 5).contains(
                    event.position().toPoint()):
            toggle = True
        elif event.type() == QEvent.Type.KeyPress and event.key() in (Qt.Key.Key_Space, Qt.Key.Key_Select):
            toggle = True
        if toggle:
            shift = event.type() == QEvent.Type.MouseButtonRelease and \
                bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
            self.page.toggle_mark(e, to_here=shift)
            return True
        return False


# ------------------------------------------------------------------ the card
class ProgramCard(PackageDetails):
    """The card of the row chosen. A package (or a program that is one): the package card with the words of 2.0 and
    the program's own buttons after its own (set_mode_buttons). Anything else: show_other()."""

    def __init__(self, page, ctx, parent=None):
        super().__init__(page, ctx, parent)  # (it calls set_buttons and clear: they wait for _ready)
        self.page = page
        self.entry = None  # the program shown (an app dict of apps.py), or None for a package
        self.mode = "none"  # "package", "other" or "none"
        self._mode_btns = []
        self.compact = "main"  # Install… or Remove…, and "More ▾" with the rest
        btn_box = self.b_lock.parentWidget()
        self.flow = btn_box.layout()
        content = btn_box.parentWidget()
        v = content.layout()
        # under the row of buttons, the card's grey line (prep_line: "Each button prepares the change in the bar at
        # the bottom…"), then the rating and the screenshots of a program (pages/appinfo.py), only when there are some
        from .appinfo import AppMedia
        self.media = AppMedia(ctx, self)
        v.insertWidget(v.indexOf(self.prep_line) + 1, self.media)
        from .whycard import WhyBox
        self.why = WhyBox(self)
        v.insertWidget(v.indexOf(self.prep_line) + 1, self.why)
        self.d_state.setTextFormat(Qt.TextFormat.RichText)  # every value in it is escaped (show_state)
        self.b_download.setText(_("Download it…"))
        self.tabs.currentChanged.connect(self._tab_changed)
        self._ready = True
        self.set_buttons(None)

    # ------------------------------------------------------------ what it shows
    def show_package(self, d, entry=None, overrides=None):
        """A package as backend.search gives it; entry: the program it is (an app dict), or None."""
        self.entry = entry
        self.mode = "package"
        self.set_mode_buttons([])
        self.load(d, overrides)
        self.media.show_for(entry if entry and entry.get("kind") == "rpm" else None)

    def load(self, d, overrides=None):
        super().load(d, overrides)
        self._program_title()
        self.why.look()

    def refine(self, d):
        super().refine(d)
        self._program_title()
        self.why.look()

    def _program_title(self):
        """A program shows with its own name and what it is ('VLC media player'), not its package's ('vlc'): the
        package's name is in the line under them."""
        if self.entry and self.current:
            self.d_name.setText(self.entry.get("name") or self.current["name"])
            if self.entry.get("summary"):
                self.d_summary.setText(self.entry["summary"])

    def show_other(self, entry, title, summary, qicon, info_html, tabs=(), buttons=(), media_app=None):
        """Something that is not an RPM package: its Information (and other tabs), and its buttons."""
        self.entry = entry
        self.mode = "other"
        self.show_simple(title, summary, qicon, info_html, tabs,
                         ("flatpak", entry["package"]) if entry.get("kind") == "flatpak" else None)
        self.set_mode_buttons(list(buttons))
        self.media.show_for(media_app)
        self.why.look()

    def clear(self, hint=None):
        if getattr(self, "_ready", False):
            self.entry = None
            self.mode = "none"
            self.set_mode_buttons([])
            self.media.show_for(None)
        super().clear(hint)
        if getattr(self, "_ready", False):
            self.why.look()

    def refresh(self):
        super().refresh()
        self.why.look()

    def set_mode_buttons(self, widgets):
        """The program's own buttons, after the package's (Open, Protect…), or the buttons of a Flatpak app or an
        AppImage. A widget with the property prepares=True only prepares a change (the grey line says so)."""
        self._note_focus()
        for w in self._mode_btns:
            self.flow.removeWidget(w)
            discard(w)
        self._mode_btns = []
        prev = self.b_download  # the last of the package's buttons: Tab goes on to the program's, as they show
        for w in widgets:
            self.flow.addWidget(w)
            self._mode_btns.append(w)
            QWidget.setTabOrder(prev, w)
            prev = w
        self.flow.removeWidget(self.b_more)  # "More" after the main button, also when that is the program's own
        self.flow.addWidget(self.b_more)
        self.flow.invalidate()
        self.set_buttons(self.current if self.mode == "package" else None)

    def _prepares(self):
        """The package's buttons that prepare a change, or the program's own (the property prepares=True)."""
        if not getattr(self, "_ready", False):
            return super()._prepares()
        mine = any(w.property("prepares") for w in self._mode_btns)
        return self.stack.currentIndex() == 1 and (super()._prepares() or mine)

    # ------------------------------------------------------------ the words of 2.0
    def _short(self):
        """The name for a button: the program's ('VLC') or the package's, when it fits."""
        name = (self.entry or {}).get("name") or (self.current or {}).get("name") or ""
        return amp(name) if name and len(name) <= NAME_FITS else None

    def set_buttons(self, d):
        super().set_buttons(d)
        if not getattr(self, "_ready", False):
            return
        name = self._short()
        self._action_texts(name)
        self.b_remove.setText(_("Remove {name}…").format(name=name) if name else pgettext("program", "Remove it…"))
        if not self._dl_busy:
            self.b_download.setText(_("Download it…"))
        self._prep_line()
        self._compact()

    def _download_state(self, d):
        super()._download_state(d)
        if not self._dl_busy and self.b_download.isEnabled():
            self.b_download.setText(_("Download it…"))

    def show_state(self, d):
        """Under the name, in one line: the state, the version, where it comes from, and whether it is the newest."""
        installed = bool(d.get("installed"))
        text, color = (self.page.prepared_text(d["name"], installed) or self.page.plain_state(d["name"], installed)
                       or (_("Not installed"), None))
        e = html.escape
        parts = [f"<span style='color:{ink(color or ICON_GREY)}'>●&nbsp;{e(text)}</span>"]
        inst = d.get("installed") or {}
        best = d.get("best") or {}
        version = inst.get("edition") or best.get("edition") or ""
        title = (self.entry or {}).get("name") or ""
        if title and title.lower() != d["name"].lower():
            version = f"{d['name']} {version}".strip()  # the package of a program: its name, then its version
        if version:
            parts.append(e(version))
        pill = self.page.repo_pill((inst or best).get("repo", "")) if (inst or best) and \
            (inst or best).get("repo", "") is not None else None
        if pill:
            parts.append(f"<span style='color:{ink(pill[1])}'>{e(pill[0])}</span>")
        if inst and best and inst.get("edition") == best.get("edition") and d["name"] not in self.host.updates:
            parts.append(e(_("the newest")))
        also = self.page.also_on(self.entry) if self.entry else ""
        if also:
            parts.append(e(_("also on {places}").format(places=also)))
        self.d_state.setText(" · ".join(parts))
        self.d_state.setStyleSheet("")

    def _fill_versions(self, d):
        super()._fill_versions(d)
        n = len(d.get("versions") or ())
        self.fit_tabs.label(self.tabs.widget(1), _("Versions ({n})").format(n=n) if n else _("Versions"),
                            pgettext("tab-short", "Versions ({n})").format(n=n) if n else
                            pgettext("tab-short", "Versions"))

    def _tab_changed(self, i):
        """Versions of a program shown from the list of what you have: asked for only when its tab is opened."""
        d = self.current
        if i == 1 and d and not d.get("versions") and not d.get("_asked"):
            d["_asked"] = True
            self.page.ask_versions(d["name"])


class CardAdapter:
    """What the Applications page writes into its card (show_app, set_info, set_buttons…), drawn on a ProgramCard:
    AppsPage._show_appimage and _show_webapp, with every button they make, without a copy of them here."""

    def __init__(self, card, entry):
        self.card, self.entry = card, entry
        self._rows, self._note = [], ""

    def font(self):  # AppsPage._named measures a label with it
        return self.card.font()

    def _html(self):
        notes = "".join(f"<p>{html.escape(n)}</p>" for n in (self._note or "").split("\n\n") if n.strip())
        return table(self._rows) + notes

    def show_app(self, ic, name, summary, rows, note="", app=None):
        self._rows, self._note = list(rows), note
        self.card.show_other(self.entry, name, summary, ic, self._html(), media_app=app)

    def set_info(self, rows, note=""):
        self._rows, self._note = list(rows), note
        self.card.t_info.setHtml(self._html())

    def set_buttons(self, buttons):
        # "To the queue:" is not said any more (2.0): the buttons that prepare a change say it in their tooltip
        shown = []
        for b in buttons:
            if isinstance(b, QLabel) and b.objectName() == "toqueue":
                b.deleteLater()
                continue
            shown.append(b)
        self.card.set_mode_buttons(shown)

    def set_choice(self, widgets):
        for w in widgets:
            w.deleteLater()

    def clear(self, text=""):
        self.card.clear(text)
