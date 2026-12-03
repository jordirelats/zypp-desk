# SPDX-License-Identifier: GPL-3.0-or-later
"""Run commands that change the system, one after another, and stream their output.

zypper commands that need root go through pkexec and the helper (helper/zypp-desk-helper),
which only accepts zypper with a fixed list of subcommands, and a few other commands of its own
(ROOT_VERBS: signing keys, snapper, the Flatpak changes of the system installation…). polkit's
"auth_admin_keep" means the password is asked once and remembered for a few minutes. Other
commands (read-only zypper, the user's own Flatpak installation, fwupdmgr) run as the user.
"""

import codecs
import hashlib
import os
import re
import shlex
import tempfile

from PySide6.QtCore import QObject, QProcess, QProcessEnvironment, Signal

from . import HELPER_PATHS, host, tasks
from .i18n import _, user_lang

SUCCESS = {0, 100, 101, 102, 103, 106, 107}
PKEXEC_CANCELLED = {126, 127}

# zypper subcommands that work without root (they only read).
USER_SUBCOMMANDS = {"ps", "needs-rebooting", "lu", "list-updates", "lp", "list-patches", "se", "search",
                    "if", "info", "lr", "repos", "ll", "locks", "licenses", "versioncmp", "vcmp",
                    "targetos", "tos", "system-architecture", "patch-check", "pchk"}


# Commands of the helper other than zypper (they always run as root), and how each one is shown.
ROOT_VERBS = {
    "rpm-import": "rpm --import",
    "history": "cat /var/log/zypp/history",
    "key-remove": "rpmkeys --delete",
    "snapper-list": "snapper list",
    "snapper-status": "snapper status",
    "snapper-undo": "snapper undochange",
    "snapper-rollback": "snapper rollback",
    # History: a snapshot made by hand, and how many snapshots snapper keeps (the "root" configuration)
    "snapper-create": "snapper create",
    "snapper-get-config": "snapper get-config",
    "snapper-set-config": "snapper set-config",
    "zypp-conf": "zypp.conf",
    "download-ahead": "download-ahead",
    # the system installation of Flatpak, as root: the same password as zypper (txqueue.flatpak_steps)
    "flatpak-system": "flatpak",
}
# Programs that run as the user (fwupd asks for the password itself, through polkit).
USER_PROGRAMS = {"flatpak", "fwupdmgr"}
# Root steps the helper runs as its child and stops when it reads the line "stop" ("Stop now"): it sends them SIGINT.
STOPPABLE_ROOT = {"zypper", "flatpak-system"}
# Exit codes of a step that "Stop now" reached: zypper's "interrupted" (105), a child killed by SIGINT (130 from the
# helper, -1 here), 2. flatpak ends at once on SIGINT with its own code 1 (its handler shows the cursor and exits).
STOPPED_CODES = {105, 130, -1, 2}
FLATPAK_PROGRAMS = {"flatpak", "flatpak-system"}
# what polkit's own agent (pkexec's, on the terminal of the other computer) says: hidden, the window asks instead
ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
IDENTITY = re.compile(r"^\s*(\d+)[.:]\s+(.*)$")


def ngettext_files(n):
    from .i18n import ngettext
    return ngettext("Copying {n} file of this computer to {computer}…", "Copying {n} files of this computer to "
                    "{computer}…", n).format(n=n, computer=host.name())


def local_files(args):
    """The arguments that are files of this computer under your home or the temporary folder (a key that was
    downloaded, an .rpm you opened…). A window that looks after another computer copies them there first."""
    roots = [os.path.realpath(os.path.expanduser("~")), os.path.realpath(tempfile.gettempdir())]
    out = []
    for a in args:
        if isinstance(a, str) and os.path.isabs(a) and os.path.isfile(a):
            r = os.path.realpath(a)
            if any(r.startswith(x + os.sep) for x in roots) and a not in out:
                out.append(a)
    return out


def upload_files(paths):
    """Copy files of this computer to ~/.cache/zypp-desk/uploads/<their hash>/ on the other one (readable only by
    you there; root reads them). {path here: path there}."""
    home = host.run(["sh", "-c", 'printf %s "$HOME"'], capture_output=True, text=True, timeout=60).stdout.strip()
    if not home.startswith("/"):
        raise OSError(_("The home folder on {computer} could not be found.").format(computer=host.name()))
    mapping = {}
    for p in paths:
        h = hashlib.sha256()
        with open(p, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        folder = f"{home}/.cache/zypp-desk/uploads/{h.hexdigest()[:16]}"
        dest = f"{folder}/{os.path.basename(p)}"
        with open(p, "rb") as f:
            r = host.run(["sh", "-c", 'umask 077 && mkdir -p -- "$1" && cat > "$2" && sha256sum -- "$2"', "sh", folder,
                          dest], stdin=f, capture_output=True, timeout=3600)
        if r.returncode != 0:
            raise OSError((r.stderr or b"").decode("utf-8", "replace").strip() or f"exit {r.returncode}")
        # what arrived is what was read here (a file that changed meanwhile is not installed)
        if (r.stdout or b"").split()[:1] != [h.hexdigest().encode()]:
            raise OSError(_("{file} changed while it was copied.").format(file=os.path.basename(p)))
        mapping[p] = dest
    return mapping


_RPM_MAJOR = None


def rpm_major():
    """rpm's major version (4 or 6): rpm 6 names keys by fingerprint, rpm 4 by the gpg-pubkey version-release."""
    global _RPM_MAJOR
    if _RPM_MAJOR is None:
        import re
        import subprocess
        try:  # the rpm of the computer this window looks after (host.py)
            out = host.run(["rpm", "--version"], capture_output=True, text=True, timeout=10).stdout
            m = re.search(r"(\d+)\.", out)
            _RPM_MAJOR = int(m.group(1)) if m else 4
        except (OSError, subprocess.SubprocessError):
            _RPM_MAJOR = 4
    return _RPM_MAJOR


_HELPER_THERE = {}  # the helper of the other computer (a window with --remote): looked for once


def helper_path():
    """The helper of the computer this window looks after (host.py)."""
    if not host.is_remote():
        return next((p for p in HELPER_PATHS if os.path.exists(p)), None)
    dest = host.target()["dest"]
    if dest not in _HELPER_THERE:
        try:
            _HELPER_THERE[dest] = next((p for p in HELPER_PATHS if host.exists(p)), None)
        except OSError:
            return None  # not reachable now: look again next time
    return _HELPER_THERE[dest]


def helper_version(path=None):
    """The version written in the installed helper (its line VERSION = "x.y.z"), or None when it has none
    (helpers older than 0.4.1) or cannot be read. The file is readable by everyone."""
    path = path or helper_path()
    if not path:
        return None
    try:
        text = host.read_text(path, errors="replace")[:256 * 1024]
    except OSError:
        return None
    m = re.search(r"""^VERSION\s*=\s*["']([^"'\s]+)["']""", text, re.MULTILINE)
    return m.group(1) if m else None


def zypper_subcommand(args):
    """First argument that is not a global option (skips values of options that take one)."""
    takes_value = {"-c", "--config", "--userdata", "-s", "--table-style", "-p", "--plus-repo",
                   "--plus-content", "--releasever", "-R", "--root", "--installroot", "-D", "--reposd-dir",
                   "-C", "--cache-dir", "--raw-cache-dir", "--solv-cache-dir", "--pkg-cache-dir", "--servicesd-dir"}
    skip = False
    for a in args:
        if skip:
            skip = False
            continue
        if a in takes_value:
            skip = True
            continue
        if a.startswith("-"):
            continue
        return a
    return ""


class Step:
    """One command. 'cond' is 'always' (like ';') or 'success' (like '&&')."""

    def __init__(self, program, args, *, cond="success", root=None, lang=None, capture=False, label=None,
                 strict=False, shown=None, phase=None):
        self.program = program  # "zypper", a USER_PROGRAMS entry or a ROOT_VERBS entry
        self.args = list(args)
        self.cond = cond
        # strict: only exit code 0 counts as success, as in a shell ('&&' in routines). Otherwise zypper's
        # informational codes (100-107: updates available, restart needed, a repository skipped…) also do.
        self.strict = strict
        if root is None:
            root = program in ROOT_VERBS or (
                program == "zypper" and zypper_subcommand(self.args) not in USER_SUBCOMMANDS)
        self.root = root
        self.lang = lang or user_lang()
        self.capture = capture
        self.shown = shown  # what the command looks like, when the helper turns the arguments into another one
        # the name of its piece in the bar of the "working" band (pages/workstrip.py): a page that runs a job in
        # parts names them ("Part 2"); None: the band names it by what it does
        self.phase = phase
        self.label = label or self.display()
        self.state = "pending"  # pending, running, done, failed, skipped
        self.code = None
        self._chunks = []

    @property
    def output(self):
        return "".join(self._chunks)

    @output.setter
    def output(self, text):
        self._chunks = [text] if text else []

    def display(self):
        if self.shown:
            return self.shown
        a = self.args
        if self.program in ("snapper-status", "snapper-undo") and len(a) == 2:
            return f"{ROOT_VERBS[self.program]} {a[0]}..{a[1]}"
        if self.program == "snapper-list":  # with or without the used space: the same list
            return ROOT_VERBS[self.program]
        if self.program == "snapper-create" and len(a) == 1:  # no cleanup algorithm: kept until deleted
            return f"{ROOT_VERBS[self.program]} --type single --description {shlex.quote(a[0])}"
        if self.program == "zypp-conf":
            if a == ["--reset"]:
                return "rm /etc/zypp/zypp.conf.d/50-zypp-desk.conf"
            return "/etc/zypp/zypp.conf.d/50-zypp-desk.conf ← " + " ".join(shlex.quote(x) for x in a)
        if self.program == "download-ahead":
            flag = "/etc/zypp-desk/download-ahead"
            return f"touch {flag}" if a == ["on"] else f"rm {flag}"
        prog = ROOT_VERBS.get(self.program, self.program)
        return " ".join([prog, *(shlex.quote(x) for x in a)])


class Runner(QObject):
    step_started = Signal(int)
    step_finished = Signal(int, int)
    output = Signal(str)
    # every piece of output of the running step, also of a step whose output is kept for the window (capture): the
    # "working" band reads zypper's counts from it, and knows the command is alive
    activity = Signal(str)
    note = Signal(str, str)  # text, kind (info, error, prompt)
    finished = Signal(bool)
    # a window that looks after another computer: pkexec there asks for the root password (answer_password)
    password_needed = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.steps = []
        self.proc = None
        self.index = -1
        self.last_ok = True
        self.stop_requested = False
        self._user_stop = False
        self.stopped = False  # after a run: you asked to stop, and some steps did not run
        self.stop_sent = False  # "Stop now" reached the running step
        self._decoder = None
        self._tty = False  # the running step runs on the other computer, with its terminal (host.ssh_argv)
        self._pending = ""
        self._auth = False  # inside what pkexec's agent says there
        self._auth_lines = []
        self._auth_failed = False
        self._auth_cancelled = False
        self._asking = False

    @property
    def busy(self):
        return self.proc is not None

    @property
    def waiting_password(self):
        """On the other computer: pkexec there is asking for the root password (the window asks it)."""
        return bool(self._tty and (self._auth or self._asking))

    def run(self, steps):
        if self.busy:
            return False
        self.steps = list(steps)
        self.index = -1
        self.last_ok = True
        self.stop_requested = False
        self._user_stop = False
        self.stopped = False
        self.stop_sent = False
        self._next()
        return True

    def stop_now(self):
        """"Stop now": zypper finishes the package it is installing or removing and does no more; flatpak stops at
        once; the steps after it do not run. A zypper or flatpak step as root gets the line "stop" on its input (the
        helper sends it SIGINT); a step as the user gets SIGINT; any other step (a key import, snapper) ends as it
        is and nothing after it runs. True when the running step was asked to stop at once."""
        self.stop_after_current()
        if self.proc is None or not (0 <= self.index < len(self.steps)):
            return False
        st = self.steps[self.index]
        if st.root and st.program in STOPPABLE_ROOT:
            self.proc.write(b"stop\n")
            self.stop_sent = True
            return True
        if not st.root and self._tty:  # on the other computer: Ctrl+C on its terminal
            self.proc.write(b"\x03")
            self.stop_sent = True
            return True
        if not st.root:
            import signal
            pid = self.proc.processId()
            if pid:
                try:
                    os.kill(pid, signal.SIGINT)
                    self.stop_sent = True
                    return True
                except OSError:
                    pass
        return False

    def stop_after_current(self):
        """"Stop after this step": the step that runs now ends, the next ones do not run, and the run does not
        count as finished well."""
        self.stop_requested = True
        self._user_stop = True

    def _next(self):
        self.index += 1
        while self.index < len(self.steps):
            st = self.steps[self.index]
            if self.stop_requested:
                st.state = "skipped"
                if self._user_stop:
                    self.stopped = True
                    self.note.emit(_("Not run (stopped): {cmd}").format(cmd=st.display()), "info")
            elif st.cond == "success" and not self.last_ok:
                st.state = "skipped"
                self.note.emit(_("Skipped (the previous step failed): {cmd}").format(cmd=st.display()), "info")
            else:
                self._start(st)
                return
            self.step_finished.emit(self.index, -1)
            self.index += 1
        ok = all(s.state in ("done", "skipped") for s in self.steps) and any(s.state == "done" for s in self.steps)
        ok = ok and not any(s.state == "failed" for s in self.steps) and not self.stopped
        self.finished.emit(ok)

    def _start(self, st):
        st.state = "running"
        st.output = ""
        self._decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self.proc = QProcess(self)
        self.proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        # Nobody can type into the child. zypper reads its answers from the terminal, and without one it gives
        # up ("cannot read input", exit 4): every zypper step that can ask a question must carry -n (the queue
        # and the routines add it). The null device only makes sure nothing waits for ever.
        # A root step keeps a pipe: the helper reads "stop" there ("Stop now") and gives zypper /dev/null itself.
        # A step on the other computer keeps one too: it is its terminal there (the password, "stop", Ctrl+C).
        self._tty = False
        if not st.root and not host.is_remote():
            self.proc.setStandardInputFile(QProcess.nullDevice())
        self.proc.readyReadStandardOutput.connect(self._read)
        self.proc.finished.connect(self._done)
        self.proc.errorOccurred.connect(self._error)
        self.step_started.emit(self.index)
        self.note.emit(("# " if st.root else "$ ") + st.display(), "prompt")
        if host.is_remote():
            files = local_files(st.args)
            if files:
                self.note.emit(ngettext_files(len(files)), "info")
                proc = self.proc
                tasks.run_async(upload_files, files,
                                on_done=lambda r, e, st=st, proc=proc: self._launch_remote(st, proc, r, e))
            else:
                self._launch_remote(st, self.proc, {}, None)
            return
        if st.root:
            helper = helper_path()
            if not helper:
                self.note.emit(_("The helper that runs zypper as root is not installed. Run install.sh first."),
                               "error")
                self.proc = None
                st.state, st.code, self.last_ok = "failed", -1, False
                self.step_finished.emit(self.index, -1)
                self._next()
                return
            if st.program != "zypper" and st.program not in ROOT_VERBS:
                raise ValueError(f"not a helper command: {st.program}")
            verb = st.program
            self.proc.start("/usr/bin/pkexec", [helper, "--lang", st.lang, verb, *st.args])  # not a pkexec earlier in PATH
        else:
            env = QProcessEnvironment.systemEnvironment()
            env.insert("LANG", st.lang)
            env.insert("LC_ALL", st.lang)
            env.insert("COLUMNS", "120")
            self.proc.setProcessEnvironment(env)
            self.proc.start(st.program, st.args)

    def _fail_now(self, text):
        """The step cannot start (on the other computer): it fails, and the run goes on as after a failure."""
        st = self.steps[self.index]
        self.note.emit(text, "error")
        if self.proc is not None:
            self.proc.deleteLater()
        self.proc = None
        st.state, st.code, self.last_ok = "failed", -1, False
        self.step_finished.emit(self.index, -1)
        self._next()

    def _launch_remote(self, st, proc, mapping, error):
        """Start a step on the other computer (a window with --remote): ssh -tt, the helper through pkexec there for
        a root step. The files of this computer it names were copied there first (mapping)."""
        if proc is not self.proc or self.proc is None:
            return  # the run ended meanwhile
        if error is not None:
            self._fail_now(_("The files could not be copied to {computer}: {error}").format(
                computer=host.name(), error=error))
            return
        args = [mapping.get(a, a) for a in st.args]
        self._tty = True
        self._pending = ""
        self._auth = self._auth_failed = self._auth_cancelled = self._asking = False
        self._auth_lines = []
        if st.root:
            helper = helper_path()
            if not helper:
                self._fail_now(_("Zypp Desk is not installed on {computer}: its administrator commands go through "
                                 "Zypp Desk's helper there.").format(computer=host.name()))
                return
            if st.program != "zypper" and st.program not in ROOT_VERBS:
                raise ValueError(f"not a helper command: {st.program}")
            # pkexec in English: the window reads its question ("Password:")
            argv = host.ssh_argv(["/usr/bin/pkexec", helper, "--lang", st.lang, st.program, *args],
                                 env={"LC_ALL": "C", "LANG": "C"}, tty=True)
        else:
            argv = host.ssh_argv([st.program, *args], env={"LANG": st.lang, "LC_ALL": st.lang, "COLUMNS": "120"},
                                 tty=True)
        self.proc.start(argv[0], argv[1:])

    def answer_password(self, password):
        """The answer to password_needed: it goes to pkexec's question on the other computer's terminal (its echo is
        off there), and nowhere else."""
        self._asking = False
        if self.proc is not None:
            self.proc.write((password + "\n").encode("utf-8"))

    def cancel_password(self):
        """No answer: Ctrl+D ends the question there (polkit: not authorized), and the step stops. If it is still
        waiting a few seconds later, the connection of this step is cut (pkexec there ends with it)."""
        self._asking = False
        self._auth_cancelled = True
        proc = self.proc
        if proc is None:
            return
        proc.write(b"\x04")

        def cut():
            if proc is self.proc and self._auth and proc.state() != QProcess.ProcessState.NotRunning:
                proc.kill()
        from PySide6.QtCore import QTimer
        QTimer.singleShot(3000, self, cut)

    def _polkit_line(self, line):
        """True for a line of pkexec's agent on the other computer, which is not shown."""
        s = line.strip()
        if s.startswith("==== AUTHENTICATING FOR"):
            self._auth = True
            self._auth_lines = []
            return True
        if s.startswith("==== AUTHENTICATION COMPLETE"):
            self._auth = False
            return True
        if s.startswith("==== AUTHENTICATION FAILED") or s.startswith("==== AUTHENTICATION CANCELED"):
            self._auth = False
            self._auth_failed = True
            return True
        if self._auth:
            self._auth_lines.append(s)
            return True
        if self.stop_sent and s == "stop":  # the echo of "Stop now" on that terminal
            return True
        return False

    def _filter_tty(self, text):
        """The output of a step on the other computer: without pkexec's question and its lines, which go to
        password_needed instead."""
        buf = self._pending + ANSI.sub("", text).replace("\r\n", "\n")
        self._pending = ""
        out = []
        while "\n" in buf:
            line, buf = buf.split("\n", 1)
            if not self._polkit_line(line):
                out.append(line + "\n")
        if buf:
            head = buf.lstrip()
            if self._auth or head.startswith("=") or head.startswith("Password") or not head:
                tail = buf.rstrip()
                if self._auth and tail.endswith(":") and not self._asking:
                    if tail.strip().startswith("Choose identity"):
                        choice = "1"
                        for ln in self._auth_lines:
                            m = IDENTITY.match(ln)
                            if m and re.search(r"\broot\b", m.group(2)):
                                choice = m.group(1)
                                break
                        if self.proc is not None:
                            self.proc.write((choice + "\n").encode())
                    else:
                        self._asking = True
                        self.password_needed.emit(tail.strip())
                else:
                    self._pending = buf  # wait for the rest of the line
            else:
                out.append(buf)
        return "".join(out)

    def _read(self):
        data = bytes(self.proc.readAllStandardOutput())
        text = self._decoder.decode(data)
        if self._tty:
            text = self._filter_tty(text)
            if not text:
                return
        st = self.steps[self.index]
        st._chunks.append(text)
        if not st.capture:
            self.output.emit(text)
        self.activity.emit(text)

    def _error(self, err):
        if err == QProcess.ProcessError.FailedToStart:
            st = self.steps[self.index]
            self.note.emit(_("Could not start {prog}.").format(prog=st.program), "error")
            self.proc.deleteLater()
            self.proc = None
            st.state, st.code, self.last_ok = "failed", -1, False
            self.step_finished.emit(self.index, -1)
            self._next()

    def _done(self, code, status):
        if self.proc is None:
            return
        self._read()
        st = self.steps[self.index]
        tail = self._decoder.decode(b"", final=True)
        if self._tty:
            tail = self._filter_tty(tail) + (self._pending if not self._auth else "")
            self._pending = ""
        if tail:
            st._chunks.append(tail)
            if not st.capture:
                self.output.emit(tail)
            self.activity.emit(tail)
        if status == QProcess.ExitStatus.CrashExit:
            code = -1
        st.code = code
        if st.program == "zypper" and not st.strict:
            ok = code in SUCCESS
        elif st.program == "fwupdmgr":
            ok = code in (0, 2)  # 2: nothing to do (no new firmware); also in a routine, where '&&' wants 0
        else:
            ok = code == 0
        remote_auth = self._tty and st.root and (self._auth_cancelled or self._auth_failed)
        if self._tty and code == 255 and not remote_auth:  # ssh's own code: the connection, not the command
            self.note.emit(_("The connection with {computer} was lost.").format(computer=host.name()), "error")
            ok = False
            self.stop_requested = True
        elif self._tty and self._auth_failed and not self._auth_cancelled:
            self.note.emit(_("{computer} did not accept the password: nothing was changed by this step.").format(
                computer=host.name()), "error")
            ok = False
            self.stop_requested = True
            code = st.code = 127
        elif st.root and (code in PKEXEC_CANCELLED or remote_auth):
            self.note.emit(_("Authentication was cancelled or refused: nothing was changed by this step."), "error")
            ok = False
            self.stop_requested = True  # do not ask for the password again for the next steps
            code = code if code in PKEXEC_CANCELLED else 126
            st.code = code
        st.state = "done" if ok else "failed"
        self.last_ok = ok
        stopped_codes = STOPPED_CODES | ({1} if st.program in FLATPAK_PROGRAMS else set())
        if self.stop_sent and code in stopped_codes:  # stopped as you asked: say it plainly, not as an error
            self.stopped = True
            if st.program == "zypper":
                self.note.emit(_("Stopped as you asked: what was already done stays done, and nothing more was "
                                 "done. “Undo…” can put it back."), "info")
            else:  # "Undo…" only puts back packages (operations.py)
                self.note.emit(_("Stopped as you asked: what was already done stays done, and nothing more was "
                                 "done."), "info")
        elif not ok and code not in PKEXEC_CANCELLED and not (self._tty and (code == 255 or remote_auth)):
            if st.program == "zypper":
                self.note.emit(_("Exit code {code}: {meaning}").format(
                    code=code, meaning=exit_meaning(code, zypper_subcommand(st.args))), "error")
            else:  # the meanings above are zypper's; other programs (rpm-import, flatpak) print their own reason
                self.note.emit(_("The command ended with exit code {code}.").format(code=code), "error")
        self.proc.deleteLater()
        self.proc = None
        self._tty = False
        self.step_finished.emit(self.index, code)
        self._next()


# zypper subcommands by what they work on: some exit codes mean something else for each group
_REFRESH = {"refresh", "ref", "refresh-services", "refs"}
_REPOS = {"addrepo", "ar", "removerepo", "rr", "renamerepo", "nr", "modifyrepo", "mr", "addservice", "as",
          "modifyservice", "ms", "removeservice", "rs"}
_LOCKS = {"addlock", "al", "removelock", "rl", "cleanlocks", "cl"}
_PACKAGES = {"install", "in", "remove", "rm", "source-install", "si", "download", "source-download"}


def exit_meaning(code, sub=""):
    """What zypper's exit code means, for the subcommand that ended with it (see 'man zypper', EXIT CODES)."""
    if code == 4 and sub in _REFRESH:
        return _("a repository could not be refreshed: it does not answer, or what it sent could not be read "
                 "or checked")
    if code == 4 and sub in _REPOS:
        return _("the repositories could not be changed: zypper's message above says why")
    if code == 4 and sub in _LOCKS:
        return _("the locks could not be changed: zypper's message above says why")
    if code == 104 and sub in _PACKAGES:
        return _("a package that was asked for was not found")
    meanings = {
        1: _("unexpected error"),
        2: _("wrong syntax"),
        3: _("invalid arguments"),
        4: _("problem reported by libzypp (dependencies, signatures…)"),
        5: _("root privileges are required"),
        6: _("no repositories are defined"),
        7: _("another program is using zypper (perhaps Zypp Desk's own refresh in the background, or zypper in "
             "a terminal): try again in a moment"),
        8: _("commit error: some packages could not be installed or removed"),
        100: _("updates are available"),
        101: _("security updates are available"),
        102: _("the computer must be restarted"),
        103: _("zypper itself was updated: run the command again"),
        104: _("nothing matched"),
        105: _("interrupted"),
        106: _("some repositories could not be refreshed"),
        107: _("an RPM scriptlet failed"),
    }
    return meanings.get(code, _("see 'man zypper', EXIT CODES"))
