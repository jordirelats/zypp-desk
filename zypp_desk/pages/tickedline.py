# SPDX-License-Identifier: GPL-3.0-or-later
"""The line over the list of Programs, always in the same place and with the same height, so that the list never jumps:

- nothing ticked: a blue line that says what the boxes are for ("To install several, tick their boxes");
- something ticked: a green one with one button, which does it at once after one question ("Install the 3 ticked…"), and
  "More" with the rest (prepare it in the bar at the bottom, lock them, tick every row, untick them all);
- what you ticked is done and what is left is for the opposite: how many are ticked, and everything in "More".

TickedLine only shows what the page says (hint(), ticked(), rest(), off()); on_action(key) is called with the key of what was
pressed."""

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QTextDocument
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QMenu, QPushButton, QSizePolicy

from ..i18n import _
from ..ui import button, icon, tool

HEIGHT = 42
LOOKS = {"hint": ("61, 174, 233", 0.13, 0.5), "ticked": ("39, 174, 96", 0.13, 0.5)}


class _Fitted(QLabel):
    """The longest of its texts that fits its width (the window can be narrow, and some languages are long)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.texts = [""]
        self.setTextFormat(Qt.TextFormat.RichText)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

    def set_texts(self, texts):
        if texts != self.texts:
            self.texts = list(texts)
            self.setToolTip(self.texts[0])
            self._fit()

    def _wide(self, text):
        doc = QTextDocument()
        doc.setDefaultFont(self.font())
        doc.setDocumentMargin(0)
        doc.setHtml(text)
        return int(doc.idealWidth()) + 2

    def _fit(self):
        room = self.width()
        best = next((t for t in self.texts if self._wide(t) <= room), self.texts[-1])
        if best != self.text():
            self.setText(best)

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        self._fit()


class _WideButton(QPushButton):
    """A button that takes the room there is: its longest text that fits, and its icon only when there is room for it."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.texts, self.icon_names = [""], ()
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)

    def set_texts(self, texts, *icon_names):
        self.texts, self.icon_names = list(texts), icon_names
        self._fit()

    def minimumSizeHint(self):
        return QSize(60, super().minimumSizeHint().height())

    def _fit(self):
        room = self.width() - 38  # (its padding: style.py)
        fm = self.fontMetrics()
        need = [fm.horizontalAdvance(t.replace("&&", "&")) for t in self.texts]
        best = next((i for i, w in enumerate(need) if w <= room), len(need) - 1)
        if self.text() != self.texts[best]:
            self.setText(self.texts[best])
        with_icon = bool(self.icon_names) and need[best] + self.iconSize().width() + 8 <= room
        self.setIcon(icon(*self.icon_names) if with_icon else icon())

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        self._fit()


class TickedLine(QFrame):
    def __init__(self, on_action, parent=None):
        super().__init__(parent)
        self.setObjectName("tickedline")
        self.setFixedHeight(HEIGHT)
        self._on_action = on_action
        self.main_key, self.more, self.look = None, [], None
        self.label = _Fitted(self)
        self.all_btn = tool(_("Mark all"), "edit-select-all", lambda: self._on_action("all"))
        self.all_btn.setObjectName("mark_all")
        self.all_btn.setToolTip(_("Tick every row that can be ticked, to do the same with all of them. Nothing changes "
                                  "until you choose what to do with them."))
        self.main = _WideButton(self)
        self.main.setAutoDefault(False)
        self.main.clicked.connect(lambda: self.main_key and self._on_action(self.main_key))
        self.more_btn = button(_("More"), "application-menu")
        self.more_btn.setObjectName("mark_more")
        self.more_btn.setAutoDefault(False)
        self.more_btn.setToolTip(_("Other things to do with the ticked ones"))
        menu = QMenu(self.more_btn)
        menu.setToolTipsVisible(True)
        menu.aboutToShow.connect(self._fill_menu)
        self.more_btn.setMenu(menu)
        h = QHBoxLayout(self)
        h.setContentsMargins(10, 4, 5, 4)
        h.setSpacing(6)
        h.addWidget(self.label, 1)
        h.addWidget(self.all_btn)
        h.addWidget(self.main, 1)
        h.addWidget(self.more_btn)
        self.off()

    def _set_look(self, look):
        if look == self.look:
            return
        self.look = look
        color, fill, edge = LOOKS[look]
        self.setStyleSheet(f"QFrame#tickedline {{ background: rgba({color}, {fill}); border: 1px solid "
                           f"rgba({color}, {edge}); border-radius: 8px; }}")

    def _show(self, *shown):
        for w in (self.label, self.all_btn, self.main, self.more_btn):
            w.setVisible(w in shown)
        self.setVisible(bool(shown))

    # ------------------------------------------------------------ what it shows
    def off(self):
        """Nothing can be ticked here."""
        self.main_key, self.more = None, []
        self._show()

    def hint(self, texts, everything=False):
        """Nothing is ticked yet: what the boxes are for (texts: from the longest to the shortest, with <b>).
        everything: with the button that ticks every row (the lists that are made to be cleaned)."""
        had = self.main.hasFocus() or self.more_btn.hasFocus()
        self.main_key, self.more = None, []
        self._set_look("hint")
        self.label.set_texts(texts)
        self._show(self.label, *([self.all_btn] if everything else []))
        return had  # the keyboard was on a button that is gone: the page takes it to the list

    def ticked(self, key, texts, icon_name, green, tip, more, enabled=True):
        """Something is ticked: the button (key, its texts from the longest to the shortest) and "More" (more: (key,
        text, icon, tooltip), None for a line between them)."""
        self.main_key, self.more = key, list(more)
        self._set_look("ticked")
        self.main.setObjectName(f"mark_{key}")
        self.main.set_texts(texts, icon_name)
        self.main.setToolTip(tip)
        self.main.setEnabled(enabled)
        if bool(self.main.property("primary")) != bool(green):
            self.main.setProperty("primary", bool(green))
            self.main.style().unpolish(self.main)
            self.main.style().polish(self.main)
        self._show(self.main, self.more_btn)
        self._fit_more()

    def rest(self, text, more):
        """Still something ticked, but nothing to press by itself: how many, and "More". Whether the main button had the
        keyboard."""
        had = self.main.hasFocus()
        self.main_key, self.more = None, list(more)
        self._set_look("ticked")
        self.label.set_texts([text])
        self._show(self.label, self.more_btn)
        self._fit_more()
        return had

    def _fit_more(self):
        """"More" with its word, or only its icon when the line is narrow."""
        word = _("More")
        narrow = self.width() < 340
        self.more_btn.setText("" if narrow else word)
        self.more_btn.setAccessibleName(word)

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        self._fit_more()

    def _fill_menu(self):
        """The entries are made when it opens (what they say follows the ticks)."""
        menu = self.more_btn.menu()
        menu.clear()
        for it in self.more:
            if it is None:
                menu.addSeparator()
                continue
            key, text, icon_name, tip = it
            a = menu.addAction(icon(icon_name), text)
            a.setToolTip(tip)
            a.setObjectName(f"mark_{key}")
            a.triggered.connect(lambda _c=False, k=key: self._on_action(k))
