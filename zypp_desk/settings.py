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
    # the folder where "Download…" of a package card last saved a file
    "download_folder": "",
    # before a download (the routine, "Update in parts", Apply), test the mirrors of the openSUSE repositories and
    # leave aside, for that download, the slow ones and the ones without today's files (mirrors.py)
    "test_mirrors": True,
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
