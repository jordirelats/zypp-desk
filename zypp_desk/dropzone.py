# SPDX-License-Identifier: GPL-3.0-or-later
"""A file dragged from the file manager and dropped on the window: it opens as with a double click on it. While it is
over the window, a sheet says so. Dropping never installs anything: the window of the file asks."""

import os

from PySide6.QtCore import QEvent, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QPainter, QPalette, QPen
from PySide6.QtWidgets import QApplication, QWidget

from .i18n import _, ngettext
from .style import GREEN_FILL
from .ui import icon

KINDS = (".rpm", ".zdesk")


def files_in(mime):
    """The files of this computer that Zypp Desk opens, among what is dragged."""
    out = []
    for url in (mime.urls() if mime is not None and mime.hasUrls() else []):
        path = url.toLocalFile() if url.isLocalFile() else ""
        if path.lower().endswith(KINDS) and path not in out:
            out.append(path)
    return out


class DropZone(QWidget):
    """The sheet over the whole window while a file is dragged over it."""

    def __init__(self, win, opens):
        super().__init__(win)
        self.win, self.opens, self.files = win, opens, []
        self.setAcceptDrops(True)
        self.hide()
        win.setAcceptDrops(True)
        win.installEventFilter(self)

    def _asked(self, ev):
        """A file enters: the sheet shows when it is one that opens here, and no question is open."""
        files = files_in(ev.mimeData())
        if not files or QApplication.activeModalWidget() is not None:
            return False
        self.files = files
        self.setGeometry(self.win.rect())
        self.show()
        self.raise_()
        self.update()
        ev.setDropAction(Qt.DropAction.CopyAction)
        ev.accept()
        return True

    def eventFilter(self, obj, ev):
        if obj is self.win:
            if ev.type() == QEvent.Type.DragEnter:
                return self._asked(ev)
            if ev.type() == QEvent.Type.Resize and self.isVisible():
                self.setGeometry(self.win.rect())
            if ev.type() == QEvent.Type.Drop:  # (dropped before the sheet was under the mouse)
                self.dropEvent(ev)
                return True
        return False

    def dragEnterEvent(self, ev):
        if not self._asked(ev):
            ev.ignore()

    def dragMoveEvent(self, ev):
        ev.setDropAction(Qt.DropAction.CopyAction)  # the file stays where it is
        ev.accept()

    def dragLeaveEvent(self, _ev):
        self.hide()

    def dropEvent(self, ev):
        self.hide()
        files = files_in(ev.mimeData())
        if not files or QApplication.activeModalWidget() is not None:
            ev.ignore()
            return
        ev.setDropAction(Qt.DropAction.CopyAction)
        ev.accept()
        # once the drag has ended: the window that opens would keep the file manager waiting
        QTimer.singleShot(0, self.win, lambda: self.opens(files))

    def paintEvent(self, _ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        back = QColor(self.palette().color(QPalette.ColorRole.Window))
        back.setAlpha(238)
        p.fillRect(self.rect(), back)
        r = QRectF(self.rect()).adjusted(18, 18, -18, -18)
        green = QColor(GREEN_FILL)
        tint = QColor(green)
        tint.setAlpha(28)
        p.setBrush(tint)
        p.setPen(QPen(green, 3, Qt.PenStyle.DashLine))
        p.drawRoundedRect(r, 14, 14)
        mid = self.rect().center()
        icon("package-x-generic", "application-x-rpm").paint(p, mid.x() - 32, mid.y() - 84, 64, 64)
        p.setPen(self.palette().color(QPalette.ColorRole.WindowText))
        f = self.font()
        big = self.font()
        big.setBold(True)
        big.setPointSizeF(f.pointSizeF() * 1.5)
        wide = int(r.width()) - 40
        left = int(r.x()) + 20
        p.setFont(big)
        h = p.fontMetrics().height()
        n = len(self.files)
        p.drawText(left, mid.y() - 4, wide, h + 4, Qt.AlignmentFlag.AlignHCenter,
                   ngettext("Drop it to open it", "Drop them to open them", n))
        p.setFont(f)
        name = os.path.basename(self.files[0]) if n == 1 else ngettext("{n} file", "{n} files", n).format(n=n)
        # (the name comes from outside: drawText never reads it as rich text)
        p.drawText(left, mid.y() + h + 8, wide, p.fontMetrics().height() + 4, Qt.AlignmentFlag.AlignHCenter,
                   p.fontMetrics().elidedText(name, Qt.TextElideMode.ElideMiddle, wide))
        p.drawText(left, mid.y() + h + 14 + p.fontMetrics().height(), wide, p.fontMetrics().height() + 4,
                   Qt.AlignmentFlag.AlignHCenter, _("Nothing is installed: first you see what it is."))
        p.end()
