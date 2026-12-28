# SPDX-License-Identifier: GPL-3.0-or-later
"""The programs from the web that are installed are always in a zypper repository too: "Programs from the web".

An RPM downloaded from a website is in no repository: an update may take the program away when openSUSE has retired a
package of the same name (retired.py), and zypper cannot install it again. So Zypp Desk has a repository of its own, a
folder in your home folder (~/.local/share/zypp-desk/web-programs), with the file of each one of them.

It is not the folder where you keep the files (websources.py), because that one also has other versions: with an older one,
or with a newer one without a signature, 'zypper dup' goes back to it or fails altogether. Here there is only the very
file that is installed (the same header, not only the same version), so an update never finds anything to change. The
files are hard links: they take no room, and they stay if you tidy up the folder.

The repository is added in the same run that installs the first program from the web, or at the end of the next whole
update for those that were there already. sync() keeps the files right: after each change of the packages, also one made
outside Zypp Desk (the tray icon and the window see that the rpm database has changed: a file of another version than the
one that is installed would make 'zypper dup' go back to it), before each update and when the window opens. A folder of
yours that is a repository already does the same work, and is left as it is. Only on this computer: the programs from the web are not looked after on another one. And only where root can read
your home folder (usable()): with a repository that zypper cannot read, no update would work."""
import configparser
import getpass
import glob
import os
import re
import shutil
import subprocess
import threading
import urllib.parse

from . import host
from .i18n import _, pgettext

REPOS_D = "/etc/zypp/repos.d"
ALIAS = "web-programs"
PRIORITY = 120  # as repoprio.py proposes for a local folder: what a repository of openSUSE has comes from there
_ENV_C = {**os.environ, "LC_ALL": "C"}
_SAFE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+~^-]*")
_LOCK = threading.Lock()  # one sync at a time
ROOM = 1 << 30  # a copy leaves at least this much free on the disk
_ONLY_YOU = ("cifs", "smb3", "9p", "afs", "ceph", "ecryptfs", "autofs")
_seen = {}  # {path: ((mtime, size), (name, header, file name))}: a file is read once
_synced = None  # operations.rpmdb_stamp() at the last sync(): what is installed has not changed since


def name(alias=ALIAS):
    """The name of the repository; the second user of this computer who has one gets a name of their own."""
    if alias == ALIAS:
        return _("Programs from the web")
    return _("Programs from the web ({user})").format(user=getpass.getuser())


def words():
    """(title, what it means) of adding the repository."""
    return (_("Keep your programs from the web in a zypper repository"),
            _("Only the version of each one that you have. This way no update takes them away."))


def folder():
    base = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    return os.path.join(base, "zypp-desk", ALIAS)


def is_ours(url):
    """Whether this address is the folder of this module, of any user (never a folder where you keep files)."""
    return urllib.parse.unquote(url or "").rstrip("/").endswith(f"/zypp-desk/{ALIAS}")


def _mounts():
    """[(folder, kind of file system)] of what is mounted, in order."""
    out = []
    try:
        with open("/proc/self/mountinfo", encoding="utf-8", errors="surrogateescape") as f:
            for ln in f:
                left, _sep, right = ln.partition(" - ")
                where = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), left.split()[4])
                out.append((where, right.split()[0]))
    except (OSError, IndexError):
        pass
    return out


def usable():
    """Whether zypper, as root, can read our folder: not on another computer, nor when your home folder is a FUSE file
    system (gocryptfs, sshfs…) or one of the network, that only you can read, or is only there while you are logged in."""
    if host.is_remote():
        return False
    path = os.path.realpath(folder())
    over = [(len(where), n, kind) for n, (where, kind) in enumerate(_mounts())
            if path == where or path.startswith(where.rstrip("/") + "/")]
    kind = max(over)[2] if over else ""  # the innermost one, and the last mounted there
    return not (kind.startswith(("fuse", "nfs")) or kind in _ONLY_YOU or os.path.exists(os.path.expanduser("~/.identity")))


def _folder_repos():
    """[(folder, alias, name, enabled, address)] of the repositories that are a folder of this computer, from zypper's own
    files."""
    out = []
    for f in sorted(glob.glob(os.path.join(REPOS_D, "*.repo"))):
        conf = configparser.ConfigParser(strict=False, interpolation=None)
        try:
            with open(f, encoding="utf-8", errors="replace") as fh:
                conf.read_file(fh)
        except (OSError, configparser.Error):
            continue
        for alias in conf.sections():
            url = conf[alias].get("baseurl", "").strip()
            if not url.startswith(("dir:", "file:")):
                continue
            path = "/" + urllib.parse.unquote(url.split(":", 1)[1]).lstrip("/") + "/" + conf[alias].get("path", "/")
            enabled = conf[alias].get("enabled", "1").strip().lower() not in ("0", "no", "false", "off")
            out.append((os.path.realpath(path), alias, conf[alias].get("name", "").strip() or alias, enabled, url))
    return out


def dirs():
    """{folder: (alias, enabled)} of the repositories that are a folder of this computer."""
    out = {}
    for path, alias, _name, enabled, _url in _folder_repos():
        if path not in out or enabled:
            out[path] = (alias, enabled)
    return out


def repo_names():
    """The names that zypper gives to the repositories of this module (of any user). What only they have, and is not
    installed, was installed until a moment ago: it cannot be offered."""
    if host.is_remote():
        return set()
    return {n for _path, alias, nm, _on, url in _folder_repos() if is_ours(url) for n in (alias, nm)}


def files_of():
    """{alias: the files its folder has now, or None when it cannot be read} of the enabled repositories of this module."""
    out = {}
    for path, alias, _name, enabled, url in _folder_repos():
        if enabled and is_ours(url):
            out[alias] = _files(path) if os.access(path, os.R_OK | os.X_OK) else None
    return out


def lost():
    """The repositories of this module that belong to another user of this computer and whose folder is gone (the user was
    deleted): zypper cannot read them, and no update would work, for anybody."""
    out = []
    mine = os.path.realpath(folder())
    for path, alias, _name, enabled, url in _folder_repos():
        if enabled and is_ours(url) and path != mine:
            try:
                os.stat(path)
            except FileNotFoundError:
                out.append(alias)
            except OSError:
                pass  # (another home folder that you cannot look into: it is there)
    return out


def _ours(have=None):
    """(alias, enabled) of our repository; ("", False) when there is none."""
    return (dirs() if have is None else have).get(os.path.realpath(folder()), ("", False))


def _is_repo(path, have):
    return have.get(os.path.realpath(os.path.expanduser(path)), ("", False))[1]


# ------------------------------------------------------------------ the files
def _read(path):
    """(name, header, the name its file has here) of a package file, or None."""
    from .websources import rpm_on_file
    try:
        st = os.stat(path)
    except OSError:
        return None
    key = (st.st_mtime_ns, st.st_size)
    if _seen.get(path, (None,))[0] != key:
        p = rpm_on_file(["-qp", "--nosignature", "--nodigest", "--qf",
                         "%{NAME}\\n%{SHA256HEADER}%{SHA1HEADER}\\n%{NAME}-%{VERSION}-%{RELEASE}.%{ARCH}.rpm\\n"], path, text=True,
                        errors="replace", timeout=30)
        row = p.stdout.splitlines()
        good = p.returncode == 0 and len(row) == 3 and _SAFE.fullmatch(row[2]) and row[1] != "(none)(none)"
        _seen[path] = (key, tuple(row) if good else None)
    return _seen[path][1]


def _installed(names):
    """The {(name, header)} of these packages that are installed."""
    names = sorted(names)
    if not names:
        return set()
    p = subprocess.run(["rpm", "-q", "--qf", "%{NAME}\\t%{SHA256HEADER}%{SHA1HEADER}\\n", "--", *names], capture_output=True, text=True,
                       errors="replace", env=_ENV_C, timeout=60)
    return {tuple(ln.split("\t")) for ln in p.stdout.splitlines() if ln.count("\t") == 1}


def _files(path):
    return sorted(glob.glob(os.path.join(glob.escape(os.path.expanduser(path)), "*.rpm")))


def _put(path, row, quick=False):
    """This file in our folder: a hard link, or a copy when it is on another disk (quick: no copy; it takes a while)."""
    dest = os.path.join(folder(), row[2])
    part = dest + ".part"
    os.makedirs(folder(), mode=0o700, exist_ok=True)
    if os.path.lexists(part):
        os.remove(part)
    try:
        os.link(os.path.realpath(path), part)
    except OSError:
        if quick:
            raise
        if shutil.disk_usage(folder()).free < os.path.getsize(path) + ROOM:
            raise OSError(f"no room for a copy of {path}") from None
        try:
            shutil.copyfile(path, part)
        except OSError:
            _take_out([part])
            raise
    os.replace(part, dest)


def _take_out(paths):
    for p in paths:
        try:
            os.remove(p)  # (ours: the file you keep in your folder is another name of it, or another copy)
        except OSError:
            pass


def places(settings=None):
    """The folders where you keep the files of the programs from the web."""
    from . import websources
    out = [s.get("folder") for s in websources.load() if s.get("type") != "manual"] + [(settings or {}).get("web_folder")]
    return [f for f in dict.fromkeys(out) if isinstance(f, str) and f]


def _time():
    """The second in which our folder last changed, or None."""
    try:
        return int(os.stat(folder()).st_mtime)
    except OSError:
        return None


def _seen_as_new(before):
    """zypper knows that a folder has changed by its time, in whole seconds: a change in the same second as the one before
    (zypper may have read the folder in between) would never be seen, and the list would name a file that is not there."""
    now = _time()
    if before is not None and now is not None and now <= before:
        try:
            os.utime(folder(), (before + 1, before + 1))
        except OSError:
            pass


def sync(settings=None, quick=False):
    """Our folder has the file of each program from the web as it is installed, and no other. True when it has any. To be
    called in a thread (quick: no file is copied, only linked)."""
    from . import operations
    global _synced
    if not usable():
        return False
    with _LOCK:
        stamp, before, files = operations.rpmdb_stamp(), _time(), _files(folder())
        have = dirs()
        mine = {p: _read(p) for p in files}
        found = {p: _read(p) for f in places(settings) if not _is_repo(f, have) for p in _files(f)}
        there = _installed({r[0] for r in [*mine.values(), *found.values()] if r})
        _take_out([p for p, r in mine.items() if not r or r[:2] not in there])
        good = {r[0] for r in mine.values() if r and r[:2] in there}
        for p, r in found.items():
            if r and r[:2] in there and r[0] not in good:
                try:
                    _put(p, r, quick)
                    good.add(r[0])
                except OSError:
                    pass  # no room, or it went meanwhile: next time
        if _files(folder()) != files:
            _seen_as_new(before)
        _synced = stamp
        return bool(good)


# ------------------------------------------------------------------ the repository
def wanted(settings=None):
    """Whether there are programs from the web and the repository is not there yet. To be called in a thread."""
    return sync(settings) and not _ours()[1]


def steps(files=None):
    """The commands after which zypper has these programs. files: [(the file, the folder where you will keep it)] of what
    this run installs; without it, the ones that are in our folder already. When they fail, the rest goes on."""
    from .runner import Step
    from .updatejob import PhaseName
    if not usable():
        return []
    have = dirs()
    new = [path for path, where in files or () if not _is_repo(where, have)]
    if files is not None and not new:
        return []
    alias, on = _ours(have)
    todo = []
    if not alias:
        taken = {a for a, _on in have.values()} | {os.path.basename(f)[:-5] for f in
                                                   glob.glob(os.path.join(REPOS_D, "*.repo"))}
        alias = next(a for n in range(1, 10000) if (a := ALIAS if n == 1 else f"{ALIAS}-{n}") not in taken)
        todo.append(["addrepo", "--name", name(alias), "--refresh", "--priority", str(PRIORITY), "--",
                     "dir:" + urllib.parse.quote(folder()), alias])
    elif not on:
        todo.append(["modifyrepo", "--enable", "--refresh", "--", alias])
    todo.append(["refresh", "--", alias])
    out = []
    for args in todo:
        st = Step("zypper", ["-n", *args], cond="always" if files is None and not out else "success", optional=True)
        st.web_keep = new
        st.phase = PhaseName(pgettext("phase", "Repository of the web programs"), pgettext("phase-short", "Repository"))
        out.append(st)
    return out


def lost_steps():
    """The commands that switch off the repositories of lost(), before an update."""
    from .runner import Step
    return [Step("zypper", ["-n", "modifyrepo", "--disable", "--", alias], cond="always", optional=True) for alias in lost()]


def adds(run):
    """Whether these steps add the repository."""
    return any(hasattr(st, "web_keep") and "refresh" not in st.args for st in run)


def make_ready(run, settings=None):
    """Before these steps run: our folder has to be there, or zypper says that the repository is not valid; in it, what is
    installed now, if that has changed since the last sync(); and the files that the run installs (if it does not, sync()
    takes them out again). At once: a file that would have to be copied waits for the sync() after the run."""
    if host.is_remote() or not any(st.program == "zypper" for st in run):
        return
    files = next((st.web_keep for st in run if hasattr(st, "web_keep")), None)
    if files is None and not _ours()[1]:
        return
    try:
        os.makedirs(folder(), mode=0o700, exist_ok=True)
        from . import operations
        if _synced is not None and _synced != operations.rpmdb_stamp():
            sync(settings, quick=True)
        if not files or not _LOCK.acquire(timeout=1):  # (the window waits for this: sync() is nearly done)
            return
        before = _time()
        try:
            for path in files:
                row = _read(path)
                if row:
                    old = [p for p in _files(folder()) if (_read(p) or ("",))[0] == row[0]]
                    _put(path, row, quick=True)
                    _take_out([p for p in old if os.path.basename(p) != row[2]])
            _seen_as_new(before)
        finally:
            _LOCK.release()
    except (OSError, subprocess.SubprocessError):
        pass  # sync() does it after the run
