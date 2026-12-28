# SPDX-License-Identifier: GPL-3.0-or-later
"""The administrator is open (adminsession.py): impossible to miss, all the time it lasts. A red band from side to side
under the row at the top, with the button that closes it, and a red frame round the whole window. The title of the
window says it too (MainWindow.setWindowTitle), and so does every question that changes the computer
(question.password_row)."""

from PySide6.QtCore import QEvent, QPoint, QRect, Qt, QTimer
from PySide6.QtGui import QColor, QIcon, QPainter
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QWidget

from .. import adminsession
from ..i18n import _, ngettext
from ..style import ROOT_RED
from ..ui import ElidedLabel, icon, white_pixmap

FRAME = 5  # pixels of the red frame
COVER_MS = 600  # after closing it: longer than a double click
ON_WHITE = "#a5281b"
BUTTON = (f"QPushButton {{ background: white; color: {ON_WHITE}; border: 1px solid white; border-radius: 6px;"
          " padding: 4px 12px; font-weight: bold; }"
          "QPushButton:hover { background: #fdeceb; }"
          "QPushButton:focus { border: 2px solid #31363b; padding: 3px 11px; }"
          "QPushButton:disabled { background: rgba(255,255,255,0.35); color: white; border-color: transparent; }")


class AdminBand(QFrame):
    def __init__(self, win, parent=None):
        super().__init__(parent)
        self.win = win
        self.setObjectName("rootband")
        self.setStyleSheet(f"QFrame#rootband {{ background: {ROOT_RED}; }} QFrame#rootband QLabel {{ color: white; }}")
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        h = QHBoxLayout(self)
        h.setContentsMargins(14, 7, 12, 7)
        h.setSpacing(10)
        pic = QLabel(self)
        pic.setPixmap(white_pixmap(icon("object-unlocked", "unlock"), 22))
        h.addWidget(pic)
        self.title = QLabel(_("ROOT MODE"), self)
        self.title.setTextFormat(Qt.TextFormat.PlainText)
        f = self.title.font()
        f.setBold(True)
        f.setPointSizeF(f.pointSizeF() * 1.15)
        self.title.setFont(f)
        h.addWidget(self.title)
        self.words = ElidedLabel("", self)
        h.addWidget(self.words, 1)
        self.button = QPushButton(_("Close root mode"), self)
        # of the colour of its words: the button is white in every theme, and the icon of a dark theme too
        lock = icon("object-locked", "lock")
        pic = QIcon(white_pixmap(lock, 16, ON_WHITE))
        pic.addPixmap(white_pixmap(lock, 16), QIcon.Mode.Disabled)
        self.button.setIcon(pic)
        self.button.setStyleSheet(BUTTON)
        self.button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.button.clicked.connect(self._close)
        h.addWidget(self.button)
        self._said = ["", ""]  # what the band says: all of it, and what is left in a narrow window
        self.edge = Edge(win)
        # while something runs it cannot be closed; a job of several runs starts and ends without telling
        self._watch = QTimer(self)
        self._watch.setInterval(1000)
        self._watch.timeout.connect(self.look)
        self.setVisible(False)

    def _close(self):
        """The band goes and everything under it moves up: the second click of a double click would press what comes to
        be there ("Hide the terminal"). For a moment nothing can be pressed at that place."""
        cover = QWidget(self.win)
        cover.setGeometry(QRect(self.button.mapTo(self.win, QPoint(0, 0)), self.button.size()))
        cover.show()
        cover.raise_()
        QTimer.singleShot(COVER_MS, cover, cover.deleteLater)
        self.win.close_admin()

    def refresh(self):
        on = adminsession.is_open()
        if on:
            pc = adminsession.STATE.computer
            words = [_("Zypp Desk changes {computer} without asking for the password").format(computer=pc) if pc
                     else _("Zypp Desk changes the computer without asking for the password"),
                     adminsession.since_words()]
            if adminsession.STATE.mode == "idle":
                n = adminsession.IDLE_S // 60
                words.append(ngettext("closes after {n} minute without changes",
                                      "closes after {n} minutes without changes", n).format(n=n))
            self._said = [" · ".join(words), " · ".join(words[1:])]
            self._fit()
            self.button.setAccessibleDescription(" · ".join(words))  # a screen reader says them with the button
            self.look()
        if on != self.isVisibleTo(self.parentWidget()):
            if not on:
                self._let_go()
            self.setVisible(on)
            self.edge.show_round(on)
            (self._watch.start if on else self._watch.stop)()

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        QTimer.singleShot(0, self, self._fit)  # once the words have their new width

    def _fit(self):
        """In a narrow window, since when and how many commands: the title and the frame already say the rest."""
        whole, short = self._said
        room = self.words.width() >= self.words.fontMetrics().horizontalAdvance(whole)
        self.words.set_full_text(whole if room else short)
        self.words.setToolTip(whole)

    def look(self):
        """Whether it can be closed now."""
        busy = self.win.working()
        if busy:
            self._let_go()
        self.button.setEnabled(not busy)
        self.button.setToolTip(_("It can be closed when what is running ends.") if busy else
                               _("From then on, the next change asks for the password again. Nothing else changes."))

    def _let_go(self):
        """Before the button goes, or cannot be pressed: the keyboard to the window itself, where Space does nothing.
        Qt would take it to the next control, and a second Space would press that one."""
        if self.button.hasFocus():
            self.win.setFocus()


class Edge(QWidget):
    """The red frame, over everything at the edges of the window; the mouse goes through it."""

    def __init__(self, win):
        super().__init__(win)
        self.win = win
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.hide()
        win.installEventFilter(self)

    def show_round(self, on):
        lay = self.win.centralWidget().layout()
        px = FRAME if on else 0
        lay.setContentsMargins(px, px, px, px)
        self.setVisible(on)
        self._place()

    def _place(self):
        self.setGeometry(self.win.rect())
        self.raise_()

    def eventFilter(self, _obj, ev):
        if ev.type() == QEvent.Type.Resize and not self.isHidden():  # also while the window is not on screen
            self._place()
        return False

    def paintEvent(self, _ev):
        p = QPainter(self)
        w, h, px = self.width(), self.height(), FRAME
        for r in (QRect(0, 0, w, px), QRect(0, h - px, w, px), QRect(0, 0, px, h), QRect(w - px, 0, px, h)):
            p.fillRect(r, QColor(ROOT_RED))
        p.end()
