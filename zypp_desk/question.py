# SPDX-License-Identifier: GPL-3.0-or-later
"""The question before a change to the computer, in words for someone who does not know zypper.

One pattern for every question that changes the system ("Run these commands?" is not clear for someone who
does not know zypper): the title says what will be done; under it, each change in words with an icon;
"What it means for you"; a warning when it can hurt; the exact commands underneath, small, as information; the
password note; and buttons that say what they do.

Enter never starts a change: the default button is the first one that is not primary (usually "Not yet"), the
keyboard focus starts on it, and Enter on another button that would make a change does nothing but say that Space
chooses it (enter_never).
Every text is plain text: package and repository names come from the network.
"""

import shiboken6
from PySide6.QtCore import QElapsedTimer, QEvent, QEventLoop, QLocale, QObject, QPoint, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QGuiApplication, QIcon
from PySide6.QtWidgets import (QApplication, QDialog, QFrame, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit, QPushButton,
                               QScrollArea, QSizePolicy, QTextEdit, QToolTip, QVBoxLayout, QWidget)

from . import adminsession
from .i18n import _
from .style import BLUE, GREEN, GREY, ICON_ORANGE, ICON_RED, ORANGE, RED, ROOT_RED, as_icon  # noqa: F401 (GREY)
from .ui import icon as theme_icon
from .ui import LinkButton, mono, stop_only_if_it_scrolls, white_pixmap


def _qicon(ic):
    if isinstance(ic, QIcon):
        return ic
    return theme_icon(*str(ic).split("|")) if ic else QIcon()


def label(text, *, bold=False, small=False, muted=False, color=None, wrap=True, selectable=False, font=None):
    """A plain-text label (never rich text: names come from the network)."""
    lbl = QLabel(text)
    lbl.setTextFormat(Qt.TextFormat.PlainText)
    lbl.setWordWrap(wrap)
    if font is not None:
        lbl.setFont(font)
    f = lbl.font()
    if bold:
        f.setBold(True)
    if small:
        f.setPointSizeF(f.pointSizeF() * 0.92)
    lbl.setFont(f)
    if color:
        lbl.setStyleSheet(f"color: {color};")
    elif muted:
        lbl.setStyleSheet("color: palette(placeholder-text);")
    if selectable:
        lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    return lbl


def _frame(name, color=None, alpha_bg=0.08, alpha_border=0.40, radius=10, bg=None):
    f = QFrame()
    f.setObjectName(name)
    if color:
        c = QColor(as_icon(color))
        rgb = f"{c.red()}, {c.green()}, {c.blue()}"
        f.setStyleSheet(f"QFrame#{name} {{ background: rgba({rgb}, {alpha_bg}); border: 1px solid rgba({rgb}, "
                        f"{alpha_border}); border-radius: {radius}px; }}")
    else:
        f.setStyleSheet(f"QFrame#{name} {{ background: {bg or 'palette(base)'}; border: 1px solid rgba(127, 140, "
                        f"141, 0.35); border-radius: {radius}px; }}")
    return f


class _More(LinkButton):
    """'▸ Show them' under an item: a click shows the full list (names), a second one hides it. A button, so that a
    screen reader says that it can be pressed; as wide as the text over it."""

    def __init__(self, text_closed, text_open, target, parent=None):
        super().__init__(text_closed, parent=parent)
        self._closed, self._open, self._target = text_closed, text_open, target
        self.setFont(QApplication.font("QLabel"))  # (the style may have another one for its small buttons)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setAccessibleName(text_closed.lstrip("▸▾ "))
        self.clicked.connect(lambda _c=False: self._toggle())

    def sizeHint(self):
        fm = self.fontMetrics()
        return QSize(fm.horizontalAdvance(self._words()) + 3, fm.height() + 2)

    def _toggle(self):
        on = not self._target.isVisible()
        self._target.setVisible(on)
        self.setText(self._open if on else self._closed)
        self.setAccessibleName(self.text().lstrip("▸▾ "))
        # the window as tall as what it holds now, and the list in sight: it opened under the edge, as if nothing happened
        win = self.window()
        fit = (getattr(win, "refit", None) or getattr(win, "_fit", None)) if isinstance(win, QDialog) else None
        if fit is not None:
            QTimer.singleShot(0, self, fit)
        if on:
            QTimer.singleShot(60, self, self._show_target)  # (once the window has its new height)

    def _show_target(self):
        """Scrolls so that the list shows, as much of it as fits, with the link over it still in sight."""
        area = self.parentWidget()
        while area is not None and not isinstance(area, QScrollArea):
            area = area.parentWidget()
        body = area.widget() if area is not None else None
        if body is None or self._target.isHidden() or not body.isAncestorOf(self._target):
            return
        top = self.mapTo(body, QPoint(0, 0)).y()
        bottom = self._target.mapTo(body, QPoint(0, self._target.height())).y()
        bar = area.verticalScrollBar()
        bar.setValue(min(top - 4, max(bar.value(), bottom + 6 - area.viewport().height())))

    def set_closed(self, text):
        """Other words for the link while the list is closed (what it lists changed)."""
        self._closed = text
        if self._target.isHidden():
            self.setText(text)
            self.setAccessibleName(text.lstrip("▸▾ "))


def item(ic, title, detail="", more=None, right=None):
    """One change in words: an icon, a title in bold, a line that explains it. more: a list of names shown under
    '▸ Show them' (packages of an update…). right: a widget on the right (a button)."""
    f = _frame("qitem")
    h = QHBoxLayout(f)
    h.setContentsMargins(12, 9, 12, 9)
    h.setSpacing(12)
    if ic is not None:
        pic = QLabel()
        pic.setPixmap(_qicon(ic).pixmap(32, 32))
        pic.setFixedSize(32, 32)
        h.addWidget(pic, 0, Qt.AlignmentFlag.AlignTop)
    v = QVBoxLayout()
    v.setSpacing(2)
    v.addWidget(label(title, bold=True))
    if detail:
        v.addWidget(label(detail, small=True, muted=True, selectable=True))  # (the fingerprint of a key: to copy it)
    if more:
        names = label("\n".join(more) if len(more) <= 400 else "\n".join(list(more[:400]) + ["…"]),
                      small=True, selectable=True, font=mono())
        names.setVisible(False)
        n = QLocale().toString(len(more))  # 1.803 in Catalan, as the title above it
        v.addWidget(_More(_("▸ Show them ({n})").format(n=n), _("▾ Hide them"), names))
        v.addWidget(names)
    h.addLayout(v, 1)
    if right is not None:
        h.addWidget(right, 0, Qt.AlignmentFlag.AlignVCenter)
    return f


def box(kind, text, title=None):
    """A coloured note: kind 'info' (what it means for you), 'warn' (careful), 'error' or 'ok'."""
    color = {"info": BLUE, "warn": ORANGE, "error": RED, "ok": GREEN}.get(kind, BLUE)
    f = _frame("qbox_" + kind, color)
    v = QVBoxLayout(f)
    v.setContentsMargins(12, 8, 12, 8)
    v.setSpacing(2)
    if title:
        v.addWidget(label(title, bold=True))
    v.addWidget(label(text, small=True, selectable=True))  # (an error: to copy it; the mouse only, Tab passes it by)
    return f


def reasons(title, rows, tip=None):
    """A box of reasons with coloured dots ('Is it worth waiting?'): rows are (color, title, text)."""
    f = _frame("qreasons")
    v = QVBoxLayout(f)
    v.setContentsMargins(12, 9, 12, 10)
    v.setSpacing(4)
    if title:
        v.addWidget(label(title, bold=True))
    for color, t, d in rows:
        h = QHBoxLayout()
        h.setSpacing(10)
        dot = QLabel("●")
        dot.setStyleSheet(f"color: {as_icon(color)}; font-size: 14px;")
        h.addWidget(dot, 0, Qt.AlignmentFlag.AlignTop)
        tv = QVBoxLayout()
        tv.setSpacing(0)
        tv.addWidget(label(t, bold=True))
        if d:
            tv.addWidget(label(d, small=True, muted=True))
        h.addLayout(tv, 1)
        v.addLayout(h)
    if tip:
        v.addWidget(label(tip, small=True, color="palette(link)"))
    return f


class Bar(QWidget):
    """A disk bar: the part in use (grey) and the part a change would take (orange), out of the whole."""

    def __init__(self, used, extra, total, parent=None):
        super().__init__(parent)
        self.used, self.extra, self.total = used, extra, max(total, 1)
        self.setFixedHeight(14)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def paintEvent(self, ev):
        from PySide6.QtGui import QPainter, QPainterPath
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = self.rect()
        path = QPainterPath()
        path.addRoundedRect(r, 7, 7)
        p.setClipPath(path)
        p.fillRect(r, QColor(127, 140, 141, 40))
        w = r.width()
        u = int(w * min(1.0, self.used / self.total))
        e = int(w * min(1.0, (self.used + self.extra) / self.total)) - u
        p.fillRect(0, 0, u, r.height(), QColor("#95a5a6"))
        p.fillRect(u, 0, max(0, e), r.height(), QColor(ICON_ORANGE if self.used + self.extra < self.total else ICON_RED))
        p.end()


def commands(cmds, title=None):
    """The exact commands, small and grey, as information. cmds: a list of strings (numbered when more than one),
    or a list of (caption, [commands]) for a question whose buttons run different commands."""
    f = QFrame()
    f.setObjectName("qcmds")
    f.setStyleSheet("QFrame#qcmds { background: rgba(127, 140, 141, 0.10); border: none; border-radius: 10px; }")
    v = QVBoxLayout(f)
    v.setContentsMargins(12, 8, 12, 9)
    v.setSpacing(2)
    grouped = bool(cmds) and isinstance(cmds[0], (tuple, list))
    if title is None:
        if grouped:
            title = _("The command each choice uses:")
        elif len(cmds) > 1:
            title = _("The commands it will use, in this order:")
        else:
            title = _("The command it will use:")
    v.addWidget(label(title, small=True, muted=True))

    def add_lines(lines):
        for i, c in enumerate(lines, 1):
            text = f"{i}. {c}" if len(lines) > 1 else c
            lbl = label(text, small=True, muted=True, selectable=True, font=mono())
            v.addWidget(lbl)

    if grouped:
        for caption, lines in cmds:
            cap = label(caption, small=True, muted=True)
            cap.setContentsMargins(0, 4, 0, 0)
            v.addWidget(cap)
            add_lines(list(lines))
    else:
        add_lines(list(cmds))
    return f


class PasswordRow(QFrame):
    """See password_row. It says how things are now: MainWindow refreshes it when the administrator opens or closes
    while the question is there."""

    def __init__(self, text, note, session):
        super().__init__()
        self._what = (text, note, session)
        h = QHBoxLayout(self)
        h.setSpacing(8)
        self.lock = QLabel()
        h.addWidget(self.lock)
        self.words = label("", small=True)
        h.addWidget(self.words, 1)
        self.refresh()

    def refresh(self):
        text, note, session = self._what
        foot = adminsession.footer() if session else None
        marked = foot is not None and adminsession.is_open()
        self.layout().setContentsMargins(*((10, 7, 10, 7) if marked else (0, 0, 0, 0)))
        ic = theme_icon("object-unlocked", "unlock") if marked else theme_icon("dialog-password", "lock",
                                                                               "object-locked")
        self.lock.setPixmap(white_pixmap(ic, 18) if marked else ic.pixmap(18, 18))
        said = foot or text or (_("It will ask for your password.") if adminsession.own_password() else
                                _("It will ask for the administrator password."))
        self.words.setText(f"{said} {note}" if note else said)
        f = self.words.font()
        f.setBold(marked)
        self.words.setFont(f)
        self.words.setStyleSheet("" if marked else "color: palette(placeholder-text);")
        self.setObjectName("rootfoot" if marked else "")
        self.setStyleSheet(f"QFrame#rootfoot {{ background: {ROOT_RED}; border-radius: 6px; }}"
                           "QFrame#rootfoot QLabel { color: white; }" if marked else "")


def password_row(text=None, note=None, session=True):
    """The line under a question that changes the computer: whether it will ask for the password, and for how long. With
    the administrator open it is as marked as the window (pages/adminband.py). text: whose password, when each change
    asks (another computer's); note: something more to know; session=False: not through Zypp Desk's administrator."""
    return PasswordRow(text, note, session)


def firmware_note(steps):
    """fwupd asks for its password itself, also while the administrator is open."""
    if adminsession.STATE.mode != "each" and any(s.program == "fwupdmgr" for s in steps):
        return _("The firmware asks for it itself.")
    return None


class Question(QDialog):
    """The question. buttons: a list of (key, text, primary) or (key, text, primary, tooltip); exec() returns the key
    of the button pressed (None when the window is closed). The default (Enter) is the first button that is not
    primary. password: what password_row says under it ("own": the program that runs asks for it itself, not Zypp
    Desk). queue=True: the answer only prepares changes (the bar at the bottom), so it is not green (green is kept
    for what changes the computer now); Enter still goes to the first button that is not primary. alone=True: nobody
    has just pressed anything for it to open (it comes in the middle of a job): see comes_alone."""

    def __init__(self, parent, title, *, window_title=None, icon_name="system-software-update", lead=None,
                 items=(), means=None, warning=None, extra=(), commands_=None, commands_title=None, password=True,
                 buttons=None, width=660, help_topic=None, queue=False, password_text=None,
                 password_note=None, alone=False):
        super().__init__(parent)
        self.alone = alone
        self.setWindowTitle(window_title or title)
        self.setModal(True)
        self.result_key = None
        outer = QVBoxLayout(self)
        outer.setContentsMargins(20, 18, 20, 14)
        outer.setSpacing(12)

        head = QHBoxLayout()
        head.setSpacing(14)
        pic = QLabel()
        pic.setPixmap(_qicon(icon_name).pixmap(44, 44))
        head.addWidget(pic, 0, Qt.AlignmentFlag.AlignVCenter)
        t = label(title, bold=True)
        tf = t.font()
        tf.setPointSizeF(tf.pointSizeF() * 1.35)
        t.setFont(tf)
        head.addWidget(t, 1)
        outer.addLayout(head)

        body = QWidget()
        bv = QVBoxLayout(body)
        bv.setContentsMargins(0, 0, 0, 0)
        bv.setSpacing(10)
        if lead:
            bv.addWidget(label(lead))
        for it in items:
            bv.addWidget(it if isinstance(it, QWidget) else item(*it))
        for w in extra:
            bv.addWidget(w)
        if means:
            bv.addWidget(_means(means))
        if warning:
            bv.addWidget(box("warn", "⚠ " + warning))
        self.commands_box = None
        if commands_:
            self.commands_box = commands(commands_, commands_title)
            bv.addWidget(self.commands_box)
        bv.addStretch(1)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(body)
        self._scroll, self._body = scroll, body
        stop_only_if_it_scrolls(scroll)
        outer.addWidget(scroll, 1)

        if password:
            self.password_row = password_row(password_text, password_note, session=password != "own")
            outer.addWidget(self.password_row)

        line = QFrame()
        line.setFrameShape(QFrame.Shape.HLine)
        line.setFrameShadow(QFrame.Shadow.Sunken)
        outer.addWidget(line)
        bh = QHBoxLayout()
        if help_topic:  # "What does this mean?": the topic of the help, in a small window over this one
            bh.addWidget(help_button(self, help_topic))
        bh.addStretch(1)
        buttons = buttons or [("no", _("Not yet"), False), ("yes", _("Yes"), True)]
        default_set = False
        self.buttons = {}
        for key, text, primary, *tip in buttons:
            b = QPushButton(text)
            if tip and tip[0]:
                b.setToolTip(tip[0])
            elif key == "no":
                b.setToolTip(NOT_YET_TIP())
            else:  # every button says what it does (the buttons' rules): what the question says, and its commands
                b.setToolTip(default_tip(queue and primary, commands_))
            if primary:
                if not queue:
                    b.setProperty("primary", True)
                b.setAutoDefault(False)  # Enter never starts a change
                enter_never(b)  # (nor answers "Not yet" for it without a word)
            elif not default_set:
                b.setDefault(True)
                default_set = True
            else:
                b.setAutoDefault(False)
                enter_never(b)
            b.clicked.connect(lambda _c=False, k=key: self._press(k))
            bh.addWidget(b)
            self.buttons[key] = b
        outer.addLayout(bh)
        self.resize(width, 200)
        self._width = width
        self._fitted = False

    def set_commands(self, cmds, title=None):
        """Show other commands: a choice inside the question changed what its yes runs."""
        new = commands(cmds, title)
        lay = self._body.layout()
        if self.commands_box is not None:
            lay.replaceWidget(self.commands_box, new)
            self.commands_box.hide()
            self.commands_box.setParent(None)
            self.commands_box.deleteLater()
        else:
            lay.insertWidget(lay.count() - 1, new)  # before the stretch at the end
        self.commands_box = new
        self.refit()

    def refit(self):
        """Its height again, after something in the body changed."""
        self._body.layout().activate()
        if self._fitted:
            QTimer.singleShot(0, self, self._fit)

    def press(self, key):
        """Close the question as if the button `key` was pressed (for a button inside the body, like "Free up
        space")."""
        self.result_key = key
        self.accept()

    _press = press

    def showEvent(self, ev):
        super().showEvent(ev)
        if not self._fitted:
            self._fitted = True
            # a button inside the body that does not take Enter itself ("Free up space"): Enter on it says so
            for b in self._body.findChildren(QPushButton):
                if not b.autoDefault() and not b.isDefault() and b.property("enter_presses") is None:
                    enter_never(b)
            QTimer.singleShot(0, self, self._focus_safe)
            scr = (self.screen() or QGuiApplication.primaryScreen()).availableGeometry()
            # a row that cannot be narrower (long words) makes the window a little wider, so that it is not cut
            need = self._body.minimumSizeHint().width() + self._scroll.verticalScrollBar().sizeHint().width() + 40
            width = min(max(self._width, need), self._width + 160)
            self.resize(min(width, scr.width() - 40), self.height())
            # twice: the first pass may measure with a scroll bar that then goes away (wider, so shorter)
            QTimer.singleShot(0, self, self._fit)
            QTimer.singleShot(30, self, self._fit)

    def _focus_safe(self):
        """The keyboard focus on the safe default button ("Not yet"), where it shows, and not on the text of the
        question, where it does not; a field the question put the focus in keeps it."""
        safe = next((b for b in self.buttons.values() if b.isDefault()), None)
        if safe is None:
            return
        fw = self.focusWidget()
        if fw is None or fw is self or fw in (self._scroll, self._scroll.viewport(), self._body):
            safe.setFocus(Qt.FocusReason.OtherFocusReason)

    def _fit(self):
        """As tall as the content, up to most of the screen; then the middle scrolls. Measured from where the
        widgets really are (wrapped labels: their height depends on the width they get)."""
        scr = (self.screen() or QGuiApplication.primaryScreen()).availableGeometry()
        lay = self._body.layout()
        # the height the content needs at the width it gets WITH a scroll bar: a scroll area decides whether it
        # needs one at the width it has now, so a bar shown while the window was still short (text wrapped
        # narrower, so taller) stayed, 15 px short, with Breeze's wider bar. At this height it goes, and the
        # text, now wider, needs a little less: a few pixels of room at the end (the widgets are not laid out
        # again yet when the bar has just gone, so their geometry cannot be used: that left an empty band)
        frame = 2 * self._scroll.frameWidth()
        width = self._scroll.width() - frame - self._scroll.verticalScrollBar().sizeHint().width()
        if lay.hasHeightForWidth():
            bottom = lay.totalHeightForWidth(width)
        else:
            bottom = lay.totalSizeHint().height()
        # (while the window is still growing its height is behind its minimum: the smaller of the two would leave it too tall)
        rest = (max(self.height(), self.minimumSizeHint().height())
                - max(self._scroll.height(), self._scroll.minimumHeight()))
        want = min(bottom + frame + 2, max(160, int(scr.height() * 0.85) - rest))
        self._scroll.setMinimumHeight(want)
        self.layout().activate()  # its own minimum follows now, or the resize stops at the old one (never shorter)
        self.resize(self.width(), rest + want)
        # it grew (what goes with a program is known a moment later): its buttons stay on the screen. Under Wayland the
        # desktop does it (KWin places it again); an application cannot move its windows there
        over = self.frameGeometry().bottom() - scr.bottom()
        if over > 0 and self.isVisible() and QGuiApplication.platformName() != "wayland":
            self.move(self.x(), max(scr.top(), self.y() - over))

    def exec(self):
        if self.alone and not comes_alone(self):
            return self.result_key  # (the window under it went away while it waited: as closed)
        super().exec()
        return self.result_key


# A window that opens by itself, in the middle of a job: the keys on their way were meant for what is under it
ALONE_QUIET = 1500  # ms without a new letter in the field that is being written in, before it opens
ALONE_MOST = 30000  # it never waits longer than this: the job waits for the answer
ALONE_DEAF = 500  # ms it takes no key once it shows


def typing():
    """The text of the field that is being written in (the one with the keyboard focus); None: in none."""
    fw = QApplication.focusWidget()
    if isinstance(fw, QLineEdit):
        text = fw.text()
    elif isinstance(fw, (QTextEdit, QPlainTextEdit)):
        text = fw.toPlainText()
    else:
        return None
    return None if fw.isReadOnly() or not text else text


def wait_while_typing(most=ALONE_MOST):
    """Returns when nobody is writing: at once when the keyboard is not in a field with text, else when that text has
    not changed for a moment. The window goes on working meanwhile."""
    was, waited = typing(), 0
    while was is not None and waited < most:
        loop = QEventLoop()
        QTimer.singleShot(ALONE_QUIET, loop.quit)
        loop.exec()
        waited += ALONE_QUIET
        now = typing()
        if now == was:
            return
        was = now


class _Deaf(QObject):
    """No key reaches the window during its first moment, nor a key held down since then until it is let go."""
    KEYS = (QEvent.Type.KeyPress, QEvent.Type.KeyRelease, QEvent.Type.ShortcutOverride)

    def __init__(self, win, ms):
        super().__init__(win)
        self.win, self.ms = win, ms
        self.clock = QElapsedTimer()
        self.held = set()
        win.installEventFilter(self)
        QApplication.instance().installEventFilter(self)
        if win.isVisible():
            self._shown()

    def _shown(self):
        if not self.clock.isValid():
            self.clock.start()
            QTimer.singleShot(self.ms + 20, self, self._over)

    def _deaf(self):
        return not self.clock.isValid() or self.clock.elapsed() < self.ms

    def _over(self):
        if not self._deaf() and not self.held:
            QApplication.instance().removeEventFilter(self)
            self.win.removeEventFilter(self)
            self.deleteLater()

    def eventFilter(self, obj, ev):
        t = ev.type()
        if t not in self.KEYS:
            if obj is self.win:
                if t == QEvent.Type.Show:
                    self._shown()
                elif t == QEvent.Type.Hide:  # closed: nothing more to look after
                    self.held.clear()
                    self.ms = 0
                    self.clock.start()
                    QTimer.singleShot(0, self, self._over)
            return False
        if not obj.isWidgetType() or obj.window() is not self.win:
            return False
        key = ev.key()
        if t == QEvent.Type.KeyRelease:
            if key not in self.held:
                return False
            if not ev.isAutoRepeat():
                self.held.discard(key)
                self._over()
            return True
        if self._deaf() or key in self.held:
            if t == QEvent.Type.KeyPress:
                self.held.add(key)
            return True
        return False


def deaf_at_first(win, ms=ALONE_DEAF):
    """A window that opens by itself takes no key during its first moment (Space on its way to a list would press its
    button). Before or just after it is shown."""
    _Deaf(win, ms)


def comes_alone(win, deaf=True):
    """For a window or a question that nobody has just asked for (a key to trust, a file that is not signed, the
    solutions in the middle of an update): just before its exec() or show(). While you write in a field it waits, as
    the notice at the end of a job does: it would take the letters, and the first space would answer it. Then it
    takes no key for a moment (deaf=False: a window with a field of its own, as a password). False: the window
    under it went away while it waited, and this one must not open."""
    under = win.parentWidget()
    seen = under is not None and under.isVisible()
    wait_while_typing()
    if not shiboken6.isValid(win) or seen and not (shiboken6.isValid(under) and under.isVisible()):
        return False
    if deaf:
        deaf_at_first(win)
    return True


class _EnterKeys(QObject):
    """Enter on a button that does not take it itself: a QDialog presses its default button instead, without a word
    (Enter on "Yes, …" answered "Not yet"). A button marked enter_presses is pressed, as with Space (it only opens,
    shows or moves something); any other one is not, and a short note says that Space chooses it."""

    def eventFilter(self, obj, ev):
        if ev.type() == QEvent.Type.KeyPress and ev.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if obj.isEnabled():
                if obj.property("enter_presses"):
                    obj.animateClick()  # pressed for a moment, as Space shows it
                else:
                    enter_note(obj)
            return True
        return False


_enter_keys = None


def _keys():
    global _enter_keys
    if _enter_keys is None:
        _enter_keys = _EnterKeys()
    return _enter_keys


def enter_presses(*buttons):
    """Enter presses these buttons when they have the keyboard focus, as Space does: buttons that change nothing
    (Help, Cancel, a button that opens a window). Without it, Enter on them presses the window's default button."""
    for b in buttons:
        b.setProperty("enter_presses", True)
        b.installEventFilter(_keys())


def enter_never(*buttons):
    """Enter on these buttons does nothing but say that Space chooses them: a button that makes a change, or answers
    the question with something other than its safe default (Enter never makes a change)."""
    for b in buttons:
        b.setProperty("enter_presses", False)
        b.installEventFilter(_keys())


def enter_free(*buttons):
    """Undo enter_presses() and enter_never(): Enter on these buttons does what Qt does (a default button takes it)."""
    for b in buttons:
        b.setProperty("enter_presses", None)
        b.removeEventFilter(_keys())


def enter_note(button):
    """The short note under a button that Enter does not press."""
    QToolTip.showText(button.mapToGlobal(QPoint(0, button.height())),
                      _("Nothing was done: Enter never makes a change. To choose this button, press Space."), button,
                      button.rect(), 5000)


def NOT_YET_TIP():
    return _("Closes this question. Nothing changes.")


def default_tip(queue, cmds):
    """The explanation of a button of a question that brings none: a button that only prepares changes says so; one
    that changes the computer says it does what the question says, with its command (the first three, when there
    are more; when each button runs its own, they are in the question)."""
    if queue:
        return _("Only prepares it: nothing changes until you press “Do it now…”.")
    cmds = list(cmds or [])
    if not cmds or isinstance(cmds[0], (tuple, list)):
        return _("Does what this question says.") if not cmds else _(
            "Does what this question says, with the command shown for it above.")
    shown = "\n".join(cmds[:3]) + ("\n…" if len(cmds) > 3 else "")
    return _("Does what this question says:\n{commands}").format(commands=shown)


def help_button(parent, topic):
    """"Help", flat, for the bottom left of a question or a dialog: the topic of the help in a small window."""
    hb = QPushButton(theme_icon("help-contents", "help-about"), _("Help"), parent)
    hb.setAutoDefault(False)
    hb.setFlat(True)
    hb.setToolTip(_("What this means, in the help, in a small window over this one. Nothing changes."))
    hb.clicked.connect(lambda: show_help(parent, topic))
    enter_presses(hb)  # it only opens the help: Enter on it does that, not the window's default button
    return hb


def show_help(parent, topic):
    """A topic of the help in a small window (from a question's Help button)."""
    from PySide6.QtWidgets import QDialogButtonBox, QTextBrowser
    from .pages.help import STYLE, topics
    found = next(((t, h) for tid, t, h in topics() if tid == topic), None)
    dlg = QDialog(parent)
    dlg.setWindowTitle(found[0] if found else _("Help"))
    dlg.resize(620, 560)
    v = QVBoxLayout(dlg)
    view = QTextBrowser(dlg)
    view.setOpenExternalLinks(True)  # page: links do nothing here: the question is still open
    view.document().setDefaultStyleSheet(STYLE)
    view.setHtml(found[1] if found else "")
    view.setAccessibleName(dlg.windowTitle())
    v.addWidget(view, 1)
    bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, dlg)
    bb.rejected.connect(dlg.reject)
    v.addWidget(bb)
    dlg.exec()
    dlg.deleteLater()


More = _More  # public name: the queue review uses it for "Show the exact commands"


def _means(text):
    """'What it means for you: …' in a blue box."""
    f = _frame("qmeans", BLUE, alpha_bg=0.07, alpha_border=0.30)
    v = QVBoxLayout(f)
    v.setContentsMargins(12, 8, 12, 8)
    lbl = QLabel()
    lbl.setTextFormat(Qt.TextFormat.PlainText)
    lbl.setWordWrap(True)
    lbl.setText(_("What it means for you: {text}").format(text=text))
    fnt = lbl.font()
    fnt.setPointSizeF(fnt.pointSizeF() * 0.92)
    lbl.setFont(fnt)
    v.addWidget(lbl)
    return f


def ask_change(parent, title, **kw):
    """Show a Question and return the key of the button pressed, or None. Every argument of Question."""
    dlg = Question(parent, title, **kw)
    try:
        return dlg.exec()
    finally:
        dlg.deleteLater()


def confirm(parent, title, yes, **kw):
    """The common case: 'Not yet' and one primary button. True when the primary one is pressed. queue=True when
    the answer only prepares changes (it is then not green)."""
    kw.setdefault("buttons", [("no", _("Not yet"), False), ("yes", yes, True)])
    return ask_change(parent, title, **kw) == "yes"
