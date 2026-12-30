# SPDX-License-Identifier: GPL-3.0-or-later
"""The programs from the web that are installed are always in a zypper repository too: "Programs from the web".

An RPM downloaded from a website is in no repository: an update may take the program away when openSUSE has retired a
package of the same name (retired.py), and zypper cannot install it again. So Zypp Desk has a repository of its own for
them, with the very package file of each one that is installed (the same header, not only the same version: an update
never finds anything to change there).

The repository is a folder that only root can write (/var/lib/zypp-desk/web-programs), and a file goes in only through
the helper (its web-keep): named with the SHA-256 that was checked here, copied by root, and kept only when it is, bit by
bit, the package that is installed. No program of yours can put a package there, and neither can this window by itself.
The helper also takes out what is no longer installed, before and after every zypper that changes packages.

Until 2.5.7 the repository was a folder in your home folder (~/.local/share/zypp-desk/web-programs), which any program of
yours could write, and a folder of yours that was a repository already was left to do the work. Now every program from the
web goes to the protected one: at the end of the next whole update the old repository is removed and what it had is kept
in the new one (steps()). Only on this computer: the programs from the web are not looked after on another one."""
import configparser
import glob
import os
import re
import subprocess
import threading
import urllib.parse

from . import host
from .i18n import _, pgettext

REPOS_D = "/etc/zypp/repos.d"
FOLDER = "/var/lib/zypp-desk/web-programs"  # the package makes it, and so does the helper (web_folder)
ALIAS = "web-programs"
PRIORITY = 120  # as repoprio.py proposes for a local folder: what a repository of openSUSE has comes from there
KEEP_HELPER = (2, 6, 0)  # the first helper with web-keep
_ENV_C = {**os.environ, "LC_ALL": "C"}
_SAFE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+~^-]*")
_LOCK = threading.Lock()  # one look at a time
_seen = {}  # {path: ((mtime, size), (name, header, file name))}: a file is read once
_todo = []  # the files that pending() last found to keep


def name(alias=ALIAS):
    """The name of the repository."""
    return _("Programs from the web")


def words():
    """(title, what it means) of adding the repository."""
    return (_("Keep your programs from the web in a zypper repository"),
            _("Only the version of each one that you have. This way no update takes them away."))


def folder():
    return FOLDER


def old_folder():
    """Where the repository was until 2.5.7: a folder of yours."""
    base = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    return os.path.join(base, "zypp-desk", ALIAS)


def is_ours(url):
    """Whether this address is a folder of this module: the protected one, or the one of before in a home folder (never
    a folder where you keep files)."""
    return urllib.parse.unquote(url or "").rstrip("/").endswith(f"/zypp-desk/{ALIAS}")


def usable():
    """Whether the repository can be kept: on this computer, with a helper that knows how."""
    if host.is_remote():
        return False
    from . import runner
    path = runner.helper_path()
    return bool(path) and runner.helper_at_least(path, KEEP_HELPER)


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
    mine = {os.path.realpath(folder()), os.path.realpath(old_folder())}
    for path, alias, _name, enabled, url in _folder_repos():
        if enabled and is_ours(url) and path not in mine:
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


def _old(have=None):
    """The alias of the repository of before 2.6.0, the folder in your home folder; "" when there is none."""
    return (dirs() if have is None else have).get(os.path.realpath(old_folder()), ("", False))[0]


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


def places(settings=None):
    """The folders where you keep the files of the programs from the web."""
    from . import websources
    out = [s.get("folder") for s in websources.load() if s.get("type") != "manual"] + [(settings or {}).get("web_folder")]
    return [f for f in dict.fromkeys(out) if isinstance(f, str) and f]


def _keepable(row):
    """Whether root would take this file: its header has a SHA-256 of its own (a package made by an rpm from before 4.14,
    of 2017, has only SHA-1 and MD5, which do not tell one file from another made to look like it). Such a program is
    simply not in the repository, as before 2.5.1; an update still keeps it (retired.py)."""
    return bool(re.fullmatch(r"[0-9a-f]{64}", row[1][:64]))


def _forget_old(there, good):
    """The folder of before, once zypper no longer reads it: its files were other names of the ones you keep (hard
    links) or copies, and what was installed is in the protected repository now."""
    old = old_folder()
    for p in _files(old):
        row = _read(p)
        if not row or row[:2] not in there or row[0] in good:
            try:
                os.remove(p)
            except OSError:
                pass
    try:
        os.rmdir(old)
    except OSError:
        pass  # something of it is still to be kept, or it is not there


def pending(settings=None):
    """(the files to keep: the package file of each installed program from the web that the repository does not have
    yet, found where you keep them or in the folder of before; whether the repository has anything). Only looks: root
    checks each file again before it goes in (the helper's web-keep). To be called in a thread."""
    global _todo
    if not usable():
        _todo = []
        return [], False
    with _LOCK:
        have = dirs()
        mine = {p: _read(p) for p in _files(folder())}
        found = {p: _read(p) for f in dict.fromkeys([old_folder(), *places(settings)]) for p in _files(f)}
        there = _installed({r[0] for r in [*mine.values(), *found.values()] if r})
        good = {r[0] for r in mine.values() if r and r[:2] in there}
        todo = {}
        for p, r in found.items():
            if r and r[:2] in there and r[0] not in good and _keepable(r):
                todo.setdefault(r[0], p)
        if not _old(have) and os.path.isdir(old_folder()):
            _forget_old(there, good)
        _todo = list(todo.values())
        return list(_todo), bool(good)


def stale():
    """Whether the repository still has the file of something that is no longer installed: packages were changed
    outside Zypp Desk (a terminal, a snapshot put back), and a 'zypper dup' of a terminal would go back to that file.
    Root's tidy takes it out (the helper before and after its own changes, and zypp-desk-check-now)."""
    with _LOCK:
        mine = {p: _read(p) for p in _files(folder())}
        if not mine:
            return False
        there = _installed({r[0] for r in mine.values() if r})
        return any(not r or r[:2] not in there for r in mine.values())


def sync(settings=None, quick=False):
    """Looks again at what there is to keep (pending); True when the repository has anything. In a thread."""
    return pending(settings)[1]


# ------------------------------------------------------------------ the repository
def wanted(settings=None):
    """Whether something has to be done at the end of the next whole update: files to keep, a repository that is not
    there or is switched off, or the one of before to move. To be called in a thread."""
    files, has = pending(settings)
    have = dirs()
    return bool(files) or (has and not _ours(have)[1]) or bool(_old(have))


def keep_shown(paths):
    """How the helper's web-keep is shown: it is not a command anybody types."""
    if not paths:
        return _("Zypp Desk: take out of the repository of the programs from the web what is no longer installed")
    return _("Zypp Desk: keep in the repository of the programs from the web: {files}").format(
        files=" ".join(os.path.basename(p) for p in paths))


def steps(files=None, actions=None):
    """The commands after which zypper has these programs in the protected repository. files: [(the file, the folder
    where you will keep it)] of what this run installs (actions: theirs, with the SHA-256 that was checked); without
    it, what pending() last found. The repository of before, in your home folder, is removed first. When a step fails,
    the rest of the run goes on."""
    from .runner import Step
    from .updatejob import PhaseName
    if not usable():
        return []
    have = dirs()
    paths = list(dict.fromkeys(path for path, _where in files)) if files is not None else list(_todo)
    if files is not None:  # (not the ones root would refuse: see _keepable)
        paths = [p for p in paths if (row := _read(p)) is None or _keepable(row)]
    alias, on = _ours(have)
    old = _old(have)
    if files is not None and not paths:
        return []
    if not paths and alias and on and not old:
        return []
    todo = []
    if old:
        todo.append(("zypper", ["-n", "removerepo", "--", old]))
    todo.append(("web-keep", paths))  # (it also makes the folder: zypper takes no repository without one)
    if not alias:
        taken = ({a for a, _on in have.values()} | {os.path.basename(f)[:-5] for f in
                                                    glob.glob(os.path.join(REPOS_D, "*.repo"))}) - {old}
        alias = next(a for n in range(1, 10000) if (a := ALIAS if n == 1 else f"{ALIAS}-{n}") not in taken)
        todo.append(("zypper", ["-n", "addrepo", "--name", name(alias), "--refresh", "--priority", str(PRIORITY), "--",
                                "dir:" + urllib.parse.quote(folder()), alias]))
    elif not on:
        todo.append(("zypper", ["-n", "modifyrepo", "--enable", "--refresh", "--", alias]))
    todo.append(("zypper", ["-n", "refresh", "--", alias]))
    out = []
    for program, args in todo:
        st = Step(program, args, cond="always" if files is None and not out else "success", optional=True,
                  shown=keep_shown(args) if program == "web-keep" else None)
        st.web_keep = paths
        if program == "web-keep" and actions:
            st.actions = list(actions)  # (runner.expected_files: the SHA-256 checked when it was downloaded)
        st.phase = PhaseName(pgettext("phase", "Repository of the web programs"), pgettext("phase-short", "Repository"))
        out.append(st)
    return out


def lost_steps():
    """The commands that switch off the repositories of lost(), before an update."""
    from .runner import Step
    return [Step("zypper", ["-n", "modifyrepo", "--disable", "--", alias], cond="always", optional=True) for alias in lost()]


def adds(run):
    """Whether these steps add the repository."""
    return any(hasattr(st, "web_keep") and "addrepo" in st.args for st in run)
