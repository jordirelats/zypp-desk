# SPDX-License-Identifier: GPL-3.0-or-later
"""The computer that this window looks after: this one, or another one at home over SSH.

A window started with --remote user@host (pages/remote.py, "Work on it from this window") looks after the other
computer: every command about its system (zypper, rpm, flatpak, snapper, systemctl…) and every system file the pages
read (/etc/zypp, /var/cache/zypp, /usr/share/…) go through this module, which runs them there with ssh. Without a
target, each function is exactly the local one (subprocess.run, open, os.path…), so a window on this computer works as
it always did.

Not through here: what belongs to this window and this user (settings, downloads, the cache, opening a web page,
the tray icon). Those stay on this computer.

ssh runs with BatchMode (the other computer must let you in with your key: pages/remote.py sets that up) and one
shared connection (ControlMaster), so a command costs a few milliseconds more than here, not a new login.
"""

import base64
import errno
import json
import os
import shlex
import shutil
import stat as _stat
import subprocess
import re
import tempfile
import threading
import time
from types import SimpleNamespace

_TARGET = None
_which = {}
_which_lock = threading.Lock()
# a program that is not there: "command -v" fails before it runs (see _remote_cmd); any other exit code is the
# program's own
NOT_FOUND = 197
# when ssh cannot reach the other computer, every call for the next few seconds fails at once instead of waiting
# for the connection again (many pages ask at the same time, and some ask from the window's thread)
_down_until = 0.0
_DOWN_WORDS = ("no route to host", "connection timed out", "operation timed out", "connection refused",
               "could not resolve hostname", "network is unreachable", "connection closed by", "broken pipe",
               "connection reset", "host is down", "not reachable")
_SAFE_VALUE = re.compile(r"^[A-Za-z0-9_.@:-]*$")


# ------------------------------------------------------------------ the target
def set_target(dest, name=None, port=None):
    """From now on, the system is the one at dest ("user@host"). name: how the window calls it (its host name)."""
    global _TARGET
    if not dest or dest.startswith("-") or any(c.isspace() for c in dest):
        raise ValueError(f"not an SSH destination: {dest!r}")
    _TARGET = {"dest": dest, "name": name or dest.split("@")[-1].split(".")[0], "port": port,
               "ctl": _control_path()}
    _which.clear()
    reachable_again()


def clear_target():
    global _TARGET
    _TARGET = None
    _which.clear()
    reachable_again()


def _retry_after():
    try:
        return float(os.environ.get("ZYPP_DESK_SSH_RETRY", "15"))
    except ValueError:
        return 15.0


def is_down():
    """True for a few seconds after ssh could not reach the other computer: calls fail at once meanwhile."""
    return bool(_TARGET) and time.monotonic() < _down_until


def reachable_again():
    global _down_until
    _down_until = 0.0


def _note_answer(code, stderr):
    """After an ssh: when it could not reach the other computer, the next calls fail at once for a while."""
    global _down_until
    if code != 255:
        return
    text = stderr.decode("utf-8", "replace") if isinstance(stderr, bytes) else (stderr or "")
    if any(w in text.lower() for w in _DOWN_WORDS):
        _down_until = time.monotonic() + _retry_after()


def is_remote():
    return _TARGET is not None


def target():
    """{"dest", "name", "port", "ctl"} of the other computer, or None for this one."""
    return dict(_TARGET) if _TARGET else None


def name():
    """The other computer's name (for example Laptop), or None for this one."""
    return _TARGET["name"] if _TARGET else None


def set_name(new):
    if _TARGET and new:
        _TARGET["name"] = new


def _control_path():
    """Where the shared connection's socket lives: a folder only this user can open (a socket path must stay under
    about 100 bytes; %C is a hash of user, host and port)."""
    candidates = []
    runtime = os.environ.get("XDG_RUNTIME_DIR") or ""
    if os.path.isabs(runtime):
        candidates.append(os.path.join(runtime, "zypp-desk-ssh"))
    candidates.append(os.path.join(tempfile.gettempdir(), f"zypp-desk-ssh-{os.getuid()}"))
    for folder in candidates:
        try:
            os.makedirs(folder, mode=0o700, exist_ok=True)
            st = os.lstat(folder)
        except OSError:
            continue
        if _stat.S_ISDIR(st.st_mode) and st.st_uid == os.getuid() and not st.st_mode & 0o077 \
                and len(folder) < 50:
            return os.path.join(folder, "%C")
    return None  # no shared connection: each command logs in on its own (slower, still right)


def ssh_options(batch=True):
    """The options of every ssh to the other computer (also for scp and the window of pages/remote.py)."""
    opts = ["-o", "ConnectTimeout=10", "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=3",
            "-o", "StrictHostKeyChecking=yes"]
    if batch:
        opts += ["-o", "BatchMode=yes"]
    if _TARGET and _TARGET.get("ctl"):
        opts += ["-o", "ControlMaster=auto", "-o", f"ControlPath={_TARGET['ctl']}", "-o", "ControlPersist=120"]
    if _TARGET and _TARGET.get("port"):
        opts += ["-p", str(_TARGET["port"])]
    return opts


def _env_diff(env):
    """What goes to the other computer's environment: the window's language (LANG, LANGUAGE: what a program there
    says is in your language, not in the one of the SSH session), and what a caller changed (LC_ALL=C, COLUMNS…);
    never this computer's own variables (DISPLAY, the session bus…)."""
    here = os.environ
    out = {k: here[k] for k in ("LANG", "LANGUAGE") if here.get(k) and _SAFE_VALUE.match(here[k])}
    if env is not None:
        out.update({k: v for k, v in env.items() if here.get(k) != v and k.replace("_", "").isalnum()})
    return out


# polkit's question on that terminal, asked by pkttyagent and not by pkexec itself: from polkit 127 on, the program that
# checks the password (polkit-agent-helper-1) is started by a socket and answers for the user who asks it, and the agent
# inside pkexec asks as root, so that polkit refuses even the right password ("No session for cookie"). pkttyagent runs
# as the user, only for this shell (polkit asks the agent of the process that started pkexec), and pkexec starts when it
# is registered: it closes 5 then, which ends the $(…). Without it (or if it cannot start) pkexec asks, as before.
_AGENT_START = ("a=; if [ -x /usr/bin/pkttyagent ]; then p=$(exec /bin/sh -c 'echo $PPID'); "
                "a=$(LC_ALL=C LANG=C LANGUAGE= NO_COLOR=1 /usr/bin/pkttyagent --notify-fd 5 --process $p "
                "5>&1 >/dev/null 2>&1 3>&- 4>&- & echo $!); fi; ")
_AGENT_END = " [ -z \"$a\" ] || kill $a 2>/dev/null;"


def _remote_cmd(args, env=None, cwd=None, piped=False, agent=False):
    """One string for the shell there (ssh joins its words with spaces, so each one is quoted). A program that is
    not there ends with NOT_FOUND, so that run() can raise FileNotFoundError as it does here.

    piped (with a terminal, ssh -tt): the program keeps the terminal as its controlling terminal and input (pkexec
    asks the password there; "stop" reaches the helper), but its output goes through a pipe, so that it prints as
    it does without a terminal (no colours, no progress bars), as on this computer. Its exit code is kept.
    agent: args is a pkexec, and pkttyagent asks its question on the terminal (_AGENT_START)."""
    args = [str(a) for a in args]
    prog = shlex.quote(args[0])
    pre = ["env"]
    if cwd:
        pre += ["-C", str(cwd)]
    pre += [f"{k}={v}" for k, v in (env or {}).items()]
    body = shlex.join(pre + args) if len(pre) > 1 else shlex.join(args)
    check = f"command -v {prog} >/dev/null 2>&1 || exit {NOT_FOUND}; "
    if not piped:
        return check + f"exec {body}"
    before, after = (_AGENT_START, _AGENT_END) if agent else ("", "")
    return check + (f"exec 3>&1; s=$( {{ {{ {before}{body} 2>&1; echo $? >&4;{after} }} | cat >&3; }} 4>&1 ); "
                    "exit ${s:-1}")


def ssh_argv(args, env=None, cwd=None, tty=False, agent=False):
    """The ssh command that runs args on the other computer. env: only the variables to set there. tty: with a
    terminal there (ssh -tt) for its questions, and its output piped (see _remote_cmd); agent: args is a pkexec."""
    if not _TARGET:
        raise RuntimeError("no other computer")
    return ["ssh", *ssh_options(), "-tt" if tty else "-T", _TARGET["dest"], "--",
            _remote_cmd(args, env, cwd, piped=tty, agent=agent and tty)]


# ------------------------------------------------------------------ commands
def _not_found(args):
    return FileNotFoundError(errno.ENOENT, f"No such file or directory on {name()}", str(args[0]))


def run(args, **kw):
    """subprocess.run, on the computer this window looks after. Same arguments and result (args is the command as
    given, not the ssh around it); a program that is not there raises FileNotFoundError, as here."""
    if not _TARGET:
        return subprocess.run(args, **kw)
    args = list(args)
    env = kw.pop("env", None)
    cwd = kw.pop("cwd", None)
    check = kw.pop("check", False)
    if is_down():
        textual = kw.get("text") or kw.get("universal_newlines") or kw.get("encoding") or kw.get("errors")
        empty = "" if textual else b""
        captured = kw.get("capture_output") or kw.get("stdout") == subprocess.PIPE
        p = subprocess.CompletedProcess(args, 255, empty if captured else None,
                                        (empty + ("ssh: not reachable" if textual else b"ssh: not reachable"))
                                        if kw.get("capture_output") or kw.get("stderr") == subprocess.PIPE else None)
        if check:
            p.check_returncode()
        return p
    if "stdin" not in kw and "input" not in kw:
        kw["stdin"] = subprocess.DEVNULL
    p = subprocess.run(ssh_argv(args, _env_diff(env), cwd), **kw)
    _note_answer(p.returncode, p.stderr)
    if p.returncode == NOT_FOUND:
        raise _not_found(args)
    p = subprocess.CompletedProcess(args, p.returncode, p.stdout, p.stderr)
    if check:
        p.check_returncode()
    return p


def check_output(args, **kw):
    kw.setdefault("stdout", subprocess.PIPE)
    return run(args, check=True, **kw).stdout


def Popen(args, **kw):  # noqa: N802 (the name of the function it stands for)
    """subprocess.Popen, on the computer this window looks after. A program that is not there raises
    FileNotFoundError at once, as here."""
    if not _TARGET:
        return subprocess.Popen(args, **kw)
    args = list(args)
    if is_down():
        raise Unreachable(errno.EHOSTUNREACH, f"ssh: {name()} is not reachable")
    if not which(args[0]):
        if is_down():
            raise Unreachable(errno.EHOSTUNREACH, f"ssh: {name()} is not reachable")
        raise _not_found(args)
    env = kw.pop("env", None)
    cwd = kw.pop("cwd", None)
    kw.setdefault("stdin", subprocess.DEVNULL)
    return subprocess.Popen(ssh_argv(args, _env_diff(env), cwd), **kw)


def which(prog):
    """shutil.which there: the full path, or None. Remembered for the life of the window."""
    if not _TARGET:
        return shutil.which(prog)
    with _which_lock:
        if prog in _which:
            return _which[prog]
    if is_down():
        return None
    p = subprocess.run(["ssh", *ssh_options(), "-T", _TARGET["dest"], "--",
                        f"command -v {shlex.quote(str(prog))} || true"],
                       stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace", timeout=60)
    _note_answer(p.returncode, p.stderr)
    found = p.stdout.strip().splitlines()[-1] if p.returncode == 0 and p.stdout.strip() else None
    if p.returncode == 255:
        return None  # not reachable: ask again next time
    with _which_lock:
        _which[prog] = found
    return found


# ------------------------------------------------------------------ files of the system
# A few lines of Python run there (python3 is always there: zypp-desk-helper is Python) that answer in JSON. They
# only read. The question goes through their input (a command line has a limit: thousands of paths would not fit).
_PY = r"""
import base64, glob, json, os, sys
op, arg = sys.argv[1], json.loads(sys.stdin.read() or "null")
def err(e):
    return {"err": e.errno or 0, "msg": e.strerror or str(e)}
def st(p, follow=True):
    s = os.stat(p) if follow else os.lstat(p)
    return [s.st_mode, s.st_size, s.st_mtime, s.st_uid, s.st_gid, s.st_ino, s.st_nlink]
def one(op, arg):
    try:
        if op == "read":
            with open(arg, "rb") as f:
                return {"ok": base64.b64encode(f.read()).decode()}
        if op == "read_many":
            out = {}
            for p in arg:
                try:
                    with open(p, "rb") as f:
                        out[p] = base64.b64encode(f.read()).decode()
                except OSError:
                    out[p] = None
            return {"ok": out}
        if op == "stat":
            return {"ok": st(arg[0], arg[1])}
        if op == "list":
            return {"ok": sorted(os.listdir(arg))}
        if op == "entries":
            out = []
            for e in os.scandir(arg):
                try:
                    out.append([e.name, e.is_dir(), e.is_file(), e.is_symlink(), st(e.path)])
                except OSError:
                    out.append([e.name, False, False, e.is_symlink(), None])
            return {"ok": out}
        if op == "glob":
            return {"ok": sorted(glob.glob(arg[0], recursive=arg[1]))}
        if op == "realpath":
            return {"ok": os.path.realpath(arg)}
        if op == "statvfs":
            s = os.statvfs(arg)
            return {"ok": [s.f_bsize, s.f_frsize, s.f_blocks, s.f_bfree, s.f_bavail, s.f_files, s.f_ffree, s.f_favail,
                           s.f_flag, s.f_namemax]}
        if op == "walk":
            return {"ok": [[d, sorted(ds), sorted(fs)] for d, ds, fs in os.walk(arg)]}
        if op == "info":
            u = os.uname()
            return {"ok": {"node": u.nodename, "machine": u.machine, "release": u.release,
                           "home": os.path.expanduser("~"), "uid": os.getuid()}}
    except OSError as e:
        return err(e)
    return {"err": 0, "msg": "unknown " + op}
sys.stdout.write(json.dumps(one(op, arg)))
"""


class Unreachable(OSError):
    """The other computer did not answer (ssh ended with 255)."""


def _py(op, arg):
    if is_down():
        raise Unreachable(errno.EHOSTUNREACH, f"ssh: {name()} is not reachable")
    p = subprocess.run(["ssh", *ssh_options(), "-T", _TARGET["dest"], "--",
                        shlex.join(["python3", "-I", "-c", _PY, op])],
                       input=json.dumps(arg).encode("utf-8"), capture_output=True, timeout=300)
    _note_answer(p.returncode, p.stderr)
    if p.returncode == 255:
        raise Unreachable(errno.EHOSTUNREACH, (p.stderr.decode("utf-8", "replace").strip().splitlines() or
                                               ["ssh"])[-1])
    try:
        ans = json.loads(p.stdout or b"{}")
    except ValueError:
        raise OSError(errno.EIO, f"no answer from {name()}") from None
    if "err" in ans:
        code = ans["err"]
        exc = {errno.ENOENT: FileNotFoundError, errno.EACCES: PermissionError, errno.EPERM: PermissionError,
               errno.ENOTDIR: NotADirectoryError, errno.EISDIR: IsADirectoryError}.get(code, OSError)
        raise exc(code, ans.get("msg", ""), arg if isinstance(arg, str) else None)
    return ans.get("ok")


def read_bytes(path):
    path = os.fspath(path)
    if not _TARGET:
        with open(path, "rb") as f:
            return f.read()
    return base64.b64decode(_py("read", path))


def read_text(path, encoding="utf-8", errors="strict"):
    """Path.read_text (universal newlines, as open() reads them)."""
    path = os.fspath(path)
    if not _TARGET:
        with open(path, encoding=encoding, errors=errors) as f:
            return f.read()
    text = read_bytes(path).decode(encoding, errors)
    return text.replace("\r\n", "\n").replace("\r", "\n")


def read_many(paths):
    """{path: bytes or None} in one go (many small files: repos.d, desktop files)."""
    paths = [os.fspath(p) for p in paths]
    if not _TARGET:
        out = {}
        for p in paths:
            try:
                with open(p, "rb") as f:
                    out[p] = f.read()
            except OSError:
                out[p] = None
        return out
    got = _py("read_many", paths) if paths else {}
    return {p: (base64.b64decode(v) if v is not None else None) for p, v in got.items()}


def _stat_result(v):
    mode, size, mtime, uid, gid, ino, nlink = v
    return SimpleNamespace(st_mode=mode, st_size=size, st_mtime=mtime, st_uid=uid, st_gid=gid, st_ino=ino,
                           st_nlink=nlink)


def stat(path, follow_symlinks=True):
    """os.stat (st_mode, st_size, st_mtime, st_uid, st_gid, st_ino, st_nlink)."""
    path = os.fspath(path)
    if not _TARGET:
        return os.stat(path, follow_symlinks=follow_symlinks)
    return _stat_result(_py("stat", [path, follow_symlinks]))


def _test(path, fn, follow=True):
    try:
        return fn(stat(path, follow).st_mode)
    except OSError:
        return False


def exists(path):
    if not _TARGET:
        return os.path.exists(path)
    return _test(path, lambda m: True)


def isfile(path):
    if not _TARGET:
        return os.path.isfile(path)
    return _test(path, _stat.S_ISREG)


def isdir(path):
    if not _TARGET:
        return os.path.isdir(path)
    return _test(path, _stat.S_ISDIR)


def islink(path):
    if not _TARGET:
        return os.path.islink(path)
    return _test(path, _stat.S_ISLNK, follow=False)


def getmtime(path):
    return stat(path).st_mtime


def getsize(path):
    return stat(path).st_size


def listdir(path):
    """os.listdir, sorted."""
    path = os.fspath(path)
    if not _TARGET:
        return sorted(os.listdir(path))
    return _py("list", path)


def entries(path):
    """The entries of a folder: [SimpleNamespace(name, path, is_dir, is_file, is_symlink, stat)], stat None when it
    cannot be read. Like os.scandir, in one go."""
    path = os.fspath(path)
    if not _TARGET:
        out = []
        with os.scandir(path) as it:
            for e in it:
                try:
                    s = e.stat()
                    out.append(SimpleNamespace(name=e.name, path=e.path, is_dir=e.is_dir(), is_file=e.is_file(),
                                               is_symlink=e.is_symlink(), stat=s))
                except OSError:
                    out.append(SimpleNamespace(name=e.name, path=e.path, is_dir=False, is_file=False,
                                               is_symlink=e.is_symlink(), stat=None))
        return out
    return [SimpleNamespace(name=n, path=os.path.join(path, n), is_dir=d, is_file=f, is_symlink=ln,
                            stat=_stat_result(s) if s else None) for n, d, f, ln, s in _py("entries", path)]


def glob(pattern, recursive=False):
    """glob.glob, sorted."""
    pattern = os.fspath(pattern)
    if not _TARGET:
        import glob as _glob
        return sorted(_glob.glob(pattern, recursive=recursive))
    return _py("glob", [pattern, recursive])


def walk(top):
    """os.walk as a list of (folder, folders, files)."""
    top = os.fspath(top)
    if not _TARGET:
        return list(os.walk(top))
    return [tuple(x) for x in _py("walk", top)]


def realpath(path):
    path = os.fspath(path)
    if not _TARGET:
        return os.path.realpath(path)
    return _py("realpath", path)


def statvfs(path):
    path = os.fspath(path)
    if not _TARGET:
        return os.statvfs(path)
    v = _py("statvfs", path)
    keys = ("f_bsize", "f_frsize", "f_blocks", "f_bfree", "f_bavail", "f_files", "f_ffree", "f_favail", "f_flag",
            "f_namemax")
    return SimpleNamespace(**dict(zip(keys, v)))


def disk_usage(path):
    """shutil.disk_usage: (total, used, free) in bytes."""
    if not _TARGET:
        return shutil.disk_usage(path)
    s = statvfs(path)
    total = s.f_blocks * s.f_frsize
    free = s.f_bavail * s.f_frsize
    used = (s.f_blocks - s.f_bfree) * s.f_frsize
    return SimpleNamespace(total=total, used=used, free=free)


_info = None


def info():
    """{"node", "machine", "release"} (os.uname), "home" and "uid" (of your user) of the computer this window looks
    after."""
    global _info
    if not _TARGET:
        u = os.uname()
        return {"node": u.nodename, "machine": u.machine, "release": u.release, "home": os.path.expanduser("~"),
                "uid": os.getuid()}
    if _info is None or _info[0] != _TARGET["dest"]:
        _info = (_TARGET["dest"], _py("info", None))
    return dict(_info[1])


def known_info():
    """What info() has said before (None: the other computer has not answered yet). It never waits for it."""
    if not _TARGET:
        return info()
    return dict(_info[1]) if _info is not None and _info[0] == _TARGET["dest"] else None


def hostname():
    if not _TARGET:
        import socket
        return socket.gethostname()
    return info()["node"]


def machine():
    """platform.machine()."""
    return info()["machine"]


def home():
    """Your home folder there (os.path.expanduser("~") here)."""
    return info()["home"]


def uid():
    return info()["uid"]
