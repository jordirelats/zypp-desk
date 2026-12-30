# SPDX-License-Identifier: GPL-3.0-or-later
"""Run commands that change the system, one after another, and stream their output.

zypper commands that need root go through pkexec and the helper (helper/zypp-desk-helper),
which only accepts zypper with a fixed list of subcommands, and a few other commands of its own
(ROOT_VERBS: signing keys, snapper, the Flatpak changes of the system installation…). Its first argument is the
mode, which picks polkit's action: run, where the password is remembered a few minutes for the user at the
computer only, for the usual changes; trust (trust.py), where it is asked every time, for everything else. Files
a zypper step names go with their SHA-256 (--file): the helper copies them as root and checks them. Root steps
next to each other go to the helper together, with one password, when one of them would ask every time, and on
another computer, where every call asks (batch_end); each one still shows, ends and counts as itself. With the
administrator session (adminsession.py: what Settings says, STATE.mode) none of that is needed: the first root step
opens it, with one password, and every root step goes through it, one by one, until it closes. Other
commands (read-only zypper, the user's own Flatpak installation, fwupdmgr) run as the user.
"""

import codecs
import hashlib
import os
import re
import shlex
import tempfile
import time

from PySide6.QtCore import QObject, QProcess, QProcessEnvironment, QTimer, Signal

from . import HELPER_PATHS, adminsession, host, pkagent, tasks, trust, unanswered
from .i18n import _, message_env, user_lang
from .sockproc import SocketProcess

SUCCESS = {0, 100, 101, 102, 103, 106, 107}
# zypper did its work, and says something else: restart (102), run it again (103), a repository did not answer (106), the
# script of a package failed (107). A shell's '&&' would stop at them (routine.info_exit)
WORK_DONE = {102, 103, 106, 107}
MAX_FILES = 200  # files in one command (the helper's own limit, MAX_FILES)
# The helper's first line on a terminal (another computer): after it, no output is taken for polkit's question.
HELPER_MARK = "==== ZYPP DESK HELPER STARTED ===="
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
    # the timer that refreshes the lists every few hours: the package does not turn it on by itself
    "refresh-timer": "systemctl enable/disable --now zypp-desk-refresh.timer",
    # the system installation of Flatpak, as root: the same password as zypper (txqueue.flatpak_steps)
    "flatpak-system": "flatpak",
    # the mirrors that were too slow or did not have today's files, out of libzypp's cached lists (mirrors.py)
    "mirrors-drop": "mirrors-drop",
    # the repository of the programs from the web, which only root can write (webkeep.py): the files to keep in it
    "web-keep": "web-keep",
}
# the helper commands that take files of the user, each one named with its SHA-256 (--file)
FILE_VERBS = {"zypper", "web-keep"}
# Programs that run as the user (fwupd asks for the password itself, through polkit).
USER_PROGRAMS = {"flatpak", "fwupdmgr"}
# Root steps the helper runs as its child and stops when it reads the line "stop" ("Stop now"): it sends them SIGINT.
STOPPABLE_ROOT = {"zypper", "flatpak-system"}
# Exit codes of a step that "Stop now" reached: zypper's "interrupted" (105), a child killed by SIGINT (130 from the
# helper, -1 here), 2. flatpak ends at once on SIGINT with its own code 1 (its handler shows the cursor and exits).
STOPPED_CODES = {105, 130, -1, 2}
FLATPAK_PROGRAMS = {"flatpak", "flatpak-system"}
MAX_BATCH = 64  # steps in one call of the helper (its MAX_STEPS)
# A download with a minimum speed (Step.min_speed) that stopped because every server stayed slower: zypper's exit
# code then (the commit was given up: nothing was installed), and what libzypp says, in any language (curl's
# "timeout" code, 28: the minimum speed, or a server that does not answer at all)
SLOW_EXIT = 8
SLOW_RE = re.compile(r"\bCurl error (\(28\)|28\b)|Operation too slow")
MIN_SPEED_HELPER = (1, 3, 0)  # the first helper that takes --min-speed
KEEP_AUTO_HELPER = (2, 1, 0)  # the first helper that takes --keep-auto
SESSION_HELPER = (2, 3, 0)  # the first helper with sessions (adminsession.py)
# what polkit's own agent (pkexec's, on the terminal of the other computer) says: hidden, the window asks instead
ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")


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


def changed_since_checked(path):
    """The error of a file whose SHA-256 is not the one Zypp Desk checked (a downloaded program, its signature)."""
    return OSError(_("{file} changed after it was checked, so it is not installed. Take it out of the prepared "
                     "changes and download it again.").format(file=path))


def upload_files(paths, expected=None):
    """Copy files of this computer to ~/.cache/zypp-desk/uploads/<their hash>/ on the other one (readable only by
    you there; the helper copies them again as root). ({path here: path there}, {path there: its SHA-256}).
    expected: {path: SHA-256} of the files that were checked before (expected_files)."""
    home = host.run(["sh", "-c", 'printf %s "$HOME"'], capture_output=True, text=True, errors="replace", timeout=60).stdout.strip()
    if not home.startswith("/"):
        raise OSError(_("The home folder on {computer} could not be found.").format(computer=host.name()))
    mapping, hashes = {}, {}
    for p in paths:
        h = hashlib.sha256()
        with open(p, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        if expected and p in expected and expected[p] != h.hexdigest():
            raise changed_since_checked(p)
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
        hashes[dest] = h.hexdigest()
    return mapping, hashes


def file_sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def expected_files(step):
    """{path: SHA-256} of the files of a queue step that Zypp Desk checked before (a downloaded program: its
    SHA-256 and its signature were checked then, and again at Apply): the helper gets that SHA-256, so a file
    changed since then is not installed."""
    out = {}
    for a in getattr(step, "actions", None) or ():
        want = (getattr(a, "opts", None) or {}).get("sha256")
        target = getattr(a, "target", None)
        if want and isinstance(target, str) and os.path.isabs(target):
            out[target] = want
    return out


def _file_parts(args):
    """The arguments (or values after '=') that are absolute paths, as the helper looks at them."""
    out = []
    for a in args:
        if not isinstance(a, str):
            continue
        if os.path.isabs(a):
            out.append(a)
        else:
            name, eq, value = a.partition("=")
            if eq and a.startswith("-") and os.path.isabs(value):
                out.append(value)
    return out


def files_here(args, expected=None):
    """{path: SHA-256} of the arguments of a zypper step that are files of this computer that others than root can
    change (an .rpm, a .repo file). The helper copies each one as root and checks that SHA-256 (--file): zypper
    reads what was checked here. A file only root can change (zypper rm /usr/bin/x) is left as it is, as the helper
    does (trust.root_safe). expected: the SHA-256 Zypp Desk checked before (expected_files): a file that is not
    that any more, or that is not there now, is refused (it could come back changed while zypper works)."""
    out = {}
    if sum(1 for a in set(_file_parts(args)) if a.endswith(".rpm")) > MAX_FILES:  # said before the password
        raise ValueError(_("Zypp Desk installs {n} files at once at most: put them in a folder and add it in Sources as a "
                           "repository.").format(n=MAX_FILES))
    for a in _file_parts(args):
        if expected and a in expected and not os.path.isfile(a):
            raise changed_since_checked(a)
        if a in out or not os.path.isfile(a) or trust.root_safe(os.path.realpath(a)):
            continue
        digest = file_sha256(a)
        if expected and a in expected and expected[a] != digest:
            raise changed_since_checked(a)
        out[a] = digest
    return out


def files_there(args, expected=None):
    """The same for a window that looks after another computer: files of this computer are copied there first
    (upload_files), and every other argument that is a file there, that others than root can change, is hashed
    there. ({path here: path there}, {path there: SHA-256})."""
    mine = local_files(args)
    mapping, hashes = upload_files(mine, expected) if mine else ({}, {})
    for a in _file_parts(args):
        there = mapping.get(a, a)
        if expected and a in expected and there not in hashes and not host.isfile(there):
            raise changed_since_checked(a)
        if there in hashes or not host.isfile(there):
            continue
        if trust.root_safe(host.realpath(there), lstat=lambda p: host.stat(p, follow_symlinks=False)):
            continue
        r = host.run(["sh", "-c", 'test -f "$1" && sha256sum -- "$1"', "sh", there], capture_output=True,
                     text=True, errors="replace", timeout=3600)
        digest = (r.stdout or "").split()[:1] if r.returncode == 0 else []
        if digest and re.fullmatch(r"[0-9a-f]{64}", digest[0]):
            if expected and a in expected and expected[a] != digest[0]:
                raise changed_since_checked(a)
            hashes[there] = digest[0]
    return mapping, hashes


def file_args(hashes):
    """The helper's --file arguments."""
    out = []
    for path, digest in hashes.items():
        out += ["--file", f"{digest}:{path}"]
    return out


_RPM_MAJOR = None


def rpm_major():
    """rpm's major version (4 or 6): rpm 6 names keys by fingerprint, rpm 4 by the gpg-pubkey version-release."""
    global _RPM_MAJOR
    if _RPM_MAJOR is None:
        import re
        import subprocess
        try:  # the rpm of the computer this window looks after (host.py)
            out = host.run(["rpm", "--version"], capture_output=True, text=True, errors="replace", timeout=10).stdout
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


def helper_too_old(path, version=None):
    """True when the installed helper is older than 1.0.0: it does not take the mode as its first argument (polkit
    would only ask for the password for the helper to refuse the step). A version that cannot be read as numbers
    (a development copy) is not too old. version: when it was already read (helper_version_there)."""
    v = version if version is not None else helper_version(path)
    if not v:  # none (older than 0.4.1), or it could not be read
        return True
    m = re.match(r"(\d+)\.(\d+)\.(\d+)", v)
    return bool(m) and tuple(map(int, m.groups())) < (1, 0, 0)


def keep_auto_args(step, version):
    """The helper's --keep-auto for this step (Step.keep_auto), when the installed helper knows it. version: the
    helper's, when already read (another computer's); None reads this computer's."""
    if not (step.keep_auto and step.program == "zypper"):
        return []
    return ["--keep-auto"] if helper_at_least(helper_path(), KEEP_AUTO_HELPER, version) else []


def helper_at_least(path, wanted, version=None):
    """True when the installed helper is this version (a tuple) or newer; also a development copy, whose version
    cannot be read as numbers. version: when it was already read."""
    v = version if version is not None else helper_version(path)
    if not v:
        return False
    m = re.match(r"(\d+)\.(\d+)\.(\d+)", v)
    return not m or tuple(map(int, m.groups())) >= tuple(wanted)


def helper_version(path=None, strict=False):
    """The version written in the installed helper (its line VERSION = "x.y.z"), or None when it has none
    (helpers older than 0.4.1) or cannot be read. The file is readable by everyone. strict: a file that cannot be
    read (the other computer does not answer) raises OSError instead."""
    import subprocess
    path = path or helper_path()
    if not path:
        return None
    try:
        text = host.read_text(path, errors="replace")[:256 * 1024]
    except (OSError, subprocess.SubprocessError) as e:
        if strict:
            raise OSError(str(e)) from e
        return None
    m = re.search(r"""^VERSION\s*=\s*["']([^"'\s]+)["']""", text, re.MULTILINE)
    return m.group(1) if m else None


_VERSION_THERE = {}  # {(computer, helper): its version}: read once per run (Runner.run), away from the window


class HelperUnreadable(OSError):
    """The helper on the other computer could not be read (the connection, not its version)."""


def helper_version_there(path):
    """The helper's version on the other computer, read once (helper_version, strict): '' when it has none."""
    key = (host.target()["dest"], path)
    if key not in _VERSION_THERE:
        _VERSION_THERE[key] = helper_version(path, strict=True) or ""
    return _VERSION_THERE[key]


def prepare_there(st, expected):
    """What a step on the other computer needs before it starts, away from the window's thread: its files there
    (files_there, or only the copies of this computer's files) and, for a root step, the helper's version there.
    ({path here: path there}, {path there: SHA-256}, the helper's version or None)."""
    if st.root and st.program == "zypper":
        mapping, hashes = files_there(st.args, expected)
    elif local_files(st.args):
        mapping, hashes = upload_files(local_files(st.args), expected)[0], {}
    else:
        mapping, hashes = {}, {}
    version = None
    helper = helper_path() if st.root else None
    if helper:
        try:
            version = helper_version_there(helper)
        except OSError as e:
            raise HelperUnreadable(str(e)) from e
    return mapping, hashes, version


def prepare_batch_there(steps):
    """prepare_there for every step of a batch, in order."""
    return [prepare_there(s, expected_files(s)) for s in steps]


def files_of_batch(steps):
    """files_here for every step of a batch ({} for a step without files)."""
    return [files_here(s.args, expected_files(s)) if s.program in FILE_VERBS and _file_parts(s.args) else {}
            for s in steps]


def batch_end(steps, i, remote):
    """The last step that goes to the helper together with step i, in one call and with one password: the root
    steps right after it, when one of them asks for the password every time (trust) — or on another computer,
    where every call of the helper asks. i itself when it goes alone. A step prepared when its turn comes
    (Step.prepare) always goes alone: its arguments are not known before."""
    if not steps[i].root or getattr(steps[i], "prepare", None) is not None:
        return i
    j = i
    while (j + 1 < len(steps) and j + 1 - i < MAX_BATCH and steps[j + 1].root and not getattr(steps[j + 1], "idle", False)
           and getattr(steps[j + 1], "prepare", None) is None):
        j += 1
    if j > i and (remote or any(trust.needed(s) for s in steps[i:j + 1])):
        return j
    k = i
    while k < j and getattr(steps[k], "with_next", False):
        k += 1
    return k


def password_asks(steps, remote):
    """How many times a run of these steps asks for the password, at most (a step that fails stops the next ones):
    once for each call of the helper that asks every time (several steps together, a trust step alone, any call on
    another computer), and once for the usual changes here, which polkit then remembers a few minutes. With the
    administrator session: once when it has to open, never while it is open."""
    if adminsession.STATE.mode != "each" or adminsession.is_open():
        return int(any(s.root for s in steps) and not adminsession.is_open())
    asks, usual, i = 0, False, 0
    while i < len(steps):
        if not steps[i].root:
            i += 1
            continue
        j = batch_end(steps, i, remote)
        if remote or j > i or trust.needed(steps[i]):
            asks += 1
        else:
            usual = True
        i = j + 1
    return asks + usual


class _Batch(adminsession.Marks):
    """Root steps first..last in one call of the helper (its --batch): one password. The helper waits for an order
    before each step ("go", "skip", "end") and writes READY before the first and DONE with the exit code after each
    one, after a mark of this call."""

    def __init__(self, first, last):
        super().__init__()
        self.first, self.last = first, last
        self.sent = 0  # orders written, one for each step from the first
        self.running = True  # a step of it is running: the first one from the start (its password is part of it)
        self.shown = first  # the step whose start the window has shown

    def inside(self, i):
        return self.first <= i <= self.last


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
                 strict=False, shown=None, phase=None, trust=False, prepare=None, optional=False):
        self.program = program  # "zypper", a USER_PROGRAMS entry or a ROOT_VERBS entry
        self.args = list(args)
        # prepare(prep): run in a thread when the step's turn comes, before it starts (Prep: what it says, its
        # count, whether "Stop now" was pressed). It returns the step's arguments, or None: then the step is done
        # without running (nothing to change). Only on this computer; never part of a batch (batch_end).
        self.prepare = prepare
        # optional: a help, not part of the job. When it fails, the steps after it run as if it had worked, and the
        # run still counts as finished well.
        self.optional = optional
        # with_next: the helper runs it in the same call as the step after it, with one password (batch_end). idle:
        # there is nothing for it to do this time (its prepare(), or an earlier step's, knows it): done without running.
        self.with_next = self.idle = False
        # through the helper's trust mode even when its quick path would take it (written by hand in Expert)
        self.trust = trust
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
        # the minimum download speed of this zypper step (bytes per second), given by the servers' test before it
        # (mirrors.py): the helper writes it in zypp.conf while this zypper runs. Never on another computer.
        self.min_speed = None
        # zypper install or update of packages by name: what came in as a dependency stays so (the helper's
        # --keep-auto); without it, zypper counts every named package as chosen by you from then on
        self.keep_auto = False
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
        if self.program == "refresh-timer" and a in (["on"], ["off"]):  # the command itself, not both
            return f"systemctl {'enable' if a == ['on'] else 'disable'} --now zypp-desk-refresh.timer"
        if self.program == "download-ahead":
            flag = "/etc/zypp-desk/download-ahead"
            return f"touch {flag}" if a == ["on"] else f"rm {flag}"
        if self.program == "mirrors-drop":  # pairs ALIAS URL: in words (it is not a command anybody types)
            if not a:
                return _("Zypp Desk: test the servers")
            by = {}
            for alias, url in zip(a[::2], a[1::2]):
                host = url.split("/")[2] if url.count("/") >= 2 else url
                by.setdefault(alias, []).append(host)
            return _("Zypp Desk: do not use in this download: {servers}").format(
                servers="; ".join(f"{k}: {' '.join(v)}" for k, v in by.items()))
        prog = ROOT_VERBS.get(self.program, self.program)
        return " ".join([prog, *(shlex.quote(x) for x in a)])


class Prep:
    """What a step's prepare() gets (Step.prepare): say(text) writes a line in the terminal, count(n, total, title)
    tells the "working" band how far it is (title: what it does, in words), stopped() is True after "Stop now".
    They may be called from the thread that prepares the step."""

    def __init__(self, runner, token):
        self._runner, self._token = runner, token

    def say(self, text):
        self._runner._prep_said.emit(self._token, text if text.endswith("\n") else text + "\n")

    def count(self, n, total, title=""):
        self._runner._prep_counted.emit(self._token, int(n), int(total), title)

    def stopped(self):
        return self._runner._stop_now or self._runner.proc is not self._token

    def later_steps(self):
        """The steps of the run after the one being prepared (it may give them settings: Step.min_speed)."""
        r = self._runner
        return list(r.steps[r.index + 1:]) if r.proc is self._token else []


class Runner(QObject):
    step_started = Signal(int)
    step_finished = Signal(int, int)
    output = Signal(str)
    # every piece of output of the running step, also of a step whose output is kept for the window (capture): the
    # "working" band reads zypper's counts from it, and knows the command is alive
    activity = Signal(str)
    note = Signal(str, str)  # text, kind (info, error, prompt)
    finished = Signal(bool)
    # a window that looks after another computer: polkit there asks for a password (password_user, answer_password)
    password_needed = Signal(str)
    # a step being prepared (Step.prepare) counts what it does: n, total, what it does in words
    counted = Signal(int, int, str)
    # a prepared step (Step.prepare) starts its command now: what it said and counted is over (a password may follow)
    command_started = Signal(int)
    # the administrator session opened, did one more command, or closed (adminsession.STATE)
    admin_changed = Signal()
    # from the thread that prepares a step, to the window's thread (queued: these go to methods of the runner)
    _prep_said = Signal(object, str)
    _prep_counted = Signal(object, int, int, str)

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
        self._stop_now = False  # "Stop now" was pressed in this run (also before its step started)
        self._question_cut = False  # … while the password was asked here: the question was closed
        self._decoder = None
        self._tty = False  # the running step runs on the other computer, with its terminal (host.ssh_argv)
        self._pending = ""
        self._auth = False  # inside what pkexec's agent says there
        self._auth_lines = []
        self._auth_failed = False
        self._auth_cancelled = False
        self._asking = False
        self._batch = None  # the steps of the running call of the helper, when it runs several (_Batch)
        self._session = None  # the administrator session (adminsession.Session), while its helper runs
        self._plain_there = False  # in this run: the helper of the other computer is from before the sessions
        self._prep_said.connect(self._prep_text)
        self._prep_counted.connect(self._prep_count)

    @property
    def busy(self):
        return self.proc is not None

    @property
    def waiting_password(self):
        """On the other computer: polkit there is asking for the password (the window asks it)."""
        return bool(self._tty and (self._auth or self._asking))

    @property
    def password_user(self):
        """Whose password polkit asks for there: "root", or an administrator's own (openSUSE's installer makes the
        first user one); None when it does not say."""
        return pkagent.identity(self._auth_lines)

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
        self._stop_now = self._question_cut = False
        self._plain_there = False
        _VERSION_THERE.clear()  # the other computer may have a new helper since the last run
        self._next()
        return True

    def stop_now(self):
        """"Stop now": zypper finishes the package it is installing or removing and does no more; flatpak stops at
        once; the steps after it do not run. A zypper or flatpak step as root gets the line "stop" on its input (the
        helper sends it SIGINT); a step as the user gets SIGINT; any other step (a key import, snapper) ends as it
        is and nothing after it runs. True when the running step was asked to stop at once."""
        self.stop_after_current()
        self._stop_now = True
        if self.proc is None or not (0 <= self.index < len(self.steps)):
            return False
        if self.proc.state() == QProcess.ProcessState.NotRunning:
            return True  # still being prepared (its files hashed or copied): it will not start (_not_started)
        st = self.steps[self.index]
        if st.root and self._asks_here():  # the question goes away with pkexec: polkit closes the desktop's window
            self._question_cut = True
            if isinstance(self.proc, adminsession.Turn):
                self.proc.kill()
            else:
                self.proc.write(b"stop\n")  # if the password was given at this very moment, the helper reads it
                self.proc.terminate()
            return True
        if isinstance(self.proc, adminsession.Turn) and not self.proc.sent:
            return True  # the session's password is being asked: it will not start either (_session_ready)
        b = self._batch
        if st.root and (self._tty and not getattr(self, "_helper_started", True) or b is not None and not b.running):
            return True  # still asking for the password there (_polkit_line), or between two steps of a batch
        if st.root and st.program in STOPPABLE_ROOT:
            if self.proc.write(b"stop\n") <= 0:  # it cannot be told: it ends as it is
                return False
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

    def _asks_here(self):
        """True while pkexec waits for the password on this computer (it takes the helper's name when that starts)."""
        pid = 0 if self._tty else self.proc.processId()
        try:
            with open(f"/proc/{pid}/comm", encoding="utf-8", errors="replace") as f:
                return pid > 0 and f.read().strip() == "pkexec"
        except OSError:
            return False

    def stop_after_current(self):
        """"Stop after this step": the step that runs now ends, the next ones do not run, and the run does not
        count as finished well."""
        self.stop_requested = True
        self._user_stop = True

    def _skips(self, st):
        """True when this step does not run (after "Stop", or after a failure when it needs the previous step to
        have worked): it is marked, said and counted as finished."""
        if self.stop_requested:
            st.state = "skipped"
            if self._user_stop:
                self.stopped = True
                self.note.emit(_("Not run (stopped): {cmd}").format(cmd=st.display()), "info")
        elif st.cond == "success" and not self.last_ok:
            st.state = "skipped"
            self.note.emit(_("Skipped (the previous step failed): {cmd}").format(cmd=st.display()), "info")
        else:
            return False
        self.step_finished.emit(self.index, -1)
        return True

    def _next(self):
        self.index += 1
        self._go_on()

    def _go_on(self):
        """Start the step at self.index, or the first after it that runs; or end the run."""
        while self.index < len(self.steps):
            st = self.steps[self.index]
            if getattr(st, "idle", False) and st.prepare is None and not self.stop_requested:
                st.state, st.code = "done", 0
                self.step_finished.emit(self.index, 0)
            elif not self._skips(st):
                self._start(st)
                return
            self.index += 1
        steps = [s for s in self.steps if not getattr(s, "optional", False)] or self.steps
        # a refresh that failed (one repository did not answer) and an update that went well after it: it went well. What
        # did not answer is said apart (unanswered.py)
        done = [i for i, s in enumerate(self.steps) if s.state == "done" and zypper_subcommand(s.args) not in _REFRESH]
        steps = [s for i, s in enumerate(self.steps) if s in steps and not (
            s.state == "failed" and s.program == "zypper" and s.code == 4 and zypper_subcommand(s.args) in _REFRESH
            and done and done[-1] > i)] or steps
        ok = all(s.state in ("done", "skipped") for s in steps) and any(s.state == "done" for s in steps)
        ok = ok and not any(s.state == "failed" for s in steps) and not self.stopped
        self.finished.emit(ok)

    def _start(self, st):
        st.state = "running"
        st.output = ""
        self._decoder = codecs.getincrementaldecoder("utf-8")("replace")
        # ssh: polkit's question there is answered through its input. A root step here: what the window says to the
        # helper ("stop", and to a batch which steps run) and what the helper answers, where no other program can write
        if host.is_remote() or st.root:
            self.proc = SocketProcess(self)
        else:
            self.proc = QProcess(self)
            self.proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        # Nobody can type into the child. zypper reads its answers from the terminal, and without one it gives
        # up ("cannot read input", exit 4): every zypper step that can ask a question must carry -n (the queue
        # and the routines add it). The null device only makes sure nothing waits for ever.
        # A root step keeps its input: the helper reads "stop" there ("Stop now") and gives zypper /dev/null itself.
        # The input of a step on the other computer is its terminal there (the password, "stop", Ctrl+C).
        self._tty = False
        if not st.root and not host.is_remote():
            self.proc.setStandardInputFile(QProcess.nullDevice())
        self.proc.readyReadStandardOutput.connect(self._read)
        self.proc.finished.connect(self._done)
        self.proc.errorOccurred.connect(self._error)
        self.step_started.emit(self.index)
        if st.prepare is not None:
            proc = self.proc
            if host.is_remote() and not getattr(st.prepare, "anywhere", False):  # prepared here only: it does not run
                QTimer.singleShot(0, lambda st=st, proc=proc: self._prepared(st, proc, None, None))
                return
            prep = Prep(self, proc)
            tasks.run_async(st.prepare, prep, on_done=lambda r, e, st=st, proc=proc: self._prepared(st, proc, r, e))
            return
        self._start_now(st)

    def _prep_text(self, token, text):
        if token is self.proc and self.proc is not None and 0 <= self.index < len(self.steps):
            self._append(text)

    def _prep_count(self, token, n, total, title):
        if token is self.proc and self.proc is not None:
            self.counted.emit(n, total, title)

    def _prepared(self, st, proc, args, error):
        """A step's prepare() is over: it starts with the arguments it gave, or it is done without running."""
        if proc is not self.proc or self.proc is None:
            return  # the run ended meanwhile
        if self._not_started(st):
            return
        if error is not None:
            self.note.emit(_("This step could not be prepared: {error}").format(error=error), "error")
            if not st.optional:
                self._fail_now_here(st)
                return
            args = None
        elif not args and not st.optional:
            self.last_ok = True  # its work is done: '&&' goes on
        if args and self.stop_requested:  # "Stop after this step" while it was prepared: no root call for nothing
            args = None
        if not args:
            self.proc.deleteLater()
            self.proc = None
            st.state, st.code, st.idle = "done", 0, True
            self.step_finished.emit(self.index, 0)
            self._next()
            return
        st.args = list(args)
        self.command_started.emit(self.index)
        self._start_now(st)

    def _fail_now_here(self, st):
        self.proc.deleteLater()
        self.proc = None
        st.state, st.code = "failed", -1
        self.last_ok = False
        self.step_finished.emit(self.index, -1)
        self._next()

    def _start_now(self, st):
        """The rest of _start: the step's command line in the terminal, then the step itself."""
        self.note.emit(("# " if st.root else "$ ") + st.display(), "prompt")
        self._launch(st)

    def _launch(self, st):
        if host.is_remote():
            last = self.index if self._session_there() else batch_end(self.steps, self.index, True)
            if last > self.index:
                self._batch = _Batch(self.index, last)
                steps = self.steps[self.index:last + 1]
                files = [f for s in steps for f in local_files(s.args)]
                if files:
                    self.note.emit(ngettext_files(len(files)), "info")
                proc = self.proc
                tasks.run_async(prepare_batch_there, steps,
                                on_done=lambda r, e, proc=proc: self._launch_batch_remote(proc, r, e))
                return
            files = local_files(st.args)
            if files:
                self.note.emit(ngettext_files(len(files)), "info")
            if files or st.root:  # copies, hashes and the helper's version there: away from the window's thread
                proc = self.proc
                tasks.run_async(prepare_there, st, expected_files(st),
                                on_done=lambda r, e, st=st, proc=proc: self._launch_remote(st, proc, r, e))
            else:
                self._launch_remote(st, self.proc, ({}, {}, None), None)
            return
        if st.root:
            helper = helper_path()
            if not helper or helper_too_old(helper):
                if helper:  # the helper is there, but from before the modes
                    self._fail_now(_("This step needs a newer Zypp Desk helper (1.0.0 or later): update the "
                                     "zypp-desk package, or run install.sh again."))
                else:
                    self._fail_now(_("The helper that runs zypper as root is not installed. Run install.sh first."))
                return
            if st.program != "zypper" and st.program not in ROOT_VERBS:
                raise ValueError(f"not a helper command: {st.program}")
            if self._wants_session(helper):
                proc = self.proc
                if st.program in FILE_VERBS and _file_parts(st.args):
                    tasks.run_async(files_here, st.args, expected_files(st), on_done=lambda r, e, st=st, proc=proc,
                                    h=helper: self._launch_session(st, proc, h, st.args, r, e))
                else:
                    self._launch_session(st, proc, helper, st.args, {}, None)
                return
            last = batch_end(self.steps, self.index, False)
            if last > self.index:
                self._batch = _Batch(self.index, last)
                steps = self.steps[self.index:last + 1]
                for s_ in steps:  # a step of a batch is not run again alone (_slow_again): it has no minimum
                    s_.min_speed = None
                proc = self.proc  # the SHA-256 of their files first, away from the window's thread
                tasks.run_async(files_of_batch, steps,
                                on_done=lambda r, e, proc=proc, h=helper: self._launch_batch(proc, h, r, e))
                return
            if st.program in FILE_VERBS and _file_parts(st.args):
                proc = self.proc  # the SHA-256 of its files first, away from the window's thread
                tasks.run_async(files_here, st.args, expected_files(st),
                                on_done=lambda r, e, st=st, proc=proc, h=helper: self._launch_root(st, proc, h, r, e))
            else:
                self._launch_root(st, self.proc, helper, {}, None)
        else:
            env = QProcessEnvironment.systemEnvironment()
            for k, v in {**message_env(), "LANG": st.lang, "LC_ALL": st.lang}.items():
                env.insert(k, v)
            env.insert("COLUMNS", "120")
            self.proc.setProcessEnvironment(env)
            self.proc.start(st.program, st.args)

    def _launch_root(self, st, proc, helper, hashes, error):
        """Start a root step here: pkexec, the helper with its mode (polkit's action), the language, the files with
        their SHA-256, the command."""
        if proc is not self.proc or self.proc is None:
            return  # the run ended meanwhile
        if self._not_started(st):
            return
        if error is not None:
            self._fail_now(_("The files of this step could not be read: {error}").format(error=error))
            return
        if trust.needed(st):
            self.note.emit(trust.note(st), "info")
        self.proc.start("/usr/bin/pkexec", [helper, trust.mode(st), "--lang", st.lang, *self._speed_args(st, helper),
                                            *keep_auto_args(st, None), *file_args(hashes), st.program,
                                            *st.args])  # never a pkexec found earlier in PATH

    @staticmethod
    def _speed_args(st, helper):
        if not (st.min_speed and st.program == "zypper") or host.is_remote():
            return []
        if helper_at_least(helper, MIN_SPEED_HELPER):
            return ["--min-speed", str(int(st.min_speed))]
        st.min_speed = None  # a helper from before 1.3.0 (the package not updated yet): the download goes without it
        return []

    # ------------------------------------------------ the administrator session (adminsession.py)
    def _wants_session(self, helper, version=None):
        """True when this root step goes through the session: the one that is open, or one that opens now."""
        s = self._session
        if s is not None and s.open and not s.closing:
            return True
        return adminsession.STATE.mode != "each" and helper_at_least(helper, SESSION_HELPER, version)

    def _session_there(self):
        """On the other computer: its helper's version is only known once the step is prepared (_launch_remote)."""
        return adminsession.STATE.mode != "each" and not self._plain_there

    def _launch_session(self, st, proc, helper, args, hashes, error, version=None):
        """Start a root step in the session, and open the session first when there is none (its password). args: the
        step's, with the names its files have on the other computer."""
        if proc is not self.proc or self.proc is None:
            return  # the run ended meanwhile
        if self._not_started(st):
            return
        if error is not None:
            self._fail_now(_("The files of this step could not be read: {error}").format(error=error))
            return
        self._put_in_session(helper, [trust.mode(st), "--lang", st.lang, *self._speed_args(st, helper),
                                      *keep_auto_args(st, version),
                                      *(file_args(hashes) if st.program in FILE_VERBS else []), st.program, *args])

    def _put_in_session(self, helper, order):
        self._tty = host.is_remote()  # what it says goes through polkit's filter, and its password is asked here
        s = self._session
        if s is None or s.closing or s.over:
            try:
                s = self._open_session(helper)
            except OSError:
                self._fail_now(_("Could not start {prog}.").format(prog="pkexec"))
                return
        elif s.open:
            self._ask_root, self._helper_started = False, True
        if self.proc is not None:
            self.proc.deleteLater()
        self.proc = adminsession.Turn(s, order)
        if s.open:
            self.proc.send()

    def _open_session(self, helper):
        argv = ["/usr/bin/pkexec", helper, "session"]  # never a pkexec found earlier in PATH
        if adminsession.STATE.mode == "idle":
            argv += ["--idle", str(adminsession.IDLE_S)]
        there = host.is_remote()
        if there:
            argv = host.ssh_argv(argv, env={"LC_ALL": "C", "LANG": "C"}, tty=True, agent=True)
            self._pending = ""
            self._auth = self._auth_failed = self._auth_cancelled = self._asking = False
            self._auth_lines = []
            self._ask_root, self._helper_started = True, False
        s = adminsession.Session(argv, look=self._filter_tty if there else None, parent=self)
        s.helper = helper
        s.text.connect(self._session_text)
        s.ready.connect(self._session_ready)
        s.done.connect(self._session_done)
        s.ended.connect(lambda code, s=s: self._session_ended(s, code))
        self._session = s
        if not there:
            s.begin()
        return s

    def close_admin(self):
        """Close the session: at once, or after the step that runs. The next change asks for the password again."""
        if self._session is not None:
            self._session.close()

    def _session_text(self, text):
        if isinstance(self.proc, adminsession.Turn):
            self._append(text)
        elif text.strip():  # what a program left behind by a step says later
            self.output.emit(text)

    def _session_ready(self):
        """The password was given: the session is open, and the step that opened it runs."""
        if self._stop_now and isinstance(self.proc, adminsession.Turn):
            self._session.close()  # stopped while the password was asked: it does not stay open for nothing
            self._not_started(self.steps[self.index])
            return
        st = adminsession.STATE
        st.since, st.orders = time.time(), 0
        self.admin_changed.emit()
        if isinstance(self.proc, adminsession.Turn) and not self._not_started(self.steps[self.index]):
            self.proc.send()

    def _session_done(self, code):
        if not isinstance(self.proc, adminsession.Turn) or not self.proc.sent:
            return
        adminsession.STATE.orders += 1
        self.admin_changed.emit()
        st = self.steps[self.index]
        if self._slow_again(st, code):
            return
        self._end_session_step(st, code, own=True)

    def _end_session_step(self, st, code, own):
        self._end_step(st, code, own=own, emit=False)
        self.proc = None
        self._tty = False
        self.step_finished.emit(self.index, st.code)
        self._next()

    def _session_ended(self, s, code):
        """The session is over: closed by the window, idle, its password refused, or the connection lost."""
        if s is self._session:
            self._session = None
            adminsession.STATE.since = None
            self.admin_changed.emit()
        s.deleteLater()
        turn = self.proc
        if not isinstance(turn, adminsession.Turn) or turn.session is not s:
            return
        if self._question_cut and not turn.sent:  # "Stop now" closed the question: the step never ran
            self._not_started(self.steps[self.index])
            return
        if s.went_idle:  # it closed at the very moment this step was sent: the step never ran
            self._put_in_session(s.helper, turn.args)
            return
        self._end_session_step(self.steps[self.index], code or -1, own=False)

    def _not_started(self, st):
        """"Stop now" was pressed while this step was being prepared (its files hashed or copied): it does not
        start, and neither do the next ones. True when it was so."""
        if not self._stop_now:
            return False
        self.proc.deleteLater()
        self.proc = None
        self._tty = False
        self._batch = None
        st.state = "skipped"
        self.stopped = True
        self.note.emit(_("Not run (stopped): {cmd}").format(cmd=st.display()), "info")
        self.step_finished.emit(self.index, -1)
        self._next()
        return True

    def _fail_now(self, text):
        """The step cannot start (on the other computer): it fails, and the run goes on as after a failure."""
        st = self.steps[self.index]
        self.note.emit(text, "error")
        if self.proc is not None:
            self.proc.deleteLater()
        self.proc = None
        self._batch = None
        st.state, st.code, self.last_ok = "failed", -1, False
        self.step_finished.emit(self.index, -1)
        self._next()

    def _launch_remote(self, st, proc, prepared, error):
        """Start a step on the other computer (a window with --remote): ssh -tt, the helper through pkexec there for
        a root step. The files of this computer it names were copied there first, and the files of a zypper root
        step there hashed (prepared: files_there)."""
        if proc is not self.proc or self.proc is None:
            return  # the run ended meanwhile
        if self._not_started(st):
            return
        if error is not None:
            if isinstance(error, HelperUnreadable):
                self._fail_now(_("Zypp Desk's helper on {computer} could not be read: {error}").format(
                    computer=host.name(), error=error))
            else:
                self._fail_now(_("The files could not be copied to {computer}: {error}").format(
                    computer=host.name(), error=error))
            return
        mapping, hashes, version = prepared
        args = [mapping.get(a, a) for a in st.args]
        self._tty = True
        self._pending = ""
        self._auth = self._auth_failed = self._auth_cancelled = self._asking = False
        self._auth_lines = []
        # polkit's question is only looked for in a root step, and only until the helper says it started: a
        # program's output (a scriptlet, a Flatpak's end-of-life note) cannot make the window ask for a password
        self._ask_root, self._helper_started = bool(st.root), False
        if st.root:
            helper = helper_path()
            if not helper or helper_too_old(helper, version or ""):
                if helper:
                    self._fail_now(_("This step needs a newer Zypp Desk on {computer} (1.0.0 or later): update its "
                                     "zypp-desk package.").format(computer=host.name()))
                else:
                    self._fail_now(_("Zypp Desk is not installed on {computer}: its administrator commands go "
                                     "through Zypp Desk's helper there.").format(computer=host.name()))
                return
            if st.program != "zypper" and st.program not in ROOT_VERBS:
                raise ValueError(f"not a helper command: {st.program}")
            if self._session_there():
                if self._wants_session(helper, version or ""):
                    self._launch_session(st, self.proc, helper, args, hashes, None, version or "")
                    return
                self._plain_there = True  # a helper from before 2.3.0: its steps together again (batch_end)
                self._tty = False
                self._launch(st)
                return
            if trust.needed(st):
                self.note.emit(trust.note(st), "info")
            # pkexec in English: the window reads its question ("Password:")
            argv = host.ssh_argv(["/usr/bin/pkexec", helper, trust.mode(st), "--lang", st.lang,
                                  *keep_auto_args(st, version or ""), *(file_args(hashes) if st.program in FILE_VERBS else []), st.program, *args],
                                 env={"LC_ALL": "C", "LANG": "C"}, tty=True, agent=True)
        else:
            argv = host.ssh_argv([st.program, *args], env={**message_env(), "LANG": st.lang, "LC_ALL": st.lang, "COLUMNS": "120"},
                                 tty=True)
        self.proc.start(argv[0], argv[1:])

    def _batch_args(self, steps, hashes, mapping=None, version=None):
        """The helper's arguments for a batch: its mode, the mark, and each step with its own arguments."""
        args = ["trust" if any(trust.needed(s) for s in steps) else "run", "--batch", self._batch.mark]
        for n, st in enumerate(steps):
            m = mapping[n] if mapping else {}
            sub = ["--lang", st.lang, *keep_auto_args(st, version), *(file_args(hashes[n]) if st.program in FILE_VERBS else []), st.program,
                   *(m.get(a, a) for a in st.args)]
            args += ["--step", str(len(sub)), *sub]
        return args

    def _batch_note(self, steps):
        need = [s for s in steps if trust.needed(s)]
        if need:
            self.note.emit(trust.batch_note(need[0], len(steps)), "info")

    def _launch_batch(self, proc, helper, hashes, error):
        """Start a batch here (pkexec, the helper with --batch), once the SHA-256 of its files are known."""
        if proc is not self.proc or self.proc is None:
            return
        st = self.steps[self.index]
        if self._not_started(st):
            return
        if error is not None:
            self._fail_now(_("The files of this step could not be read: {error}").format(error=error))
            return
        steps = self.steps[self._batch.first:self._batch.last + 1]
        self._batch_note(steps)
        self.proc.start("/usr/bin/pkexec", [helper, *self._batch_args(steps, hashes)])

    def _launch_batch_remote(self, proc, prepared, error):
        """Start a batch on the other computer: ssh -tt, pkexec there, the helper with --batch."""
        if proc is not self.proc or self.proc is None:
            return
        st = self.steps[self.index]
        if self._not_started(st):
            return
        if error is not None:
            if isinstance(error, HelperUnreadable):
                self._fail_now(_("Zypp Desk's helper on {computer} could not be read: {error}").format(
                    computer=host.name(), error=error))
            else:
                self._fail_now(_("The files could not be copied to {computer}: {error}").format(
                    computer=host.name(), error=error))
            return
        helper = helper_path()
        version = next((v for _m, _h, v in prepared if v is not None), "")
        if not helper or helper_too_old(helper, version or ""):
            if helper:
                self._fail_now(_("This step needs a newer Zypp Desk on {computer} (1.0.0 or later): update its "
                                 "zypp-desk package.").format(computer=host.name()))
            else:
                self._fail_now(_("Zypp Desk is not installed on {computer}: its administrator commands go "
                                 "through Zypp Desk's helper there.").format(computer=host.name()))
            return
        steps = self.steps[self._batch.first:self._batch.last + 1]
        self._tty = True
        self._pending = ""
        self._auth = self._auth_failed = self._auth_cancelled = self._asking = False
        self._auth_lines = []
        self._ask_root, self._helper_started = True, False
        self._batch_note(steps)
        args = self._batch_args(steps, [h for _m, h, _v in prepared], [m for m, _h, _v in prepared], version or "")
        argv = host.ssh_argv(["/usr/bin/pkexec", helper, *args], env={"LC_ALL": "C", "LANG": "C"}, tty=True, agent=True)
        self.proc.start(argv[0], argv[1:])

    def _order(self, word):
        b = self._batch
        b.sent += 1
        if self.proc is not None and self.proc.state() != QProcess.ProcessState.NotRunning:
            self.proc.write(word.encode() + b"\n")

    def _batch_go(self, first=False):
        """The helper is ready for the step at self.index: run it, or skip it and look at the next one; after the
        last step of the batch (or "Stop"), tell it to end. Then _done goes on with the steps after the batch.
        first: the step the run already chose to start (READY): only "Stop now" keeps it from running, as for a
        step alone."""
        b = self._batch
        while self.index < len(self.steps) and b.inside(self.index):
            st = self.steps[self.index]
            if not (first and not self._stop_now) and self._skips(st):
                self._order("skip")
                self.index += 1
                first = False
                continue
            if self.index != b.shown:
                b.shown = self.index
                self.step_started.emit(self.index)
                self.note.emit("# " + st.display(), "prompt")
            st.state = "running"
            st.output = ""
            b.running = True
            self._order("go")
            return
        b.running = False
        if b.sent < b.last - b.first + 1:
            self._order("end")

    def _batch_event(self, kind, code):
        b = self._batch
        if kind == "ready":
            b.running = False
            self._batch_go(first=True)
        elif b.running:  # done
            self._end_step(self.steps[self.index], code, own=True)
            b.running = False
            self.index += 1
            self._batch_go()

    def answer_password(self, password):
        """The answer to password_needed: it goes to pkexec's question on the other computer's terminal (its echo is
        off there), and nowhere else."""
        self._asking = False
        if self.proc is not None:
            self.proc.write((password + "\n").encode("utf-8"))

    def cancel_password(self):
        """No answer: the step stops. Ctrl+D ends the question where the terminal there reads whole lines; polkit's own
        agents take it for a letter, so when it is still waiting a moment later the connection of this step is cut (pkexec
        and pkttyagent there end with it, and nothing counts as a wrong password)."""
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
        QTimer.singleShot(400, self, cut)

    def _polkit_line(self, line):
        """True for a line of pkexec's agent on the other computer, which is not shown."""
        s = line.strip()
        if self.stop_sent and s == "stop":  # the echo of "Stop now" on that terminal
            return True
        if not getattr(self, "_ask_root", False) or self._helper_started:
            return False
        if s == HELPER_MARK:
            self._helper_started, self._auth = True, False
            if isinstance(self.proc, adminsession.Turn):
                self.proc.session.begin()
                return True
            st = self.steps[self.index] if 0 <= self.index < len(self.steps) else None
            if self._stop_now and self._batch is None and st is not None and st.program in STOPPABLE_ROOT \
                    and self.proc is not None:  # "Stop now" while its password was asked: now it can reach it
                self.proc.write(b"stop\n")
                self.stop_sent = True
            return True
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
            asking = getattr(self, "_ask_root", False) and not self._helper_started
            if asking and (self._auth or head.startswith("=") or head.startswith("Password") or not head):
                tail = buf.rstrip()
                if self._auth and tail.endswith(":") and not self._asking:
                    if tail.strip().startswith("Choose identity"):
                        number, who = pkagent.choose(self._auth_lines)
                        if who:  # it does not repeat whose password it asks for next
                            self._auth_lines.append(f"Authenticating as: {who}")
                        if self.proc is not None:
                            self.proc.write((number + "\n").encode())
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
        self._take(self._decoder.decode(data))

    def _take(self, text):
        if self._tty:
            text = self._filter_tty(text)
        if not text:
            return
        if self._batch is None:
            self._append(text)
            return
        for kind, value in self._batch.split(text):
            if kind == "text":
                self._append(value)
            elif self._batch is not None:
                self._batch_event(kind, value)

    def _append(self, text):
        """Output of the running step (between two steps of a batch: only shown)."""
        b = self._batch
        if b is not None and not b.running or not 0 <= self.index < len(self.steps):
            self.output.emit(text)
            self.activity.emit(text)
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
            st.state, st.code = "failed", -1
            if not st.optional:
                self.last_ok = False
            self.step_finished.emit(self.index, -1)
            self._next()

    def _done(self, code, status):
        if self.proc is None:
            return
        self._read()
        tail = self._decoder.decode(b"", final=True)
        if self._tty:
            tail = self._filter_tty(tail) + (self._pending if not self._auth else "")
            self._pending = ""
        b = self._batch
        if b is not None:
            for kind, value in b.split(tail):
                if kind == "text":
                    self._append(value)
                elif self._batch is not None:
                    self._batch_event(kind, value)
            if b.buf:
                self._append(b.buf)
                b.buf = ""
        elif tail:
            self._append(tail)
        if status == QProcess.ExitStatus.CrashExit:
            code = -1
        if b is not None and not b.running:  # the batch ended after its last step (or "end"): go on after it
            self.proc.deleteLater()
            self.proc = None
            self._tty = False
            self._batch = None
            self._go_on()
            return
        # one step alone, or the step of a batch that was running when the helper ended (the password was refused,
        # the connection was lost…): its end is the end of the call
        st = self.steps[self.index]
        if self._question_cut and status == QProcess.ExitStatus.CrashExit and not st.output:
            self._not_started(st)
            return
        if self._slow_again(st, code):
            return
        self._end_step(st, code, own=False, emit=False)
        self.proc.deleteLater()
        self.proc = None
        self._tty = False
        self._batch = None
        self.step_finished.emit(self.index, st.code)  # as before: the runner is no longer busy with it
        self._next()

    def _slow_again(self, st, code):
        """A download with a minimum speed stopped because every server stayed slower than it (the connection is
        slower than the test said): nothing was installed, so the same step runs once more at once, without the
        minimum. True when it does."""
        if not (st.min_speed and st.program == "zypper" and st.root and code == SLOW_EXIT and self._batch is None
                and not self._tty and not self.stop_sent and not self.stop_requested and not self._stop_now
                and SLOW_RE.search(st.output)):
            return False
        st.min_speed = None
        st.slow_again = True
        self.proc.deleteLater()
        self.proc = None
        self.note.emit(_("Every server stayed below the minimum speed Zypp Desk had set for this download, so "
                         "nothing was installed. It runs once more now, without a minimum."), "info")
        self._start(st)  # the same step: step_started again, and its output starts again
        return True

    def _end_step(self, st, code, own, emit=True):
        """A step ended with this exit code: its state, what the terminal says, step_finished (emit). own: the code
        came from the helper's DONE line of a batch, so it is the command's own, never ssh's or pkexec's."""
        st.code = code
        if st.program == "zypper" and not st.strict:
            ok = code in SUCCESS
        elif st.program == "fwupdmgr":
            ok = code in (0, 2)  # 2: nothing to do (no new firmware); also in a routine, where '&&' wants 0
        else:
            ok = code == 0
        remote_auth = not own and self._tty and st.root and (self._auth_cancelled or self._auth_failed)
        if own:
            pass
        elif self._tty and code == 255 and not remote_auth:  # ssh's own code: the connection, not the command
            self.note.emit(_("The connection with {computer} was lost.").format(computer=host.name()), "error")
            if st.root:  # (the root helper there does not stop with the connection: what it was doing, it ends)
                self.note.emit(_("What had already started goes on at {computer} until it is done. When the "
                                 "connection is back, look at what it has done before trying again.").format(
                                     computer=host.name()), "error")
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
            st.optional = False  # no password, nothing more runs: the run did not do its job (review of 1.2.0)
            self.stop_requested = True  # do not ask for the password again for the next steps
            code = code if code in PKEXEC_CANCELLED else 126
            st.code = code
        st.state = "done" if ok else "failed"
        if ok or not getattr(st, "optional", False):  # an optional step that fails leaves the next ones as they were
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
        elif not ok and (own or code not in PKEXEC_CANCELLED and not (self._tty and (code == 255 or remote_auth))):
            names = unanswered.in_steps([st])
            if st.program == "zypper" and code in WORK_DONE:
                self._work_done(st, code, names)
            elif names:  # why it ended so, by the name of the repository (a refresh; an update of the whole system)
                self.note.emit(unanswered.waits(names, unanswered.offline_in([st])) if unanswered.refused(st) else
                               unanswered.no_answer(names), "error")
            elif st.program == "zypper":
                self.note.emit(_("Exit code {code}: {meaning}").format(
                    code=code, meaning=exit_meaning(code, zypper_subcommand(st.args))), "error")
            else:  # the meanings above are zypper's; other programs (rpm-import, flatpak) print their own reason
                self.note.emit(_("The command ended with exit code {code}.").format(code=code), "error")
        elif ok and st.program == "zypper" and code in WORK_DONE:
            self._work_done(st, code, unanswered.in_steps([st]))
        if emit:
            self.step_finished.emit(self.index, code)


    def _work_done(self, st, code, names):
        """zypper did its work, but not everything went well: the terminal says it in words."""
        if st.capture:
            return
        if code == unanswered.EXIT_WITHOUT_SOME:
            if "-d" in st.args or "--download-only" in st.args:
                return  # the step that installs says it
            self.note.emit(unanswered.went_on(names), "error")
        elif code == unanswered.EXIT_SCRIPT_FAILED:
            self.note.emit(unanswered.scripts_text(unanswered.scripts_in([st])), "error")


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
