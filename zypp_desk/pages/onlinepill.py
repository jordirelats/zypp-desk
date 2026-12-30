# SPDX-License-Identifier: GPL-3.0-or-later
"""The pill “On the internet” of Programs and Sources: the search on line (findrepo.py) in the page itself, in the place
of its list and its card. Another pill, or Esc, brings them back as they were."""

from PySide6.QtCore import QObject, Qt
from PySide6.QtGui import QIcon, QPainter
from PySide6.QtWidgets import QStackedWidget, QToolButton

from ..i18n import _
from ..question import enter_presses


class OnlinePill(QObject):
    """page: Programs or Sources. body: the widget of the page that the search takes the place of. back(): what the
    page does when the search goes (its own pill is the marked one again)."""

    def __init__(self, page, body, back):
        super().__init__(page)
        from .frame import SECTION_STYLE
        self.page, self.back = page, back
        self.view = None  # FindRepoDialog, made the first time
        self.on = False
        self.stack = QStackedWidget(page)
        self.stack.addWidget(body)
        self.button = b = QToolButton()  # (without a parent until the window puts it in the header)
        b.setText(_("On the internet"))
        b.setIcon(self._pictures())
        b.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        b.setObjectName("filter_online")
        b.setCheckable(True)
        b.setStyleSheet(SECTION_STYLE)
        b.setCursor(Qt.CursorShape.PointingHandCursor)
        b.setToolTip(_("Look for a program on OBS, Fedora COPR, Flathub and the authors' web sites, with how much each "
                       "place can be trusted."))
        b.clicked.connect(lambda _c=False: self.open(page.online_term()))
        enter_presses(b)  # (it only shows)

    @staticmethod
    def _pictures():
        """The globe, white while the pill is the marked one (blue)."""
        from .frame import place_pixmap
        out = QIcon(place_pixmap("internet-services", 16, "internet-web-browser"))
        white = place_pixmap("internet-services", 16, "internet-web-browser")
        p = QPainter(white)
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
        p.fillRect(white.rect(), Qt.GlobalColor.white)
        p.end()
        out.addPixmap(white, QIcon.Mode.Normal, QIcon.State.On)
        out.addPixmap(white, QIcon.Mode.Active, QIcon.State.On)
        return out

    def open(self, term=""):
        """The search in the page; with a name, it looks for it (not again for the one it shows already)."""
        term = (term or "").strip()
        if self.view is None:
            from .findrepo import FindRepoDialog
            self.view = FindRepoDialog(self.page.ctx, parent=self.stack, leave=self.leave)
            self.stack.addWidget(self.view)
        elif not self.on:
            self.view.read_again()  # what there is on the computer may be another now
        self.on = True
        self.button.setChecked(True)
        self.stack.setCurrentWidget(self.view)
        self.view.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)  # Breeze draws a line on top of a dialog
        if term and term != self.view.term.text().strip():
            self.view.term.setText(term)
            self.view.search()
        if self.page.isVisible():
            self.focus()

    def focus(self):
        self.view.term.setFocus(Qt.FocusReason.ShortcutFocusReason)
        self.view.term.selectAll()

    def leave(self):
        """The list and the card of the page again."""
        if not self.on:
            return
        self.on = False
        self.stack.setCurrentIndex(0)
        self.back()
