# SPDX-License-Identifier: GPL-3.0-or-later
"""A program whose input and output are one unnamed socket: every root step (pkexec and the helper), and ssh when a
step runs on the other computer.

The answer to polkit's question goes through its input. The pipes of a QProcess can be opened by any other program of
the same user (/proc/<pid>/fd/0): it could read that answer, or write to the output what looks like the question. A
socket cannot be opened that way (as in adminsession.Session). The same goes for the words the window says to a batch
of root steps ("go", "skip": which of the steps that were authorized run) and for the lines the helper answers with.

It has the part of QProcess that Runner uses. Start it from the window's thread."""
import os
import signal
import socket
import subprocess

from PySide6.QtCore import QObject, QProcess, QSocketNotifier, QTimer, Signal


class SocketProcess(QObject):
    readyReadStandardOutput = Signal()
    finished = Signal(int, QProcess.ExitStatus)
    errorOccurred = Signal(QProcess.ProcessError)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._proc = self._sock = self._reads = self._dies = self._pidfd = None
        self._data = b""
        self._state = QProcess.ProcessState.NotRunning

    def start(self, program, args):
        ours, theirs = socket.socketpair()  # both close on exec: no other program the window starts keeps them open
        try:
            self._proc = subprocess.Popen([program, *args], stdin=theirs, stdout=theirs, stderr=theirs)
        except OSError:
            ours.close()
            QTimer.singleShot(0, self, lambda: self.errorOccurred.emit(QProcess.ProcessError.FailedToStart))
            return
        finally:
            theirs.close()
        self._sock = ours
        self._state = QProcess.ProcessState.Running
        self._reads = QSocketNotifier(ours.fileno(), QSocketNotifier.Type.Read, self)
        self._reads.activated.connect(self._readable)
        # its end, also when something it left behind (ssh's shared connection) keeps the socket open
        self._pidfd = os.pidfd_open(self._proc.pid)
        self._dies = QSocketNotifier(self._pidfd, QSocketNotifier.Type.Read, self)
        self._dies.activated.connect(self._died)

    def state(self):
        return self._state

    def processId(self):
        return self._proc.pid if self._proc is not None else 0

    def write(self, data):
        if self._sock is None:
            return -1
        try:
            self._sock.sendall(data)
        except OSError:
            return -1
        return len(data)

    def kill(self):
        self._signal(signal.SIGKILL)

    def terminate(self):
        self._signal(signal.SIGTERM)

    def _signal(self, sig):
        if self._state != QProcess.ProcessState.NotRunning:
            try:
                self._proc.send_signal(sig)
            except OSError:
                pass

    def readAllStandardOutput(self):
        data, self._data = self._data, b""
        return data

    def _take(self, limit=None):
        """What there is to read now (up to limit); False at its end."""
        got = 0
        while limit is None or got < limit:
            try:
                piece = self._sock.recv(65536, socket.MSG_DONTWAIT)
            except BlockingIOError:
                return True
            except OSError:
                return False
            if not piece:
                return False
            self._data += piece
            got += len(piece)
        return True

    def _readable(self):
        if self._sock is None:
            return
        if not self._take(1 << 20):  # the rest at the next turn: the window goes on
            self._reads.setEnabled(False)
        if self._data:
            self.readyReadStandardOutput.emit()

    def _died(self):
        if self._sock is None:
            return
        self._dies.setEnabled(False)
        self._reads.setEnabled(False)
        code = self._proc.wait()
        self._take()
        self._sock.close()
        os.close(self._pidfd)
        self._sock = self._pidfd = None
        self._state = QProcess.ProcessState.NotRunning
        crashed = code < 0
        self.finished.emit(-code if crashed else code,
                           QProcess.ExitStatus.CrashExit if crashed else QProcess.ExitStatus.NormalExit)
