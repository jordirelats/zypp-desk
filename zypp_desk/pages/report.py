# SPDX-License-Identifier: GPL-3.0-or-later
"""The window that writes a report of a problem for the authors of Zypp Desk (what it says: ../report.py).

The person says what happened; the rest is already written, each part with its box to leave it out, and the lines of the
terminal can be read before. "Continue on GitHub…" opens the browser with the text in it, and "Send it by e-mail…" a new
message in the mail program, for who has no account there (with no address for reports, "Copy the text"). The window itself
sends nothing.
"""

import re
import time

from PySide6.QtCore import QEvent, Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QApplication, QCheckBox, QFrame, QLabel, QPlainTextEdit, QStyle, QVBoxLayout

from .. import question as Q
from .. import report
from ..i18n import _, ngettext, pgettext
from ..ui import announce, discard, mono


def _breakable(lines):
    """The lines, with places to break the words without end (zypper's row of dots): they are not seen, and the text
    that is sent has none."""
    return "\n".join(re.sub(r"\S{40}(?=\S)", "\\g<0>\u200b", x) for x in lines)


class _Part(QVBoxLayout):
    """One thing that Zypp Desk adds: its box with the name, what it says and, when they are many, its lines."""

    def __init__(self, title, detail, lines=(), show="", hide=""):
        super().__init__()
        self.setSpacing(1)
        self.box = QCheckBox(title)
        f = self.box.font()
        f.setBold(True)
        self.box.setFont(f)
        self.box.setChecked(True)
        self.box.setAccessibleDescription(detail)
        self.box.setToolTip(_("Untick it to leave it out of the report."))
        Q.enter_presses(self.box)  # as Space does: the window's own button would close it
        self.addWidget(self.box)
        s = self.box.style()
        inner = QVBoxLayout()
        inner.setSpacing(1)
        inner.setContentsMargins(s.pixelMetric(QStyle.PixelMetric.PM_IndicatorWidth) +
                                 s.pixelMetric(QStyle.PixelMetric.PM_CheckBoxLabelSpacing), 0, 0, 0)
        self.addLayout(inner)
        if detail:
            d = Q.label(detail, small=True, muted=True, selectable=True)
            inner.addWidget(d)
            self.box.toggled.connect(d.setEnabled)
        self.shown = self.more = None
        if lines:
            self.shown = QFrame()
            self.shown.setObjectName("reportlines")
            self.shown.setStyleSheet("QFrame#reportlines { background: rgba(127, 140, 141, 0.12); "
                                     "border-radius: 8px; }")
            v = QVBoxLayout(self.shown)
            v.setContentsMargins(10, 8, 10, 8)
            v.addWidget(Q.label(_breakable(lines), small=True, selectable=True, font=mono()))
            self.shown.setVisible(False)
            self.more = Q._More(show, hide, self.shown)
            self.more.setAccessibleDescription(title)
            inner.addWidget(self.more)
            self.addWidget(self.shown)
            self.box.toggled.connect(self.shown.setEnabled)


class ReportDialog(Q.Question):
    def __init__(self, parent, data, words="", without=()):
        """data: report.gather(); words, without: what was written before and the parts left out, when the window was
        closed without sending it (unsent())."""
        field = QPlainTextEdit()
        field.setPlaceholderText(_("What did you want to do, and what happened?"))
        field.setAccessibleName(field.placeholderText())
        field.setPlainText(words)
        field.setTabChangesFocus(True)
        field.setFixedHeight(field.fontMetrics().lineSpacing() * 4 + 20)
        card = Q._frame("reportcard")
        v = QVBoxLayout(card)
        v.setContentsMargins(14, 11, 14, 12)
        v.setSpacing(9)
        v.addWidget(Q.label(_("Zypp Desk adds this:"), small=True, muted=True))
        parts = {}
        covered = ", ".join(data["covered"])
        for key, args in (
            ("versions", (_("The versions"), data["versions"])),
            ("command", (_("The last command, and how it ended") if data["code"] is not None else _("The last command"),
                         _("{command} · exit code {code}").format(command=data["command"], code=data["code"])
                         if data["code"] is not None else data["command"])),
            ("error", (_("An error inside Zypp Desk"),
                       f"{data['error_time']} · {data['error'][-1].strip()}" if data["error"] else "",
                       data["error"], _("▸ Read it"), _("▾ Hide it"))),
            ("lines", (ngettext("The last line of the terminal", "The last {n} lines of the terminal",
                                len(data["lines"])).format(n=len(data["lines"])), "",
                       data["lines"], _("▸ Read them"), pgettext("report", "▾ Hide them"))),
        ):
            if data[key]:
                parts[key] = _Part(*args)
                parts[key].box.setChecked(key not in without)
                v.addLayout(parts[key])
        if covered:
            v.addWidget(Q.label(_("Covered, so that nobody reads it: {what}.").format(what=covered), small=True,
                                muted=True))
        super().__init__(
            parent, _("Report a problem with Zypp Desk"), icon_name="tools-report-bug",
            lead=_("Say it in your own words. The rest is already written."), items=[field, card],
            extra=[Q.box("info", " ".join((
                _("You send it yourself. By e-mail, only {address} gets it. On GitHub anybody can read it, and you need "
                  "an account.").format(address=report.MAIL) if report.MAIL else
                _("Your browser opens with the report written, and you send it from there. Anybody "
                  "can read it, and you need an account on GitHub."),
                _("What you write yourself is sent as it is: nothing in it is covered."))), _("Zypp Desk sends nothing"))],
            password=False, width=640, queue=True,
            buttons=[("no", _("Close"), False, _("Closes this window. Nothing is sent.")),
                     ("mail", _("Send it by e-mail…"), False,
                      _("Opens a message to {address} in your mail program with the report written. You send it "
                        "there.").format(address=report.MAIL)) if report.MAIL else
                     ("copy", _("Copy the text"), False,
                      _("Copies the whole report, to paste it wherever you want.")),
                     ("yes", _("Continue on GitHub…"), True,
                      _("Opens GitHub in your web browser with the report written. You send it there."))])
        self.data, self.words, self.parts = data, field, parts
        for p in parts.values():
            if p.shown is not None:
                p.shown.installEventFilter(self)
        self.said = self.sent = None
        self._opened = 0  # when something was opened: a double click opens one message, not two
        # neither changes anything in the computer: Enter presses them, as Space does
        Q.enter_presses(*(b for k, b in self.buttons.items() if k != "no"))
        if "copy" in self.buttons:
            b = self.buttons["copy"]
            b.setMinimumWidth(b.sizeHint().width())  # "Copied ✓" is shorter: the buttons do not move
        field.setFocus(Qt.FocusReason.OtherFocusReason)
        end = field.textCursor()
        end.movePosition(end.MoveOperation.End)
        field.setTextCursor(end)
        field.ensureCursorVisible()

    def eventFilter(self, obj, ev):
        if ev.type() in (QEvent.Type.ShowToParent, QEvent.Type.HideToParent):  # lines shown or hidden
            self.refit()
        return super().eventFilter(obj, ev)

    def text(self):
        """The whole report, as it is written now."""
        return report.compose(self.words.toPlainText(), self.data,
                              [k for k, p in self.parts.items() if p.box.isChecked()])

    def say(self, kind, text):
        """A note at the end of the window (one at a time)."""
        if self.said is not None:
            discard(self.said)
        self.said = Q.box(kind, text)
        for lbl in self.said.findChildren(QLabel):  # an address in it can be copied
            lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        lay = self._body.layout()
        lay.insertWidget(lay.count() - 1, self.said)
        self.refit()
        announce(self, text)
        QTimer.singleShot(60, self, lambda: self._scroll.ensureWidgetVisible(self.said))

    def copy(self):
        QApplication.clipboard().setText(self.text())
        b = self.buttons.get("copy")
        if b is None:
            return
        b.setText(_("Copied ✓"))
        QTimer.singleShot(2500, b, lambda: b.setText(_("Copy the text")))

    def unsent(self):
        """(what the person wrote and has not gone anywhere, the parts left out): the next window starts with them."""
        words = self.words.toPlainText()
        return "" if words == self.sent else words, [k for k, p in self.parts.items() if not p.box.isChecked()]

    def _open(self, mail):
        """(whether something opened with the report in it, whether all of it fits). The window stays in any case: a
        program that began may still show nothing, so the report is copied too, and a note says where it goes."""
        url, whole = report.address(report.subject(self.words.toPlainText(), self.data), self.text(), mail=mail)
        self.copy()
        opened = QDesktopServices.openUrl(QUrl.fromEncoded(url.encode("ascii")))
        if opened:
            self.sent = self.words.toPlainText()
            report.forget_error()
        return opened, whole

    def go_on(self):
        """The browser, with the report in it."""
        opened, whole = self._open(False)
        if opened and whole:
            text = _("Send it from your web browser. If the page did not open, the report is copied too: paste it at "
                     "{url}")
        elif opened:
            text = _("The report is too long for the address of a web page, so it is copied: on GitHub, "
                     "paste it with Ctrl+V.")
        else:
            text = _("The web browser did not open. The report is copied: paste it at {url}")
        self.say("info" if opened else "warn", text.format(url=report.NEW_REPORT))

    def mail(self):
        """A new message in the mail program."""
        opened, whole = self._open(True)
        if opened and whole:
            text = _("Send it from your mail program. If it did not open, the report is copied too: paste it in a "
                     "message to {address}")
        elif opened:
            text = _("The report is too long to be put in the message, so it is copied: paste it with Ctrl+V in the "
                     "message to {address}")
        else:
            text = _("No mail program opened. The report is copied: paste it in a message to {address}")
        self.say("info" if opened else "warn", text.format(address=report.MAIL))

    def _press(self, key):
        if key in ("mail", "yes"):
            if time.monotonic() - self._opened < 1:
                return
            self._opened = time.monotonic()
        if key == "copy":
            self.copy()
        elif key == "mail":
            self.mail()
        elif key == "yes":
            self.go_on()
        else:
            self.press(key)
