# SPDX-License-Identifier: GPL-3.0-or-later
"""While root mode is open, only the person at this window uses it.

Root mode (adminsession.py) takes the changes of this window without asking for the password again. Another program
of the same user has no way to its channel, but there were two ways round it:

- to read or change this window from outside (ptrace, /proc/<pid>/mem, pidfd_getfd, which gives a copy of an open
  socket). shut() asks the kernel to forbid it, as ssh-agent and the wallets do. The programs this window starts are
  not affected, and neither is what the window reads of itself;
- to press its buttons: the interface for assistive technology lets any program of the session press "Do it now…", and
  no key or mouse is needed. Watch knows when a key, the mouse or a finger was used in a window of Zypp Desk, and
  allows() says whether what starts now was confirmed that way. When it was not, root mode closes and the change asks for
  the password: nothing is lost for who works with a screen reader.

What this cannot do: tell a real key from one made by a program that the desktop itself lets write keys (any program
in X11; in Wayland, those the desktop has given that permission), or help when the program that starts Zypp Desk is not
the real one."""
import ctypes
import time

from PySide6.QtCore import SLOT, QEvent, QObject, Signal, Slot
from PySide6.QtDBus import QDBusConnection, QDBusMessage

PR_SET_DUMPABLE = 4  # <linux/prctl.h>

ANSWER = 1.5  # seconds from the key or the click to the moment its dialog closes
LOOKING = 20.0  # from the click to the start of what it asks for, when no dialog was in between (it looks things up first)
NEXT = 3.0  # from the end of a run to the next one of the same job

_T = QEvent.Type
INPUT = frozenset((_T.KeyPress, _T.KeyRelease, _T.MouseButtonPress, _T.MouseButtonRelease, _T.TouchBegin, _T.TouchEnd,
                   _T.TabletPress, _T.TabletRelease))

LOCKS = (("org.freedesktop.ScreenSaver", "/org/freedesktop/ScreenSaver"),  # Plasma and others
         ("org.freedesktop.ScreenSaver", "/ScreenSaver"),
         ("org.gnome.ScreenSaver", "/org/gnome/ScreenSaver"))


def shut():
    """No other program of this user can look into this one from now on. (It also leaves no memory dump if it
    crashes.) False when the kernel does not know it."""
    try:
        return ctypes.CDLL(None, use_errno=True).prctl(PR_SET_DUMPABLE, 0, 0, 0, 0) == 0
    except (OSError, AttributeError):
        return False


def traced():
    """Whether a program was already looking into this one (a debugger) before shut(): shut() does not send it away."""
    try:
        with open("/proc/self/status", encoding="ascii", errors="replace") as f:
            for line in f:
                if line.startswith("TracerPid:"):
                    return line.split()[1] != "0"
    except (OSError, IndexError):
        pass
    return False


class Watch(QObject):
    """When somebody used the keyboard, the mouse or a finger in a window of Zypp Desk, and how its dialogs were
    answered. It looks at the windows themselves (QWindow): what arrives there comes from the desktop, and what a
    program presses through the accessibility interface does not."""

    def __init__(self, app=None, clock=time.monotonic):
        super().__init__(app)
        self.clock = clock
        self._input = None  # the last key, click or touch
        self._answer = None  # (when a dialog closed, whether a key, a click or a touch closed it)
        self._end = None  # when a run that was allowed ended, or its job let go between two runs
        self._allowed = False  # what was said of the last run
        if app is not None:
            app.focusWindowChanged.connect(self.look_at)

    def look_at(self, window):
        """Look at this window (a QWindow) too. More than once does nothing more."""
        if window is not None:
            window.installEventFilter(self)

    def eventFilter(self, obj, ev):
        t = ev.type()
        if t in INPUT:
            if ev.spontaneous():
                self._input = self.clock()
        elif t == _T.WindowUnblocked:  # the dialog that was over it closed
            now = self.clock()
            self._answer = (now, self._input is not None and now - self._input <= ANSWER)
        return False

    def granted(self):
        """The administrator password has just been given for what runs: somebody is here."""
        self._allowed = True

    def ended(self):
        """A run ended, or a job between two runs is about to start the next one."""
        self._end = self.clock() if self._allowed else None

    def allows(self):
        """For what starts now: did somebody at this window ask for it?"""
        now, answer, self._answer = self.clock(), self._answer, None
        used = self._input is not None and now - self._input <= LOOKING
        if answer is not None and not (used and self._input > answer[0]):
            ok = answer[1]
        else:
            ok = used or self._end is not None and now - self._end <= NEXT
        self._allowed, self._end = ok, None
        return ok


class ScreenLock(QObject):
    """Tells when the screen is locked."""
    locked = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        bus = QDBusConnection.sessionBus()
        if bus.isConnected():
            for name, path in LOCKS:
                bus.connect("", path, name, "ActiveChanged", self, SLOT("_changed(QDBusMessage)"))

    @Slot(QDBusMessage)
    def _changed(self, msg):
        if msg.arguments()[:1] == [True]:
            self.locked.emit()
