# SPDX-License-Identifier: GPL-3.0-or-later
"""The administrator password when nobody else can ask for it (02/12/2026; any desktop since 11/12/2026).

Two cases:
- A window of this computer shown elsewhere (the other computer opened it with waypipe: "Open its window") runs in an
  SSH session. Plasma's agent of this computer is not there to ask for the password (it is on this computer's screen,
  or nobody is logged in), so pkexec would end with "No authentication agent found".
- A desktop without a password agent of its own: Plasma, GNOME, Xfce, LXQt… start one, but a plain window manager
  (IceWM, the basic desktop the installer offers; Openbox, Sway, Hyprland…) does not. session_agent() tells.

This agent is pkttyagent (part of polkit), registered for this window's process only (--process): pkexec is started
by this window, so polkit asks this agent, and only for what this window starts. pkttyagent asks on a terminal: it
gets a pseudo-terminal of its own, the window reads the question there and shows its own (pages/remote.py,
ask_password and ask_password_here), and writes the answer back. The password goes from the window to pkttyagent
through that terminal and is never written anywhere.
"""

import fcntl
import os
import re
import shutil
import signal
import subprocess
import termios

from PySide6.QtCore import QObject, QSocketNotifier, QTimer, Signal

ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
IDENTITY = re.compile(r"^\s*(\d+)[.:]\s+(.*)$")


def available():
    return bool(shutil.which("pkttyagent") and shutil.which("setsid"))


# ------------------------------------------------------------------ has this desktop an agent of its own?
POLKIT = ("org.freedesktop.PolicyKit1", "/org/freedesktop/PolicyKit1/Authority", "org.freedesktop.PolicyKit1.Authority")
PROBE_PATH = "/io/github/jordirelats/ZyppDesk/ProbeAgent"
AGENT_EXISTS = "An authentication agent already exists"
SESSION_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def _run(argv, timeout=5):
    try:
        r = subprocess.run(argv, capture_output=True, text=True, errors="replace", timeout=timeout, stdin=subprocess.DEVNULL,
                           env=dict(os.environ, LC_ALL="C", LANG="C", LANGUAGE=""))
    except (OSError, subprocess.SubprocessError):
        return None
    return r


def session_id():
    """The logind session polkit counts this window in, or None. logind's "auto" is the caller's own session or,
    when it is in none (Plasma 6 starts programs outside the session), the user's graphical one: what polkit does for
    a process too. Else XDG_SESSION_ID."""
    loginctl = shutil.which("loginctl")
    if loginctl:
        r = _run([loginctl, "show-session", "auto", "-p", "Id", "--value"])
        sid = r.stdout.strip() if r is not None and r.returncode == 0 else ""
        if SESSION_ID.match(sid):
            return sid
    sid = os.environ.get("XDG_SESSION_ID", "")
    return sid if SESSION_ID.match(sid) else None


def session_agent():
    """True when this desktop session has a password agent of its own (Plasma's, GNOME's, lxpolkit…), False when it
    has none, None when it cannot be told (no session, no system bus, neither busctl nor gdbus).

    polkit has no question for it. This asks polkit to register an agent for the session: with one there already,
    polkit refuses ("An authentication agent already exists for the given subject") and nothing changes. With none,
    the registration succeeds for busctl's own connection, which ends at once, and polkit forgets an agent whose
    connection is gone. Nothing asks for a password meanwhile: no pkexec has been started by this window yet."""
    sid = session_id()
    if sid is None:
        return None
    busctl, gdbus = shutil.which("busctl"), shutil.which("gdbus")
    if busctl:
        argv = [busctl, "call", "--system", "--timeout=5", *POLKIT, "RegisterAuthenticationAgent", "(sa{sv})ss",
                "unix-session", "1", "session-id", "s", sid, "C", PROBE_PATH]
    elif gdbus:
        argv = [gdbus, "call", "--system", "--timeout", "5", "--dest", POLKIT[0], "--object-path", POLKIT[1],
                "--method", POLKIT[2] + ".RegisterAuthenticationAgent",
                "('unix-session', {'session-id': <'%s'>})" % sid, "C", PROBE_PATH]
    else:
        return None
    r = _run(argv, timeout=8)
    if r is None:
        return None
    if r.returncode == 0:
        return False
    if AGENT_EXISTS.lower() in (r.stderr + r.stdout).lower():
        return True
    return None


def identity(context):
    """Whose password pkttyagent asks for, from its lines before the question ("Authenticating as: root", or
    "Authenticating as: Jordi Relats (jordi)" where the administrators are a group): the user name, or None."""
    for line in reversed(context or []):
        m = re.match(r"^Authenticating as:\s*(.+?)\s*$", line)
        if m:
            who = m.group(1)
            inner = re.search(r"\(([^()]+)\)\s*$", who)
            return (inner.group(1) if inner else who).strip() or None
    return None


def choose(lines):
    """Where there are several administrators polkit asks which one first ("1.  Jordi Relats (jordi)"…): root if it is
    one of them, else the first. (the number, the user name), ("1", None) when there is no such list."""
    found = []
    for line in lines or []:
        m = IDENTITY.match(line)
        if m:
            who = m.group(2).strip()
            inner = re.search(r"\(([^()]+)\)\s*$", who)
            found.append((m.group(1), (inner.group(1) if inner else who).strip()))
    return next((x for x in found if x[1] == "root"), found[0] if found else ("1", None))


def desktop_name():
    """The desktop as people call it ("IceWM", "Sway"), or "" when it is not known."""
    known = {"icewm": "IceWM", "kde": "Plasma", "gnome": "GNOME", "xfce": "Xfce", "lxqt": "LXQt", "lxde": "LXDE",
             "mate": "MATE", "x-cinnamon": "Cinnamon", "cinnamon": "Cinnamon", "budgie": "Budgie", "sway": "Sway",
             "hyprland": "Hyprland", "openbox": "Openbox", "i3": "i3", "niri": "niri", "river": "river",
             "labwc": "labwc", "wayfire": "Wayfire", "enlightenment": "Enlightenment", "fluxbox": "Fluxbox",
             "windowmaker": "Window Maker", "awesome": "awesome", "bspwm": "bspwm", "qtile": "Qtile"}
    for var in ("XDG_CURRENT_DESKTOP", "XDG_SESSION_DESKTOP", "DESKTOP_SESSION"):
        raw = os.environ.get(var, "")
        for part in raw.split(":"):
            word = os.path.basename(part.strip()).lower()
            word = re.sub(r"[-_]session$", "", word)
            if word in known:
                return known[word]
    raw = os.environ.get("XDG_CURRENT_DESKTOP", "").split(":")[0].strip()
    return raw if re.fullmatch(r"[A-Za-z][A-Za-z0-9 ._-]{0,23}", raw) else ""


class TtyAgent(QObject):
    asked = Signal(str, list)  # the question ("Password: ") and the lines before it (the action, "Authenticating as")
    answered = Signal(bool)  # polkit's verdict after an answer: True when it was accepted
    failed = Signal(str)  # pkttyagent could not start, or ended on its own

    def __init__(self, parent=None):
        super().__init__(parent)
        self.proc = None
        self.master = None
        self.notifier = None
        self.registered = None  # (its notifier, the pipe, the terminal's other end) until pkttyagent is registered
        self.buf = ""
        self.context = []
        self.waiting = False  # a question is shown and not answered yet
        self._restarts = 0
        self._stopping = False

    # ------------------------------------------------------------ life
    def start(self):
        if self.proc is not None:
            return True
        exe, setsid = shutil.which("pkttyagent"), shutil.which("setsid")
        if not (exe and setsid):
            self.failed.emit("pkttyagent")
            return False
        master, slave = os.openpty()
        told, tell = os.pipe()
        # English, no colours: the window reads what it says
        env = dict(os.environ, LC_ALL="C", LANG="C", LANGUAGE="", TERM="dumb", NO_COLOR="1")
        try:
            # setsid --ctty: a session of its own whose controlling terminal is the pseudo-terminal (pkttyagent
            # opens /dev/tty); --process: only for this window's process. Not --fallback: with it, polkit asks the
            # session's own agent first when there is one (tested 02/12/2026: Plasma's dialog came up)
            self.proc = subprocess.Popen([setsid, "--ctty", exe, "--notify-fd", str(tell), "--process",
                                          str(os.getpid())], stdin=slave, stdout=slave, stderr=slave, env=env,
                                         close_fds=True, pass_fds=(tell,))
        except OSError as e:
            for fd in (master, slave, told, tell):
                os.close(fd)
            self.failed.emit(str(e))
            return False
        os.close(tell)
        n = QSocketNotifier(told, QSocketNotifier.Type.Read, self)
        n.activated.connect(self._registered)
        self.registered = (n, told, slave)
        os.set_blocking(master, False)
        self.master = master
        self.buf = ""
        self.context = []
        self.waiting = False
        self.notifier = QSocketNotifier(master, QSocketNotifier.Type.Read, self)
        self.notifier.activated.connect(self._read)
        return True

    def _registered(self):
        """pkttyagent has the terminal open and is registered (or it ended): no other program can open the terminal
        from now on (EBUSY). Until here any program of the same user could, as with the terminal of a sudo, and one
        that had it open already keeps it: only the desktop's own agent, which has no terminal, is better."""
        if self.registered is None:
            return
        n, told, slave = self.registered
        self.registered = None
        n.setEnabled(False)
        n.deleteLater()
        try:
            fcntl.ioctl(slave, termios.TIOCEXCL)
        except OSError:
            pass
        os.close(told)
        os.close(slave)

    def stop(self):
        """When the window closes."""
        self._stopping = True
        self._kill()

    def _kill(self):
        self._registered()
        if self.notifier is not None:
            self.notifier.setEnabled(False)
            self.notifier.deleteLater()
            self.notifier = None
        if self.proc is not None:
            try:
                self.proc.send_signal(signal.SIGTERM)
                self.proc.wait(timeout=2)
            except (OSError, subprocess.TimeoutExpired):
                try:
                    self.proc.kill()
                except OSError:
                    pass
            self.proc = None
        if self.master is not None:
            try:
                os.close(self.master)
            except OSError:
                pass
            self.master = None
        self.waiting = False

    def _restart_later(self):
        self._kill()
        if self._stopping or self._restarts >= 5:
            return
        self._restarts += 1
        QTimer.singleShot(300, self.start)

    # ------------------------------------------------------------ what it says
    def _read(self):
        try:
            data = os.read(self.master, 4096)
        except BlockingIOError:
            return
        except OSError:  # EIO: pkttyagent ended
            data = b""
        if not data:
            if not self._stopping:
                self.failed.emit(" ".join(self.context[-2:]))
            self._restart_later()
            return
        text = ANSI.sub("", data.decode("utf-8", "replace")).replace("\r", "")
        self.buf += text
        while "\n" in self.buf:
            line, self.buf = self.buf.split("\n", 1)
            self._line(line.strip())
        tail = self.buf.rstrip()
        if tail.endswith(":") and not self.waiting:
            self.buf = ""
            self._prompt(tail)

    def _line(self, line):
        if not line:
            return
        if line.startswith("==== AUTHENTICATING FOR"):
            self.context = [line]
            return
        if line.startswith("==== AUTHENTICATION COMPLETE"):
            self.context = []
            self.answered.emit(True)
            return
        if line.startswith("==== AUTHENTICATION FAILED") or line.startswith("==== AUTHENTICATION CANCELED"):
            self.context = []
            self.answered.emit(False)
            return
        self.context.append(line)
        self.context = self.context[-12:]

    def _prompt(self, prompt):
        if prompt.startswith("Choose identity"):
            number, who = choose(self.context)
            if who:  # it does not repeat whose password it asks for next
                self.context.append(f"Authenticating as: {who}")
            self._write(number + "\n")
            return
        self.waiting = True
        self.asked.emit(prompt, list(self.context))

    # ------------------------------------------------------------ the answer
    def _write(self, text):
        if self.master is None:
            return
        data = text.encode("utf-8")
        while data:
            try:
                n = os.write(self.master, data)
            except BlockingIOError:
                continue
            except OSError:
                return
            data = data[n:]

    def answer(self, password):
        self.waiting = False
        self._write(password + "\n")

    def cancel(self):
        """No answer: pkttyagent goes (polkit tells pkexec the request was dismissed, exit 126) and a new one is
        started for the next time."""
        self.waiting = False
        self._restarts = 0
        self._restart_later()
