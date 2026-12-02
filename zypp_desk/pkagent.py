# SPDX-License-Identifier: GPL-3.0-or-later
"""The administrator password when Zypp Desk is shown on another computer (02/12/2026).

A window of this computer shown elsewhere (the other computer opened it with waypipe: "Open its window") runs in an
SSH session. Plasma's agent of this computer is not there to ask for the password (it is on this computer's screen,
or nobody is logged in), so pkexec would end with "No authentication agent found".

This agent is pkttyagent (part of polkit), registered for this window's process only (--process): pkexec is started
by this window, so polkit asks this agent, and only for what this window starts. pkttyagent asks on a terminal: it
gets a pseudo-terminal of its own, the window reads the question there and shows its own (pages/remote.py,
ask_password), and writes the answer back. The password goes from the window to pkttyagent through that terminal
and is never written anywhere.
"""

import os
import re
import shutil
import signal
import subprocess

from PySide6.QtCore import QObject, QSocketNotifier, QTimer, Signal

ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
IDENTITY = re.compile(r"^\s*(\d+)[.:]\s+(.*)$")


def available():
    return bool(shutil.which("pkttyagent") and shutil.which("setsid"))


class TtyAgent(QObject):
    asked = Signal(str, list)  # the question ("Password: ") and the lines before it (the action, "Authenticating as")
    answered = Signal(bool)  # polkit's verdict after an answer: True when it was accepted
    failed = Signal(str)  # pkttyagent could not start, or ended on its own

    def __init__(self, parent=None):
        super().__init__(parent)
        self.proc = None
        self.master = None
        self.notifier = None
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
        # English, no colours: the window reads what it says
        env = dict(os.environ, LC_ALL="C", LANG="C", LANGUAGE="", TERM="dumb", NO_COLOR="1")
        try:
            # setsid --ctty: a session of its own whose controlling terminal is the pseudo-terminal (pkttyagent
            # opens /dev/tty); --process: only for this window's process. Not --fallback: with it, polkit asks the
            # session's own agent first when there is one (tested 02/12/2026: Plasma's dialog came up)
            self.proc = subprocess.Popen([setsid, "--ctty", exe, "--process", str(os.getpid())],
                                         stdin=slave, stdout=slave, stderr=slave, env=env, close_fds=True)
        except OSError as e:
            os.close(master)
            os.close(slave)
            self.failed.emit(str(e))
            return False
        os.close(slave)
        os.set_blocking(master, False)
        self.master = master
        self.buf = ""
        self.context = []
        self.waiting = False
        self.notifier = QSocketNotifier(master, QSocketNotifier.Type.Read, self)
        self.notifier.activated.connect(self._read)
        return True

    def stop(self):
        """When the window closes."""
        self._stopping = True
        self._kill()

    def _kill(self):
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
            # more than one administrator (wheel): root if it is one of them, else the first
            choice = "1"
            for line in self.context:
                m = IDENTITY.match(line)
                if m and re.search(r"\broot\b", m.group(2)):
                    choice = m.group(1)
                    break
            self._write(choice + "\n")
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
