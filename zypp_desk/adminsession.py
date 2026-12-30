# SPDX-License-Identifier: GPL-3.0-or-later
"""The administrator session: one password, and then the changes go without asking until it closes.

The window stays an ordinary program of the user. At its first change that needs root, pkexec starts the helper as
"zypp-desk-helper session" (polkit's action ...ZyppDesk.session: the password every time one is opened), which stays
open and takes the commands of the window one by one, each with the same checks as alone. It closes with the window,
with the button of the red band (pages/adminband.py), or after 15 minutes without changes when Settings says so
("admin_session": window, idle or each; each is the way without a session, with polkit's own five minutes).

It is for the person at this window only (presence.py): it also closes when the screen is locked, and at once when a
change starts that nobody confirmed with the keyboard, the mouse or a finger.

Its orders go through a socketpair, never through a pipe: every program of the same user can open
/proc/<pid>/fd/<n> of a pipe and write orders to it, and nobody can open a socket that way. The helper refuses a
pipe. The mark that tells the helper's own lines from the output of the commands goes through it too, so it is in
no command line. On another computer (--remote) the socket is ssh's input, and there it is the terminal of the
connection."""

import codecs
import collections
import functools
import glob
import grp
import json
import os
import pwd
import re
import secrets
import signal
import socket
import subprocess
import time

from PySide6.QtCore import QObject, QProcess, QSocketNotifier, QTimer, Signal

from .i18n import _, ngettext

MODES = ("window", "idle", "each")
IDLE_S = 15 * 60
HERE_MS = 60_000  # from afar: how often the window says that it is still there (the helper's SESSION_SILENCE: 5 min)
LINE = re.compile(r"(READY|CLOSED|DONE (-?[0-9]{1,4})) ====\r?\n")


class State:
    """What the window shows; there is one session at most in a program (one window for each computer)."""
    mode = "each"  # what the settings say (set_mode), when the installed helper knows sessions
    since = None  # a Unix time while it is open
    orders = 0  # commands done in it
    computer = None  # the other computer's name, in a window that looks after it


STATE = State()


def is_open():
    return STATE.since is not None


def set_mode(mode):
    STATE.mode = mode if mode in MODES else "window"


class Marks:
    """The helper's own lines in its output: "==== ZYPP DESK <mark> READY|CLOSED|DONE <code> ====", after a mark that
    the output of a command cannot know."""

    def __init__(self, mark=None):
        self.mark = mark or secrets.token_hex(16)
        self.head = f"==== ZYPP DESK {self.mark} "
        self.buf = ""  # output that may be the start of one of these lines

    def split(self, text):
        """The output, cut at those lines: [("text", …), ("ready", None), ("closed", None), ("done", code)…]."""
        buf, self.buf, out = self.buf + text, "", []
        while buf:
            at = buf.find(self.head)
            if at < 0:
                keep = 0  # the end may be the start of the mark
                for k in range(min(len(self.head) - 1, len(buf)), 0, -1):
                    if self.head.startswith(buf[-k:]):
                        keep = k
                        break
                if len(buf) > keep:
                    out.append(("text", buf[:len(buf) - keep]))
                self.buf = buf[len(buf) - keep:]
                break
            if at:
                out.append(("text", buf[:at]))
            rest = buf[at + len(self.head):]
            if "\n" not in rest:
                self.buf = buf[at:]
                break
            m = LINE.match(rest)
            if not m:  # not one of its lines: plain output
                out.append(("text", self.head))
                buf = rest
                continue
            out.append(("done", int(m.group(2))) if m.group(2) is not None else (m.group(1).lower(), None))
            buf = rest[m.end():]
        return out


class Session(QObject):
    """The running helper of a session. Start it from the window's thread only: pkexec ends when the thread that
    started it does."""
    text = Signal(str)  # output, already cut at the helper's lines
    ready = Signal()
    done = Signal(int)  # the exit code of the step that ran
    ended = Signal(int)  # the process is over: its exit code (pkexec's 126 and 127, ssh's 255…)

    def __init__(self, argv, look=None, parent=None):
        """look: what the output goes through before it is cut (Runner._filter_tty: polkit's question from afar)."""
        super().__init__(parent)
        self.marks = Marks()
        self.look = look
        self.open = False  # the helper said READY: the password was given
        self.closing = False
        self.went_idle = False
        self.over = False
        self._events = collections.deque()
        self._decoder = codecs.getincrementaldecoder("utf-8")("replace")
        # both close on exec: no program the window starts keeps it open. Its output comes this way too: a pipe could be
        # read, and written with a false "DONE", by any program of the same user (/proc/<pid>/fd)
        ours, theirs = socket.socketpair()
        try:
            self._proc = subprocess.Popen(argv, stdin=theirs, stdout=theirs, stderr=theirs)
        except OSError:
            ours.close()
            raise
        finally:
            theirs.close()
        self._sock = ours
        self._reads = QSocketNotifier(ours.fileno(), QSocketNotifier.Type.Read, self)
        self._reads.activated.connect(self._readable)
        # its end, also when a program that a package started keeps its output open
        self._pidfd = os.pidfd_open(self._proc.pid)
        self._dies = QSocketNotifier(self._pidfd, QSocketNotifier.Type.Read, self)
        self._dies.activated.connect(self._died)
        if look is not None:  # from afar: ssh does not tell the terminal there that the window is gone
            here = QTimer(self)
            here.timeout.connect(lambda: self.open and not self.closing and self.order("here"))
            here.start(HERE_MS)

    @property
    def pid(self):
        return self._proc.pid

    def write(self, data):
        """Bytes as they are: the answer to polkit's question on the other computer, before the session is open."""
        try:
            self._sock.sendall(data)
            return True
        except OSError:
            return False  # it is over: "ended" says so

    def order(self, what):
        return self.write(json.dumps(what).encode("ascii") + b"\n")

    def begin(self):
        """The first order: the mark. Here at once (a socket keeps it until the helper reads it); from afar only
        when the helper says it started: until then the terminal there is polkit's."""
        self.order(self.marks.mark)

    def close(self):
        """No more commands: the helper ends after the one that runs."""
        if not self.closing and not self.over:
            self.closing = True
            self.order("end")
            try:
                self._sock.shutdown(socket.SHUT_WR)
            except OSError:
                pass

    def kill(self):
        """Only while the password is asked, or when the connection hangs: pkexec and ssh are ours, the helper is not
        (it ends when its input does)."""
        try:
            self._proc.send_signal(signal.SIGTERM)
        except OSError:
            pass

    # -------------------------------------------------------- its output
    def _readable(self):
        data = b""
        while True:
            try:
                piece = self._sock.recv(65536, socket.MSG_DONTWAIT)
            except BlockingIOError:
                break
            except OSError:
                piece = b""
            if not piece:
                self._reads.setEnabled(False)
                break
            data += piece
            if len(data) > 1 << 20:  # the rest at the next turn: the window goes on
                break
        self._feed(self._decoder.decode(data))

    def _feed(self, text):
        if text and self.look is not None:
            text = self.look(text)
        self._events.extend(self.marks.split(text) if text else ())
        # what listens may open a question and wait in it: the output that comes meanwhile is taken there, in order
        while self._events:
            kind, value = self._events.popleft()
            if kind == "text":
                self.text.emit(value)
            elif kind == "ready":
                self.open = True
                self.ready.emit()
            elif kind == "closed":
                self.went_idle = self.closing = True
            else:
                self.done.emit(value)

    def _died(self):
        if self.over:
            return
        self._dies.setEnabled(False)
        self._readable()
        self._feed(self._decoder.decode(b"", final=True))
        if self.marks.buf:
            rest, self.marks.buf = self.marks.buf, ""
            self.text.emit(rest)
        self.over, self.open = True, False
        self._reads.setEnabled(False)
        code = self._proc.wait()
        self._sock.close()
        os.close(self._pidfd)
        self.ended.emit(code if code >= 0 else -1)


class Turn:
    """What the runner holds as its process while one of its steps goes through the session: the parts of a QProcess
    the window uses (Runner.proc, pages/workstrip.py)."""

    def __init__(self, session, args):
        self.session, self.args = session, args
        self.sent = False

    def send(self):
        self.sent = self.session.order(self.args)
        return self.sent

    def write(self, data):
        """True when it could be written (as QProcess: more than 0)."""
        if self.sent and data == b"stop\n":
            return self.session.order("stop")
        if not self.session.open:
            return self.session.write(data)  # polkit's question on the other computer
        return False

    def processId(self):
        return 0 if self.session.over else self.session.pid

    def state(self):
        return QProcess.ProcessState.NotRunning if self.session.over else QProcess.ProcessState.Running

    def kill(self):
        if not self.session.open:
            self.session.kill()

    def deleteLater(self):
        """The session goes on after its step."""


# ------------------------------------------------------------------ words
RULES = ("/usr/share/polkit-1/rules.d", "/usr/local/share/polkit-1/rules.d", "/etc/polkit-1/rules.d")
_PUSH = re.compile(r"""^\s*polkit\._suse_admin_groups\.push\(\s*["']([^"']+)["']\s*\)""", re.M)


def own_password():
    """True when it is known that polkit asks the user of this computer for their own password, and not for root's:
    openSUSE's rules do so for the people of a group of administrators (wheel, on a computer installed by Agama).
    "The administrator password" made people type root's there. Rules that cannot be read say nothing, and a window
    that looks after another computer does not go by the rules of this one."""
    return STATE.computer is None and _own_here()


@functools.lru_cache(maxsize=1)
def _own_here():
    groups = set()
    for folder in RULES:
        for path in glob.glob(os.path.join(glob.escape(folder), "*.rules")):
            try:
                with open(path, encoding="utf-8", errors="replace") as f:
                    groups.update(_PUSH.findall(f.read(1 << 16)))
            except OSError:
                pass
    if not groups:
        return False
    try:
        me = pwd.getpwuid(os.getuid())
        mine = os.getgrouplist(me.pw_name, me.pw_gid)
    except (KeyError, OSError):
        return False
    return any(g.gr_gid in mine for g in grp.getgrall() if g.gr_name in groups)


def until_words():
    """How long a session that opens now stays open (after "…, and")."""
    if STATE.mode == "idle":
        return ngettext("root mode closes by itself after {n} minute without changes",
                        "root mode closes by itself after {n} minutes without changes",
                        IDLE_S // 60).format(n=IDLE_S // 60)
    return _("root mode stays open until you close the window or the screen is locked")


def footer():
    """The line under a question that changes the computer, while there is a session or one would open; None when each
    change asks as polkit says (Settings: each time it is needed)."""
    pc = STATE.computer
    if is_open():
        if pc:
            return _("Root mode is open on {computer}: it is done at once, without asking for the password.").format(
                computer=pc)
        return _("Root mode is open: it is done at once, without asking for the password.")
    if STATE.mode == "each":
        return None
    if pc:
        return _("It will ask for the administrator password of {computer} once, and {until}.").format(
            computer=pc, until=until_words())
    if own_password():
        return _("It will ask for your password once, and {until}.").format(until=until_words())
    return _("It will ask for the administrator password once, and {until}.").format(until=until_words())


def since_words():
    """When it was opened and how many commands went through it."""
    if not is_open():
        return ""
    at = time.localtime(STATE.since)
    when = time.strftime("%H:%M", at) if at[:3] == time.localtime()[:3] else time.strftime("%d/%m %H:%M", at)
    return ngettext("Open since {time} · {n} command", "Open since {time} · {n} commands", STATE.orders).format(
        time=when, n=STATE.orders)
