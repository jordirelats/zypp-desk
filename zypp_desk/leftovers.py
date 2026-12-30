# SPDX-License-Identifier: GPL-3.0-or-later
"""What Flatpak apps that are gone have left in the home folder: ~/.var/app/<ID>, the data of an app that is not installed
any more. It is the person's data, so nothing is deleted: what you choose goes to the trash, as you.

Only this computer, and only when flatpak itself says what is installed: an answer that did not come is never read as
"nothing is installed"."""

import os

from . import flatpak, host
from .txqueue import FLATPAK_ID_RE

OF_FLATPAK = ("cache", "config", "data")  # what flatpak makes there when an app starts
WORTH = 5 * 1024 * 1024  # bytes: less than this is not worth a word


def folder():
    return os.path.join(os.path.expanduser("~"), ".var", "app")


def installed_ids():
    """The IDs of every app and runtime (a runtime run by hand has a folder too), of every installation. Raises
    flatpak.FlatpakError when flatpak does not answer."""
    out = set()
    for kind in ("--app", "--runtime"):
        out |= {r["application"] for r in flatpak._table(["list", kind], ["application"], check=True)}
    return out


def size_of(path):
    """The bytes the files of a folder take on the disk; links are not followed."""
    total, todo = 0, [path]
    while todo:
        try:
            with os.scandir(todo.pop()) as it:
                for e in it:
                    try:
                        st = e.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    total += st.st_blocks * 512
                    if e.is_dir(follow_symlinks=False):
                        todo.append(e.path)
        except OSError:
            continue
    return total


def _mine(app_id, base):
    """The folder of an ID, when it is a folder of its own in base (never a link, never anything outside it) that flatpak
    made. Other programs make some too, for browsers that were never there: a password manager, or the desktop, leaves in
    each what the browser needs to talk to it. Those are theirs, and in use."""
    path = os.path.join(base, app_id)
    if not FLATPAK_ID_RE.fullmatch(app_id) or os.path.islink(path) or not os.path.isdir(path):
        return None
    return path if all(os.path.isdir(os.path.join(path, d)) for d in OF_FLATPAK) else None


def find(base=None):
    """[dict(id, path, bytes)] of the apps that are gone, the biggest first."""
    if host.is_remote() or not flatpak.available():
        return []
    base = base or folder()
    try:
        names = os.listdir(base)
    except OSError:
        return []
    if not names:
        return []
    here = installed_ids()
    out = [dict(id=n, path=p, bytes=size_of(p)) for n in names if n not in here for p in [_mine(n, base)] if p]
    return sorted(out, key=lambda d: (-d["bytes"], d["id"]))


def to_trash(ids, mover, base=None):
    """Move the folders of these IDs to the trash, each one looked at again just before (installed meanwhile, or not
    a folder any more: it stays). (moved IDs, [(ID, why)])."""
    base = base or folder()
    here = installed_ids()
    moved, failed = [], []
    for app_id in ids:
        path = _mine(app_id, base)
        if app_id in here or path is None:
            failed.append((app_id, ""))
            continue
        why = mover(path)
        if why:
            failed.append((app_id, why))
        else:
            moved.append(app_id)
    return moved, failed
