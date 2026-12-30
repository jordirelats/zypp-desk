# SPDX-License-Identifier: GPL-3.0-or-later
"""“What do you want to do?”: the start of the window (the redesign of 2.0). A big search field, what is worth
doing now, the places with how each one is, and the last changes."""

import html

from PySide6.QtCore import QLocale, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QAccessible, QAccessibleActionInterface, QColor, QPainter, QPainterPath
from PySide6.QtWidgets import (QAccessibleWidget, QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QSizePolicy,
                               QToolButton, QVBoxLayout, QWidget)

from .. import APP_ID, backend, flatpak, host, langcheck, websources
from ..i18n import _, ngettext
from ..question import enter_never, enter_presses
from ..style import GREEN, ORANGE, RED
from ..tasks import run_async
from ..txqueue import Action
from ..ui import Card, FlowLayout, Page, app_link, button, heading, icon, muted
from .frame import place_pixmap
from .markbar import prepares_line
from .programlist import keyboard_link


class CardButton:
    """What makes a card (a QFrame) work as a button: a click counts only when the button is pressed and released
    on it (let go outside, and nothing happens), Enter or Space, a darker fill while it is pressed, and, for a screen
    reader, a button with a name and a description (_ButtonAccessible). Mixed in before QFrame."""

    _down = False

    def _set_down(self, on):
        if on != self._down:
            self._down = on
            self.update()

    def mousePressEvent(self, ev):
        if ev.button() == Qt.MouseButton.LeftButton:
            self._set_down(True)
        super().mousePressEvent(ev)

    def mouseMoveEvent(self, ev):
        if ev.buttons() & Qt.MouseButton.LeftButton and self._down != self.rect().contains(ev.position().toPoint()):
            self._down = not self._down  # (pressed, and the pointer went out or came back)
            self.update()
        super().mouseMoveEvent(ev)

    def mouseReleaseEvent(self, ev):
        was = self._down
        self._set_down(False)
        if ev.button() == Qt.MouseButton.LeftButton and was and self.rect().contains(ev.position().toPoint()):
            self.clicked.emit()
        super().mouseReleaseEvent(ev)

    def keyPressEvent(self, ev):
        if ev.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.clicked.emit()
            return
        super().keyPressEvent(ev)

    def focusOutEvent(self, ev):
        self._set_down(False)
        super().focusOutEvent(ev)

    def paintEvent(self, ev):
        super().paintEvent(ev)
        if self._down:  # pressed: the card a little darker, under its texts
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            path = QPainterPath()
            path.addRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 13, 13)
            p.fillPath(path, QColor(127, 140, 141, 46))
            p.end()


class _ButtonAccessible(QAccessibleWidget):
    """A card, for a screen reader: a button (its accessible name and description), that “press” opens."""

    def __init__(self, widget):
        super().__init__(widget, QAccessible.Role.Button)

    def actionNames(self):
        press = QAccessibleActionInterface.pressAction()
        return [press] + [a for a in super().actionNames() if a != press]

    def doAction(self, name):
        if name == QAccessibleActionInterface.pressAction():
            self.widget().clicked.emit()
            return
        super().doAction(name)


def _accessible(classname, obj):
    if classname in ("Tile", "PlaceCard") and isinstance(obj, CardButton):
        return _ButtonAccessible(obj)
    return None


QAccessible.installFactory(_accessible)


class Tile(CardButton, QFrame):
    clicked = Signal()

    def __init__(self, icon_name, title, color, parent=None):
        super().__init__(parent)
        self.setObjectName("tile")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)  # Tab reaches it; Enter or Space opens it
        self.setAccessibleName(title)
        self.color = color
        h = QHBoxLayout(self)
        h.setContentsMargins(16, 14, 16, 14)
        h.setSpacing(14)
        badge = QLabel(self)
        badge.setFixedSize(52, 52)
        badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        r, g, b = (int(color[i:i + 2], 16) for i in (1, 3, 5))
        badge.setStyleSheet(f"background: rgba({r}, {g}, {b}, 0.16); border-radius: 14px;")
        badge.setPixmap(icon(icon_name, "package-x-generic").pixmap(32, 32))
        h.addWidget(badge, 0, Qt.AlignmentFlag.AlignTop)
        v = QVBoxLayout()
        v.setSpacing(2)
        self.title = QLabel(title, self)
        f = self.title.font()
        f.setBold(True)
        self.title.setFont(f)
        self.title.setWordWrap(True)  # long words in German and French: the tile wraps, the window stays
        self.big = QLabel("…", self)
        fb = self.big.font()
        fb.setPointSizeF(fb.pointSizeF() * 1.45)
        fb.setBold(True)
        self.big.setFont(fb)
        self.big.setWordWrap(True)
        self.big.setStyleSheet(f"color: {color};")
        self.small = muted("", self)
        v.addWidget(self.title)
        v.addWidget(self.big)
        v.addWidget(self.small)
        self.extra = QHBoxLayout()
        v.addLayout(self.extra)
        v.addStretch(1)
        h.addLayout(v, 1)

    def set(self, big, small="", color=None, small_color=None):
        self.big.setText(big)
        self.small.setText(small)
        if color:
            self.big.setStyleSheet(f"color: {color};")
        # a warning in the small line shows in its colour; otherwise the usual grey
        self.small.setStyleSheet(f"color: {small_color}; font-weight: 600;" if small_color
                                 else "color: palette(placeholder-text);")
        self.setAccessibleDescription(" · ".join(x for x in (big, small) if x and x != "…"))


class PlaceCard(CardButton, QFrame):
    """A place of "Or go straight to": its icon, Alt+n, its name and how it is, in one line."""
    clicked = Signal()

    def __init__(self, icon_name, title, alt, parent=None):
        super().__init__(parent)
        self.setObjectName("tile")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName(title)
        v = QVBoxLayout(self)
        v.setContentsMargins(14, 12, 14, 12)
        v.setSpacing(4)
        top = QHBoxLayout()
        pic = QLabel(self)
        pic.setPixmap(place_pixmap(icon_name, 26))
        top.addWidget(pic)
        top.addStretch(1)
        key = QLabel(f"Alt+{alt}", self)
        key.setStyleSheet("color: palette(placeholder-text); border: 1px solid rgba(127,140,141,0.4);"
                          " border-radius: 4px; padding: 0px 4px;")
        kf = key.font()
        kf.setPointSizeF(kf.pointSizeF() * 0.8)
        key.setFont(kf)
        top.addWidget(key, 0, Qt.AlignmentFlag.AlignTop)
        v.addLayout(top)
        self.title = QLabel(title, self)
        f = self.title.font()
        f.setBold(True)
        self.title.setFont(f)
        v.addWidget(self.title)
        self.small = muted("…", self)
        self.small.setWordWrap(True)
        v.addWidget(self.small)
        v.addStretch(1)  # (the cards are as tall as the tallest: the room left goes under the words, in all of them)
        self.setToolTip(_("Opens {place} (Alt+{n})").format(place=title, n=alt))
        self.setAccessibleDescription(self.toolTip())

    def set(self, text, color=None):
        self.small.setText(text)
        self.small.setStyleSheet(f"color: {color}; font-weight: 600;" if color else "color: palette(placeholder-text);")
        # how the place is, then where the card goes: what the screen reader says after its name
        self.setAccessibleDescription(" · ".join(x for x in (text, self.toolTip()) if x and x != "…"))


class SearchField(QLineEdit):
    """The big search, with "Ctrl+K" at its right end (while the results show, how to move in them)."""

    KEY = ("color: palette(placeholder-text); border: 1px solid rgba(127,140,141,0.4); border-radius: 4px;"
           " padding: 0px 4px; background: transparent;")
    PLAIN = "color: palette(placeholder-text); background: transparent;"

    def __init__(self, parent=None):
        super().__init__(parent)
        self.hint = QLabel("Ctrl+K", self)
        self.hint.setStyleSheet(self.KEY)
        hf = self.hint.font()
        hf.setPointSizeF(hf.pointSizeF() * 0.8)
        self.hint.setFont(hf)
        self.hint.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)  # (the ✕ next to it gets the clicks)
        self.setClearButtonEnabled(True)  # ✕ at the right end, while there is text: back to the start
        self.textChanged.connect(lambda _t: QTimer.singleShot(0, self._place_hint))  # (the ✕ shows or hides)
        self.setTextMargins(0, 0, self.hint.sizeHint().width() + 8, 0)

    def set_hint(self, text=None):
        """The text at the right end: "Ctrl+K" as a key (None), or a line in grey."""
        self.hint.setStyleSheet(self.PLAIN if text else self.KEY)
        self.hint.setText(text or "Ctrl+K")
        self.hint.adjustSize()
        self._place_hint()

    def _clear_width(self):
        """The room the ✕ takes at the right end while it shows (while there is text; it fades in and out)."""
        if not self.text():
            return 0
        right = [b for b in self.findChildren(QToolButton) if b.x() > self.width() // 2]
        return max((self.width() - b.x() for b in right), default=0)

    def _place_hint(self):
        hs = self.hint.sizeHint()
        self.hint.resize(hs)
        clear = self._clear_width()
        self.setTextMargins(0, 0, hs.width() + 8 + (4 if clear else 0), 0)
        self.hint.move(self.width() - hs.width() - max(18, clear + 6), (self.height() - hs.height()) // 2)

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        self._place_hint()


LINKS = Qt.TextInteractionFlag.LinksAccessibleByMouse | Qt.TextInteractionFlag.LinksAccessibleByKeyboard


def _link_label(text, parent):
    """A link in a line (“Undo…”): the mouse and the keyboard (Tab reaches it, Enter opens it)."""
    w = QLabel(app_link("go", text), parent)
    w.setTextFormat(Qt.TextFormat.RichText)
    w.setTextInteractionFlags(LINKS)
    return w


class HomePage(Page):
    """"What do you want to do?": the start of the window, and its search. Under the search, what is worth doing
    now; then the five places with how each one is, and the last changes Zypp Desk made (with Undo)."""
    key = "home"
    title = _("What do you want to do?")
    icon_name = "edit-find"

    def __init__(self, ctx, parent=None):
        super().__init__(ctx, parent)
        outer = QHBoxLayout(self)
        outer.setContentsMargins(22, 18, 22, 12)
        outer.addStretch(1)
        col = QWidget(self)
        col.setMaximumWidth(1240)
        col.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        outer.addWidget(col, 40)
        outer.addStretch(1)
        lay = QVBoxLayout(col)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)
        logo = QLabel(col)
        logo.setPixmap(icon(APP_ID, "system-software-install").pixmap(56, 56))
        logo.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(logo)
        hello = heading(_("What do you want to do?"), 1.7)
        hello.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(hello)
        self.product = muted("", col)
        self.product.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self.product)
        # the language of the computer missing from zypper's languages: its translations never arrive (langcheck)
        self.lang_note = QFrame(col)
        self.lang_note.setObjectName("langnote")
        self.lang_note.setStyleSheet("QFrame#langnote { background: rgba(29, 153, 243, 0.08); border: 1px solid "
                                     "rgba(29, 153, 243, 0.35); border-radius: 10px; }")
        ln = QHBoxLayout(self.lang_note)
        ln.setContentsMargins(14, 10, 14, 10)
        ln.setSpacing(12)
        pic = QLabel(self.lang_note)
        pic.setPixmap(icon("preferences-desktop-locale").pixmap(32, 32))
        ln.addWidget(pic, 0, Qt.AlignmentFlag.AlignTop)
        self.lang_text = QLabel(self.lang_note)
        self.lang_text.setWordWrap(True)
        self.lang_text.setTextFormat(Qt.TextFormat.PlainText)
        texts = QVBoxLayout()
        texts.setSpacing(4)
        texts.addWidget(self.lang_text)
        # its button only prepares the language: it is not the green button, and a grey line under the text says so
        self.lang_prep = prepares_line(self.lang_note)
        self.lang_prep.setTextFormat(Qt.TextFormat.PlainText)
        texts.addWidget(self.lang_prep)
        ln.addLayout(texts, 1)
        self.lang_btn = button("", "list-add", self._add_language)
        ln.addWidget(self.lang_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        self.lang_note.hide()
        self._lang_code = None
        lay.addWidget(self.lang_note)
        ctx.queue.changed.connect(self._lang_refresh)

        self.search = SearchField(col)
        self.search.setObjectName("bigsearch")
        self.search.setAccessibleName(_("What do you want to do?"))
        self.search.setMaximumWidth(820)
        self.search.setPlaceholderText(_("A program, a package or a task: “vlc”, “clean”, “add a repository”…"))
        self.search.addAction(icon("edit-find"), QLineEdit.ActionPosition.LeadingPosition)
        # (Enter, ↑ ↓ and Esc: the results of the search, FindPanel, take them; see _search_room)
        self.search.setToolTip(_("Finds programs, packages, tasks and options as you type. ↑ ↓ choose, Enter does "
                                 "it, Esc goes back."))
        srow = QHBoxLayout()
        srow.addStretch(1)
        srow.addWidget(self.search, 30)
        srow.addStretch(1)
        lay.addLayout(srow)

        # what is worth doing now: the routine (the one green button), and the others when they apply
        sugg = QWidget(col)
        self.sugg = FlowLayout(sugg, spacing=8, center=True)
        self.run_btn = button(_("Update everything…"), "system-software-update", self._update_everything,
                              primary=True)
        self._routine_tip()
        self.b_online = button(_("Search online…"), "internet-services", self._search_online)
        self.b_online.setToolTip(_("Look for it in the openSUSE Build Service, in Fedora COPR and on Flathub"))
        self.b_disk = button("", "drive-harddisk", lambda: ctx.go("computer"))
        self.b_disk.setToolTip(_("Opens Computer: emptying the cache and removing old kernels give room back."))
        self.b_disk.hide()
        self.b_repo = button(_("Add a repository…"), "list-add", self._add_repo)
        self.b_repo.setToolTip(_("Opens Sources › Repositories and its “Add a repository…”."))
        # (no “Undo the last change…” here: each row of “Last changes” has its own “Undo…”, which says which change
        # it undoes; two ways of doing the same were one too many)
        # with everything up to date there is nothing to update: this one takes its place (the button of Updates)
        self.b_look = button(_("Look for new updates"), "view-refresh", self._look_for_new)
        self.b_look.hide()
        for b in (self.run_btn, self.b_look, self.b_online, self.b_disk, self.b_repo):
            self.sugg.addWidget(b)
        # Enter as on the places of the top row: it presses what only looks, opens or goes; the one that updates
        # says that Space chooses it
        enter_presses(self.b_look, self.b_online, self.b_disk, self.b_repo)
        enter_never(self.run_btn)
        lay.addWidget(sugg)
        lay.addSpacing(10)

        go_lbl = QLabel(_("OR GO STRAIGHT TO"), col)
        gf = go_lbl.font()
        gf.setPointSizeF(gf.pointSizeF() * 0.85)
        gf.setBold(True)
        go_lbl.setFont(gf)
        go_lbl.setStyleSheet("color: palette(placeholder-text);")
        lay.addWidget(go_lbl)
        from .frame import PLACES
        self.cards = {}
        grid = QGridLayout()
        grid.setSpacing(12)
        for i, (key, name, ic, _pages, alt) in enumerate(PLACES[1:]):
            c = PlaceCard(ic, name, alt, col)
            c.clicked.connect(lambda k=key: ctx.go_place(k))
            grid.addWidget(c, 0, i)
            grid.setColumnStretch(i, 1)
            self.cards[key] = c
        self.grid = grid
        self._cols = 5
        lay.addLayout(grid)

        # the last changes Zypp Desk made, with Undo
        self.last = Card(parent=col)
        lv = self.last.lay
        lv.setContentsMargins(16, 12, 16, 10)
        lv.setSpacing(6)
        lh = QHBoxLayout()
        lt = QLabel(_("Last changes"), self.last)
        f = lt.font()
        f.setBold(True)
        lt.setFont(f)
        lh.addWidget(lt)
        lh.addStretch(1)
        all_hist = _link_label(_("All of History ›"), self.last)
        all_hist.setAccessibleName(_("All of History ›").rstrip(" ›"))
        all_hist.linkActivated.connect(lambda _k: ctx.go("history"))
        lh.addWidget(all_hist)
        lv.addLayout(lh)
        self.last_rows = QVBoxLayout()
        self.last_rows.setSpacing(4)
        lv.addLayout(self.last_rows)
        self.last.hide()
        lay.addWidget(self.last)
        lay.addStretch(1)
        # "Move to another computer": save this computer's software in a file, or open one from another computer
        move = QLabel(col)
        move.setTextFormat(Qt.TextFormat.RichText)
        move.setWordWrap(True)
        move.setAlignment(Qt.AlignmentFlag.AlignCenter)
        links = (("export", _("Save this computer's software…")), ("import", _("Open another computer's file…")))
        move.setText(html.escape(_("Moving to another computer?")) + " " + " · ".join(app_link(*x) for x in links))
        # Tab goes from one link to the other, Enter or Space opens it
        keyboard_link(move, " ".join([_("Moving to another computer?"), *(text for _key, text in links)]))
        move.linkActivated.connect(self._move)
        lay.addWidget(move)
        self._search_room(lay, srow)

    # ------------------------------------------------ the search: its results take the place of the rest
    def _search_room(self, lay, srow):
        """What is above the search field and what is under it go into one widget each, so that the results of the
        search (findpanel.FindPanel) take their place while the field has text. Their own parts keep showing or
        hiding as they do."""
        from .findpanel import FindPanel
        col = lay.parentWidget()
        items = []
        while lay.count():
            items.append((lay.stretch(0), lay.takeAt(0)))
        self.above, self.below = QWidget(col), QWidget(col)
        for w in (self.above, self.below):
            box = QVBoxLayout(w)
            box.setContentsMargins(0, 0, 0, 0)
            box.setSpacing(lay.spacing())
        box = self.above.layout()
        for stretch, item in items:
            if item.layout() is srow:
                lay.addWidget(self.above)
                lay.addLayout(srow)
                box = self.below.layout()
            elif item.widget() is not None:
                box.addWidget(item.widget(), stretch, item.alignment())
            elif item.layout() is not None:
                box.addLayout(item.layout(), stretch)
            else:
                box.addItem(item)
                box.setStretch(box.count() - 1, stretch)
        lay.addWidget(self.below, 1)
        self.finder = FindPanel(self.ctx, self.search, col, flatpaks=lambda: getattr(self, "_fp_apps", None) or [])
        lay.addWidget(self.finder, 1)
        self.finder.active.connect(self._searching)

    def _searching(self, on):
        self.above.setVisible(not on)
        self.below.setVisible(not on)
        self.search.setMaximumWidth(16777215 if on else 820)
        self.search.set_hint(_("↑ ↓ to choose · Enter to open it · Esc to go back") if on else None)

    def clear_search(self):
        """Back to the start: the search empties and keeps the keyboard (the place “What do you want to do?”
        chosen again while it is open: MainWindow.go_place)."""
        self.search.clear()
        self.search.setFocus(Qt.FocusReason.ShortcutFocusReason)

    # ------------------------------------------------ the cards: five in a row, or three in a narrow window
    def _place_cards(self, cols):
        cards = list(self.cards.values())
        for c in cards:
            self.grid.removeWidget(c)
        for i, c in enumerate(cards):
            self.grid.addWidget(c, i // cols, i % cols)
        for c in range(5):
            self.grid.setColumnStretch(c, 1 if c < cols else 0)
        self._cols = cols

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        room = self.width() - 44
        need = 5 * 150 + 4 * 12
        cols = 5 if room >= need else 3
        if cols != self._cols:
            self._place_cards(cols)

    # ------------------------------------------------ the language of the computer
    def _lang_name(self, code):
        from PySide6.QtCore import QLocale
        name = QLocale(code).nativeLanguageName() or code
        return name[:1].upper() + name[1:]

    def _lang_checked(self, code, err):
        self._lang_code = code if not err else None
        self._lang_refresh()

    def _lang_refresh(self):
        code = self._lang_code
        if not code:
            self.lang_note.hide()
            return
        name = self._lang_name(code)
        queued = any(a.target == code for a in self.ctx.queue.of("locale-add"))
        if queued:
            self.lang_text.setText(_("{language} is prepared: press “Do it now…” to install the translations of your "
                                     "programs.").format(language=name))
            self.lang_btn.hide()
            self.lang_prep.hide()
        else:
            self.lang_text.setText(_("This computer is in {language}, but zypper was never asked for it, so the "
                                     "translations of your programs into {language} are not installed and parts of "
                                     "them show in English.").format(language=name))
            self.lang_btn.setText(_("Add {language}").format(language=name))
            self.lang_btn.setToolTip(_("Prepares {language} in the bar at the bottom. When you press “Do it now…”, "
                                       "zypper installs the translations of your programs.").format(language=name)
                                     + "\n"
                                     + f"zypper -n addlocale -- {code}")
            self.lang_btn.show()
            self.lang_prep.show()
        self.lang_note.show()

    def _routine_tip(self, n=None):
        """The routine's button: everything, with the number of updates when it is known (as Updates says it)."""
        self.run_btn.setText(_("Update everything ({n})…").format(n=QLocale().toString(int(n))) if n
                             else _("Update everything…"))
        self.run_btn.setToolTip(_("Opens a window that says what updating the whole computer will do, step by step, and "
                                  "asks you. Nothing changes until you say yes."))

    def _look_for_new(self):
        """The same as Updates' button, there: the list and the answer are on that page."""
        self.ctx.go("updates")
        self.ctx.pages["updates"].look_for_new()

    def _update_or_look(self, look):
        """The first suggestion: "Update everything (n)…", or, with nothing to update, "Look for new updates"."""
        had = self.run_btn.hasFocus() or self.b_look.hasFocus()
        updates = self.ctx.pages.get("updates")
        self.b_look.setToolTip(getattr(updates, "look_btn", self.b_look).toolTip())
        show, hide = (self.b_look, self.run_btn) if look else (self.run_btn, self.b_look)
        show.setVisible(True)
        if had:
            show.setFocus(Qt.FocusReason.OtherFocusReason)
        hide.setVisible(False)

    def _update_everything(self):
        """The same as Updates' "Update everything…", with everything ticked: the window that says what will happen."""
        self.ctx.go("updates")
        page = self.ctx.pages.get("updates")
        run = getattr(page, "update_everything", None) or getattr(page, "run_routine", None)
        if run is not None:
            run()

    def _add_language(self):
        if self._lang_code:
            self.ctx.queue.add(Action("locale-add", self._lang_code))

    def _move(self, key):
        from .migrate import open_export, open_import
        if key == "export":
            open_export(self.ctx, self)
        else:
            open_import(self.ctx, self)

    def _search_online(self):
        try:
            from .findrepo import FindRepoDialog
        except ImportError:
            return
        # the dialog deletes itself when it closes (WA_DeleteOnClose)
        FindRepoDialog(self.ctx, term=self.search.text().strip(), parent=self).exec()

    # ------------------------------------------------------------ data
    def reload(self):
        run_async(backend.system_info, on_done=self._info)
        run_async(langcheck.missing_system_language, on_done=self._lang_checked)
        # the numbers of updates are the ones of the Updates page (and of its place in the top row): it counts,
        # this page shows them
        updates = self.ctx.pages["updates"]
        if not getattr(self, "_listening", False):
            self._listening = True
            updates.counted.connect(self._counted)
        self._fp_apps = None
        self._web_n = None
        updates.load_updates()
        if flatpak.available():
            run_async(flatpak.installed, on_done=self._flatpak)
        if not host.is_remote():
            self._web_n = len([s for s in websources.load() if s.get("type") != "manual"])
            from .workstrip import enabled_repos
            n = len(set(enabled_repos().values()))  # read from the .repo files: at once, without zypper
            self.cards["sources"].set(ngettext("{n} repository enabled", "{n} repositories enabled", n).format(n=n))
        self._programs_text()
        self._disk()
        self._last_changes()

    def activated(self):
        super().activated()
        self._disk()
        self._last_changes()

    def _info(self, info, err):
        if err:
            return
        self.product.setText(_("{product} · {arch}").format(product=info["product"] or "openSUSE", arch=info["arch"]))
        self.cards["sources"].set(ngettext("{n} repository enabled", "{n} repositories enabled",
                                           info["repos_enabled"]).format(n=info["repos_enabled"]))
        self._restart = info["needs_reboot"]
        self._computer_text()

    def _computer_text(self):
        parts = [_("Restart needed") if getattr(self, "_restart", False) else _("No restart needed")]
        disk = getattr(self, "_disk_pc", None)
        if disk:
            parts.append(_("{path} {pct}% full").format(path=disk[0], pct=disk[1]))
        self.cards["computer"].set(" · ".join(parts), RED if getattr(self, "_restart", False) else None)

    def _disk(self):
        """The fuller of / and /home: over 85 % full, a suggestion to give room back."""
        import shutil
        worst = None
        if not host.is_remote():
            for path in ("/", "/home"):
                try:
                    u = shutil.disk_usage(path)
                except OSError:
                    continue
                pc = round(100 * u.used / u.total) if u.total else 0
                if worst is None or pc > worst[1]:
                    worst = (path, pc)
        self._disk_pc = worst
        if worst and worst[1] >= 85:
            self.b_disk.setText(_("Give room back on the disk ({pct}%)…").format(pct=worst[1]))
            self.b_disk.show()
        else:
            self.b_disk.hide()
        self._computer_text()

    def _programs_text(self):
        parts = []
        pkgs = getattr(self.ctx, "_pkgs", None)
        if pkgs:
            parts.append(ngettext("{n} package", "{n} packages", len(pkgs)).format(n=QLocale().toString(len(pkgs))))
        if self._fp_apps is not None:
            parts.append(ngettext("{n} Flatpak app", "{n} Flatpak apps", len(self._fp_apps))
                         .format(n=len(self._fp_apps)))
        if self._web_n:
            parts.append(ngettext("{n} from the web", "{n} from the web", self._web_n).format(n=self._web_n))
        self.cards["programs"].set(" · ".join(parts) or _("Installed programs and packages"))

    def _flatpak(self, apps, err):
        if err or apps is None:
            return
        self._fp_apps = apps
        self._programs_text()

    def _counted(self, c):
        """What the Updates page found: the same total as its list and its place in the top row."""
        if c.get("busy"):
            return  # the total shows once every part has answered
        n = c.get("total", 0)
        self._routine_tip(self._everything_count(c))
        self._update_or_look(not n and not c.get("errors"))
        if c.get("errors") and not n:
            self.cards["updates"].set("; ".join(str(v) for v in c["errors"].values())[:80], ORANGE)
            return
        self.cards["updates"].set(ngettext("{n} to update", "{n} to update", n).format(n=QLocale().toString(n))
                                  if n else _("Up to date"), GREEN if n else None)

    def _everything_count(self, c):
        """What "Update everything" does, as Updates counts it ("run": it changes with the ticks): every row of the
        kinds the routine updates, and the ticked rows of the other kinds (it does them after the routine)."""
        if "run" in c:
            return c["run"]
        page = self.ctx.pages.get("updates")
        try:
            kinds = page.routine_kinds()
            return sum(c.get(k, 0) for k in kinds) + len(page.extra_rows())
        except (AttributeError, TypeError):
            return c.get("total", 0)

    # ------------------------------------------------ the last changes
    def _last_changes(self):
        from .. import operations
        from .operations import names_text, when_text
        try:
            ops = operations.load_all()[:3]
        except Exception:  # an unreadable folder: no card
            ops = []
        while self.last_rows.count():
            item = self.last_rows.takeAt(0)
            lay = item.layout()
            if lay is not None:
                while lay.count():
                    w = lay.takeAt(0).widget()
                    if w:
                        w.deleteLater()
            elif item.widget():
                item.widget().deleteLater()
        self._undo_links = {}
        self.last.setVisible(bool(ops))
        hist = self.cards["history"]
        hist.set(_("Last change {when}").format(when=when_text(ops[0]["time"])) if ops else _("No changes yet"))
        for op in ops:
            row = QHBoxLayout()
            row.setSpacing(14)
            w1 = muted(when_text(op["time"]), self.last)
            w1.setWordWrap(False)
            w1.setMinimumWidth(130)
            row.addWidget(w1)
            names = [it[0] for key in ("changed", "installed", "removed") for it in op.get(key) or []]
            text = self._what(op) + (" · " + names_text(names) if names else "")
            w2 = QLabel(text, self.last)
            w2.setTextFormat(Qt.TextFormat.PlainText)
            w2.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            w2.setToolTip(text)
            row.addWidget(w2, 1)
            if op.get("undone_by"):
                row.addWidget(muted(_("undone"), self.last))
            else:
                u = _link_label(_("Undo…"), self.last)
                # for a screen reader, which change: the three links say the same
                u.setAccessibleName(_("Undo the change of {when}: {what}").format(when=when_text(op["time"]),
                                                                                   what=self._what(op)))
                u.setToolTip(_("Undo the change of {when}, after a question.").format(when=when_text(op["time"])))
                self._undo_links[op.get("id")] = u  # (the slot does not hold its own label)
                u.linkActivated.connect(lambda _k, o=op: self._undo(o, self._undo_links.get(o.get("id"))))
                row.addWidget(u)
            self.last_rows.addLayout(row)

    @staticmethod
    def _what(op):
        n_up, n_in, n_rm = (len(op.get(k) or []) for k in ("changed", "installed", "removed"))
        parts = []
        if n_up:
            parts.append(ngettext("{n} updated", "{n} updated", n_up).format(n=n_up))
        if n_in:
            parts.append(ngettext("{n} installed", "{n} installed", n_in).format(n=n_in))
        if n_rm:
            parts.append(ngettext("{n} removed", "{n} removed", n_rm).format(n=n_rm))
        return ", ".join(parts) or op.get("title", "")

    def _undo(self, op, busy=None):
        from .operations import undo
        undo(self.ctx, op, self, busy=busy)

    def _add_repo(self):
        self.ctx.go("repos")
        add = getattr(self.ctx.pages.get("repos"), "add_repo", None)
        if add is not None:
            add()
