# SPDX-License-Identifier: GPL-3.0-or-later
"""The window opens as you left it: its size (or maximised) and, on each page, the line between the list and the card.
Not its place on the screen: under Wayland an application neither knows it nor can choose it."""

from PySide6.QtCore import QEvent, QObject, Qt, QTimer
from PySide6.QtGui import QGuiApplication

from .ui import RoomSplitter

LEAST, MOST = 0.05, 0.95  # a part of a split outside this was no choice of anybody's


def _whole(n):
    return isinstance(n, int) and not isinstance(n, bool) and n > 0


class Keeper(QObject):
    """Puts back what was kept, and keeps it when the window closes (keep())."""

    def __init__(self, win):
        super().__init__(win)
        self.win = win
        self.parts = {}  # the splits moved in this window: name → the part of the first side, from 0 to 1
        self.waiting = {}  # the splits still to be put back: they have no width until they show
        self.names = {}
        self._size_back()
        kept = win.settings.get("window_splits") or {}
        for key, page in win.pages.items():
            for i, split in enumerate(page.findChildren(RoomSplitter)):
                name = key if not i else f"{key}.{i}"
                self.names[split] = name
                split.splitterMoved.connect(lambda _p, _i, s=split: self._moved(s))
                part = kept.get(name)
                if isinstance(part, float) and LEAST < part < MOST:
                    self.waiting[split] = part
                    split.installEventFilter(self)

    def _size_back(self):
        kept = self.win.settings.get("window_size") or {}
        w, h = kept.get("w"), kept.get("h")
        if _whole(w) and _whole(h):
            screen = QGuiApplication.primaryScreen()
            if screen is not None:  # a smaller screen than last time
                room = screen.availableGeometry()
                w, h = min(w, room.width()), min(h, room.height())
            self.win.resize(w, h)
        if kept.get("max") is True:
            self.win.setWindowState(self.win.windowState() | Qt.WindowState.WindowMaximized)

    def eventFilter(self, split, ev):
        if ev.type() == QEvent.Type.Show and split in self.waiting:
            QTimer.singleShot(0, split, lambda: self._split_back(split))
        return False

    def _split_back(self, split):
        part = self.waiting.pop(split, None)
        split.removeEventFilter(self)
        sizes = split.sizes()
        if part is None or len(sizes) != 2 or sum(sizes) <= 0:
            return
        self._own_width_no_more(split)
        first = round(sum(sizes) * part)
        split.setSizes([first, sum(sizes) - first])

    @staticmethod
    def _own_width_no_more(split):
        """Some pages choose the width of the card until the line is moved: it has been moved, another day."""
        w = split.parentWidget()
        while w is not None and not hasattr(w, "_split_moved"):
            w = w.parentWidget()
        if w is not None:
            w._split_moved = True

    def _moved(self, split):
        self.waiting.pop(split, None)
        sizes = split.sizes()
        if len(sizes) == 2 and min(sizes) > 0:
            self.parts[self.names[split]] = round(sizes[0] / sum(sizes), 4)

    def keep(self):
        """The window closes."""
        s, win = self.win.settings, self.win
        size = win.normalGeometry().size()  # (the one it has when it is not maximised)
        if size.width() <= 0 or size.height() <= 0:
            size = win.size()
        now = {"w": size.width(), "h": size.height(), "max": win.isMaximized()}
        splits = {**(s.get("window_splits") or {}), **self.parts}
        if now != s.get("window_size") or splits != s.get("window_splits"):
            s["window_size"], s["window_splits"] = now, splits
            s.save()
