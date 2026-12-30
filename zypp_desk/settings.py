# SPDX-License-Identifier: GPL-3.0-or-later
"""Application settings, stored as JSON in ~/.config/zypp-desk/settings.json."""

import copy
import json
import os
import shutil
import tempfile
from pathlib import Path

from .routine import DEFAULT_ROUTINE

DEFAULTS = {
    "routine": DEFAULT_ROUTINE,
    "show_terminal": True,
    "fold_repeated_lines": True,
    "apply_no_recommends": False,
    "apply_accept_licenses": False,
    "dup_no_recommends": False,
    "dup_allow_downgrade": True,
    "after_routine_check_restart": True,
    "web_folder": "",
    # the tray icon (tray.py) and its notifications
    "notify_enabled": True,
    "notify_interval_hours": 6,
    "notify_firmware": True,
    "tray_autostart": True,
    "tray_autostart_done": False,
    # "Remind me tomorrow" before a big upgrade or one with many problems: a Unix time, 0 = none. The tray
    # icon (tray.py) notifies once it is past, then sets it back to 0.
    "update_reminder_at": 0,
    # why: "big" (a big update, Remind me tomorrow) or "problems" (an update with problems): the reminder's words
    "update_reminder_reason": "",
    # the locks a "leave these as they are" made in the problem window ({spec, type, repo, added, tw}): Locks says so.
    # held: put only while an update runs (retired.py). host: the other computer where it was put (temp_locks_here)
    "temp_locks": [],
    # programs of yours that an update asked about, because openSUSE has retired a package of the same name, and that you
    # kept (retired.py): the next updates keep them without asking
    "kept_retired": [],
    # the language of Zypp Desk: "" the computer's, or its code (i18n.py reads it before anything else)
    "language": "",
    # the programs whose “Why is it not updated?” you have closed (whynot.py): {name: the reason}
    "why_left": {},
    # at the end of an update (the routine, "Update in parts"), remove the packages that came in as a dependency
    # and that nothing needs any more (unneeded.py; Edit the routine…)
    "clean_unneeded": True,
    # packages that came in as a dependency and that a chosen solution installed at another version or vendor,
    # which makes zypper count them as installed by you: they go too when nothing needs them (unneeded.py)
    "auto_deps": [],
    # 2 once the tray's autostart entry was moved to the package's /etc/xdg/autostart one (tray.migrate_autostart)
    "autostart_scheme": 0,
    # apps never removed through Zypp Desk until unprotected: "flatpak:<app id>", "appimage:<path>" or "rpm:<package>"
    # (protect.py)
    "protected_apps": [],
    # repositories for Fedora (/etc/yum.repos.d) whose banner was answered "Not now": "<file>#<section>"
    "yum_dismissed": [],
    # more folders where AppImages are looked for (appimages.py), besides the usual ones
    "appimage_folders": [],
    # where "Add an AppImage…" puts the file; empty: ~/Applications
    "appimage_home": "",
    # {AppImage path: "owner/repo"}: where its new versions are published, when the file does not say
    "appimage_sources": {},
    # the folder where "Move to another computer" last saved or opened a software list (.zdesk)
    "migrate_folder": "",
    # the screenshots and ratings on a program's card in Applications (pages/appinfo.py)
    "app_media": True,
    # the administrator password (adminsession.py): "window" once, until the window closes; "idle" the same, but it
    # closes after 15 minutes without changes; "each" every time it is needed, as polkit says
    "admin_session": "window",
    # the computers you connected to (remote.py)
    "remote_computers": [],
    # the routine of each other computer this one looks after, {"user@computer": text} (routine_here): a Leap there
    # and a Tumbleweed here do not share one
    "routines_there": {},
    # the folder where "Download…" of a package card last saved a file
    "download_folder": "",
    # before a download (the routine, "Update in parts", Apply), test the mirrors of the openSUSE repositories and
    # leave aside, for that download, the slow ones and the ones without today's files (mirrors.py)
    "test_mirrors": True,
    # the window as you left it (winstate.py): {"w", "h", "max"}, and on each page the part of the width of the list
    "window_size": {},
    "window_splits": {},
}


def _path():
    base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "zypp-desk" / "settings.json"


def _fits(key, value):
    """A value of another kind than the one Zypp Desk writes there (a file edited by hand) is left out."""
    default = DEFAULTS.get(key)
    if default is None:
        return True
    if isinstance(default, bool) or isinstance(value, bool):
        return isinstance(value, type(default))
    if isinstance(default, (int, float)):
        return isinstance(value, (int, float))
    return isinstance(value, type(default))


class Settings(dict):
    def __init__(self):
        super().__init__(copy.deepcopy(DEFAULTS))  # lists in DEFAULTS are never shared
        self.kept_as = None  # the file could not be read: where it is kept (the next save() writes a new one)
        self._seen = copy.deepcopy(dict(self))  # as the file had it when it was last read or written (see save)
        self.unsaved = None  # why the last save() failed (a full disk, a folder that cannot be written), or None
        self.on_unsaved = None  # called with that reason the first time a save fails (the window says it)
        try:
            read = json.loads(_path().read_text(encoding="utf-8"))
        except OSError:
            return
        except ValueError:
            read = None
        if isinstance(read, dict):
            self.update({k: v for k, v in read.items() if _fits(k, v)})
            self._seen = copy.deepcopy(dict(self))
            return
        kept = _path().with_name("settings.json.bad")
        try:
            shutil.copyfile(_path(), kept)
            os.chmod(kept, 0o600)
            self.kept_as = str(kept)
        except OSError:
            pass

    def _take_others(self):
        """Another window (of another computer) or the tray may have saved since this one read the file: what this one
        has not changed is taken from the file as it is now, so that saving one switch here does not undo what was
        done there (a protected program, a remembered lock)."""
        try:
            now = json.loads(_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(now, dict):
            return
        for k, v in now.items():
            if _fits(k, v) and self.get(k) == self._seen.get(k) and v != self.get(k):
                self[k] = v

    def save(self):
        """Write the file. True when it is written. When it cannot be (a full disk, a folder with no permission), it
        does not raise: most callers are switches, and the change stays for this window. The reason is in .unsaved,
        and on_unsaved is told once, until a save works again."""
        try:
            self._write()
        except OSError as e:
            first = self.unsaved is None
            self.unsaved = e.strerror or str(e)
            if first and self.on_unsaved is not None:
                try:
                    self.on_unsaved(self.unsaved)
                except Exception:  # noqa: BLE001 (telling it must never break the change that was being made)
                    pass
            return False
        self.unsaved = None
        return True

    def _write(self):
        p = _path()
        p.parent.mkdir(parents=True, exist_ok=True)
        self._take_others()
        # a temp name of its own: the window and the tray may save at the same moment
        fd, tmp = tempfile.mkstemp(prefix=".settings-", suffix=".tmp", dir=p.parent)
        try:
            text = json.dumps(self, indent=2, ensure_ascii=False)
            try:
                text.encode("utf-8")
            except UnicodeEncodeError:  # (a name with a byte that is no text: written with escapes, not lost)
                text = json.dumps(self, indent=2)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(text)
            os.chmod(tmp, 0o600)  # it names the other computers
            os.replace(tmp, p)
            self._seen = copy.deepcopy(dict(self))
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise


def temp_locks_here(settings):
    """The locks that Zypp Desk remembers (settings["temp_locks"]) on the computer this window looks after: the settings
    are the same ones when it looks after another computer, and a lock put there is not here."""
    from . import host
    here = (host.target() or {}).get("dest") or ""
    return [r for r in (settings or {}).get("temp_locks") or []
            if isinstance(r, dict) and (r.get("host") or "") == here]


def routine_here(settings):
    """The saved routine of the computer this window looks after: this computer's own ("routine"), or the one kept for
    the other computer; one that has none yet starts with the usual routine, which routine.effective() turns into
    Leap's on a Leap."""
    from . import host
    dest = (host.target() or {}).get("dest") or ""
    if not dest:
        return (settings or {}).get("routine") or ""
    there = (settings or {}).get("routines_there")
    text = there.get(dest) if isinstance(there, dict) else None
    if isinstance(text, str) and text.strip():
        return text
    return DEFAULT_ROUTINE if (settings or {}).get("routine") else ""  # (settings with no routine at all have none there)


def set_routine_here(settings, text):
    """Keep the routine of the computer this window looks after (see routine_here); save() is the caller's."""
    from . import host
    dest = (host.target() or {}).get("dest") or ""
    if not dest:
        settings["routine"] = text
        return
    there = settings.get("routines_there")
    there = dict(there) if isinstance(there, dict) else {}
    there[dest] = text
    settings["routines_there"] = there
