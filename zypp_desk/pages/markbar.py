# SPDX-License-Identifier: GPL-3.0-or-later
"""Marking several programs or packages and doing the same with all of them at once (installing several in one
go, for example).

MarkBar is the band under a list that appears when something is ticked: how many, what they are, and buttons.
paint_check draws the same box the Updates list uses, for lists that paint their own rows.

Also the small pieces the button rules (botons/NORMES.md) use on several pages: prepares_line, the grey line under
the buttons that only prepare a change (2.0: they are not green and have no label in front); queue_label, what
was the "To the queue:" in front of them, now an empty label that never shows; flash_queued, "Prepared ✓" on such a
button for a moment (rule 6); amp, a name made safe for a button label.
"""

from PySide6.QtCore import QPointF, QRect, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QPen
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QVBoxLayout

from ..i18n import _
from ..style import ICON_GREEN
from ..ui import FlowLayout, button, muted


def amp(text):
    """A name inside a button label: '&' would underline the next letter (a mnemonic) instead of showing."""
    return (text or "").replace("&", "&&")


def PREPARES_TEXT():
    return _("Each button prepares the change in the bar at the bottom; nothing changes until you confirm it.")


def prepares_line(parent=None):
    """The grey line under a group of buttons that only prepare a change (once per group): what they do."""
    lbl = muted(PREPARES_TEXT(), parent)
    lbl.setObjectName("prep_line")
    return lbl


class _NoLabel(QLabel):
    """A label that never shows, whatever its page does with it (setVisible, show, a layout)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        super().setVisible(False)

    def setVisible(self, visible):
        super().setVisible(False)


def queue_label(parent=None):
    """What was "To the queue:" in front of the buttons that only prepare a change. 2.0 has no label there (the
    grey line under the buttons says it: prepares_line), so this is an empty label that never shows: a page that
    still puts it in a row of buttons changes nothing."""
    lbl = _NoLabel(parent)
    lbl.setObjectName("toqueue")
    return lbl


def flash_queued(btn, restore=None, ms=1400):
    """The button says for a moment that its change is prepared, then shows its label again (restore() computes
    it again: the selection may have changed meanwhile)."""
    text = btn.text()
    btn.setText(_("Prepared ✓"))
    btn.setEnabled(False)
    btn.setProperty("flashing", True)

    def back():
        btn.setProperty("flashing", False)
        if restore:
            restore()
        else:
            btn.setText(text)
            btn.setEnabled(True)
    QTimer.singleShot(ms, btn, back)


def is_checked(value):
    """A check state as PySide hands it back (the enum, or its number)."""
    return getattr(value, "value", value) == Qt.CheckState.Checked.value


def check_rect(r, left=10):
    """Where the box of a row goes: on the left, in the middle of the row."""
    return QRect(r.left() + left, r.center().y() - 8, 16, 16)


def paint_check(p, rect, on, palette, some=False):
    """A green box with a tick, or an empty one (as in Updates). some: a green box with a dash, for a box that
    stands for several rows when only some of them are ticked."""
    cr = QRectF(rect)
    p.save()
    p.setRenderHint(p.RenderHint.Antialiasing)
    if on or some:
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(ICON_GREEN))
        p.drawRoundedRect(cr, 4, 4)
        pen = QPen(QColor("white"), 2)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        if on:
            p.drawPolyline([QPointF(cr.left() + 4, cr.center().y()), QPointF(cr.left() + 7, cr.bottom() - 4),
                            QPointF(cr.right() - 3.5, cr.top() + 4.5)])
        else:
            p.drawLine(QPointF(cr.left() + 4, cr.center().y()), QPointF(cr.right() - 4, cr.center().y()))
    else:
        p.setPen(QPen(palette.placeholderText().color(), 1.4))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(cr.adjusted(0.7, 0.7, -0.7, -0.7), 4, 4)
    p.restore()


class MarkBar(QFrame):
    """'3 marked · 2 to install, 1 you have' and buttons. set_state(count, detail, actions): actions is a list of
    (key, text, enabled, primary) or (key, text, enabled, primary, tooltip); clicking calls on_action(key).
    Hidden while nothing is marked. to_queue=True: the buttons only prepare a change, and the grey line under them
    says so (they are then never green, rule 2)."""

    def __init__(self, on_action, on_clear, parent=None, to_queue=False):
        super().__init__(parent)
        self.setObjectName("markbar")
        self.setStyleSheet("QFrame#markbar { background: rgba(39, 174, 96, 0.10); border: 1px solid "
                           "rgba(39, 174, 96, 0.35); border-radius: 10px; }")
        self._on_action = on_action
        v = QVBoxLayout(self)
        v.setContentsMargins(12, 8, 12, 9)
        v.setSpacing(6)
        top = QHBoxLayout()
        self.count = QLabel(self)
        f = self.count.font()
        f.setBold(True)
        self.count.setFont(f)
        self.detail = QLabel(self)
        self.detail.setTextFormat(Qt.TextFormat.PlainText)
        self.detail.setStyleSheet("color: palette(placeholder-text);")
        top.addWidget(self.count)
        top.addWidget(self.detail, 1)
        v.addLayout(top)
        self.row = FlowLayout(spacing=6, right=True)  # on two lines when they do not fit: never cut
        self.clear_btn = button(_("Untick all"), "edit-clear", on_clear)
        self.clear_btn.setToolTip(_("Untick every row. What is prepared stays as it is."))
        self.row.addWidget(self.clear_btn)
        v.addLayout(self.row)
        # the buttons only prepare a change: the grey line under them says so (2.0: no label in front of them)
        self.to_queue = prepares_line(self) if to_queue else None
        if self.to_queue:
            v.addWidget(self.to_queue)
        self._buttons = []
        self.setVisible(False)

    def set_state(self, count, count_text, detail, actions):
        self.setVisible(count > 0)
        if not count:
            return
        self.count.setText(count_text)
        self.detail.setText(detail)
        for b in self._buttons:
            self.row.removeWidget(b)
            b.deleteLater()
        self._buttons = []
        for key, text, enabled, primary, *tip in actions:
            b = button(text, None, lambda _c=False, k=key: self._on_action(k),
                       primary=primary and not self.to_queue)
            b.setObjectName(f"mark_{key}")
            b.setEnabled(enabled)
            b.setAutoDefault(False)
            if tip and tip[0]:
                b.setToolTip(tip[0])
            self.row.addWidget(b)
            self._buttons.append(b)
        if self.to_queue:
            self.to_queue.setVisible(bool(self._buttons))
