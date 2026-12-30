# SPDX-License-Identifier: GPL-3.0-or-later
"""Icons for packages and Flatpak apps.

- Packages: the AppStream catalogue the repositories publish (openSUSE keeps it in
  /var/cache/swcatalog: an XML per repository and the icons already cut to 64 and 128 px), and,
  for installed packages, the Icon= of the .desktop files they ship.
- Flatpak apps: their exported icon (the theme finds it by the app ID) or the Flathub catalogue.

Everything here only reads files; loading the catalogue happens once, in a thread.

The files are those of the computer the window looks after (host.py). When that is another computer, the window
still shows the icons here: the icon files it needs are copied to ~/.cache/zypp-desk/remote/<computer>/files (the
same path under that folder), many in one go, and a copy is made again only when the file changed (fetch). The
paths given to the window are those copies. The catalogues themselves come through ssh as they are read: they are
not kept here.
"""

import gzip
import os
import re
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from contextlib import contextmanager
from pathlib import Path

from . import host
from .backend import ENV_C

CATALOG_DIRS = (Path("/var/cache/swcatalog"), Path("/usr/share/swcatalog"), Path("/var/cache/app-info"))
# this computer's (flatpak_appstream_dirs() gives those of the computer the window looks after)
FLATPAK_APPSTREAM = (Path("/var/lib/flatpak/appstream"), Path.home() / ".local/share/flatpak/appstream")
# only pictures are copied from another computer (an Icon= could name any file of its user)
PICTURES = (".png", ".svg", ".svgz", ".xpm", ".jpg", ".jpeg", ".gif", ".ico", ".bmp", ".webp")
MAX_ICON = 8 * 1024 * 1024
FETCH_BUDGET = 4 * 1024 * 1024  # bytes asked for in one go (on the way, base64 and JSON make them a third bigger)


# ------------------------------------------------------------------ the computer the window looks after

_homes = {}  # another computer → its user's home folder


def user_home():
    """The home folder of the user on the computer the window looks after: this one's, or the other one's (asked
    once; call it in a worker thread). '' when the other one does not say."""
    if not host.is_remote():
        return str(Path.home())
    dest = host.target()["dest"]
    home = _homes.get(dest)
    if home is None:
        try:
            p = host.run(["printenv", "HOME"], capture_output=True, text=True, errors="replace", timeout=60)
        except (OSError, subprocess.SubprocessError):
            return ""
        home = p.stdout.strip()
        if p.returncode != 0 or not home.startswith("/"):
            return ""  # asked again next time
        _homes[dest] = home
    return home


def known_home():
    """user_home() without asking (for the window's own thread): '' when the other computer was not asked yet."""
    if not host.is_remote():
        return str(Path.home())
    return _homes.get(host.target()["dest"], "")


def flatpak_appstream_dirs(home=None):
    """Where Flatpak keeps the catalogues of its remotes, for the system's installation and the user's."""
    home = user_home() if home is None else home
    dirs = [Path("/var/lib/flatpak/appstream")]
    if home:
        dirs.append(Path(home) / ".local/share/flatpak/appstream")
    return tuple(dirs)


@contextmanager
def open_catalogue(path):
    """A catalogue file of the computer the window looks after, open to read as bytes (gunzipped when its name
    ends in .gz). From another computer it comes through ssh as it is read (cat): a catalogue can be 50 MB."""
    gz = str(path).endswith(".gz")
    if not host.is_remote():
        with (gzip.open if gz else open)(path, "rb") as fh:
            yield fh
        return
    p = host.Popen(["cat", "--", str(path)], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    try:
        if gz:
            with gzip.GzipFile(fileobj=p.stdout, mode="rb") as fh:
                yield fh
        else:
            yield p.stdout
    finally:
        p.stdout.close()
        if p.poll() is None:
            p.kill()
        p.wait()


def catalogue_files(xml_dir):
    """The AppStream files of a catalogue folder (.xml, .xml.gz), sorted; none when the folder is not there."""
    try:
        names = host.listdir(xml_dir)
    except (FileNotFoundError, NotADirectoryError):
        return []
    return [Path(xml_dir) / n for n in names if n.endswith((".xml", ".xml.gz"))]


class FileIndex:
    """Path(p).is_file() for many paths of the computer the window looks after. Here, the plain test; on another
    computer, one listing per folder (a catalogue asks about thousands of icons, all in a few folders), which also
    gives each file's size and time (stat_of, for fetch)."""

    def __init__(self):
        self.remote = host.is_remote()
        self._dirs = {}

    def _listing(self, folder):
        got = self._dirs.get(folder)
        if got is None:
            try:
                got = {e.name: (e.stat.st_size, e.stat.st_mtime) for e in host.entries(folder)
                       if e.is_file and e.stat is not None}
            except OSError:
                got = {}
            self._dirs[folder] = got
        return got

    def is_file(self, path):
        path = str(path)
        if not self.remote:
            return os.path.isfile(path)
        folder, name = os.path.split(path)
        return name in self._listing(folder)

    def stat_of(self, path):
        """(size, mtime) of a file a listing saw on another computer, or None."""
        if not self.remote:
            return None
        folder, name = os.path.split(str(path))
        return self._listing(folder).get(name)


def _mirror_root():
    t = host.target()
    base = os.environ.get("XDG_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache")
    name = re.sub(r"[^A-Za-z0-9@._-]+", "_", t["dest"] + (f"-{t['port']}" if t.get("port") else "")).lstrip(".")
    return os.path.join(base, "zypp-desk", "remote", name or "remote", "files")


def shown(path):
    """The file the window shows for a file of the computer it looks after: the file itself on this computer; for
    another one, its copy here (made by fetch(): until then it may not be there)."""
    if not host.is_remote():
        return str(path)
    return os.path.join(_mirror_root(), os.path.normpath("/" + str(path)).lstrip("/"))


def fetch(paths, known=None):
    """Copy these pictures of the other computer here: those not copied yet, and those whose size or time changed
    (known: {path: (size, mtime)} from a listing; without it, a copy that is there is kept). {path: copy} of those
    whose copy is here now; on this computer, {path: path}. A file that cannot be read is left out."""
    paths = list(dict.fromkeys(str(p) for p in paths))
    if not host.is_remote():
        return {p: p for p in paths}
    from .drivers import read_many
    known = known or {}
    out, todo = {}, []
    for p in paths:
        if not p.lower().endswith(PICTURES):
            continue
        copy, st = shown(p), known.get(p)
        try:
            mine = os.stat(copy)
            fresh = st is None or (mine.st_size == st[0] and int(mine.st_mtime) == int(st[1]))
        except OSError:
            fresh = False
        if fresh:
            out[p] = copy
        elif st is None or st[0] <= MAX_ICON:
            todo.append(p)
    group, size = [], 0
    for i, p in enumerate(todo):
        group.append(p)
        size += known[p][0] if p in known else 65536
        if size >= FETCH_BUDGET or i == len(todo) - 1:
            try:
                got = read_many(group)
            except OSError:
                got = {}
            for q, data in got.items():
                if q in group and data is not None and len(data) <= MAX_ICON and _keep_copy(shown(q), data, known.get(q)):
                    out[q] = shown(q)
            group, size = [], 0
    return out


def _keep_copy(copy, data, st):
    folder = os.path.dirname(copy)
    try:
        os.makedirs(folder, mode=0o700, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".part-", dir=folder)
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            os.replace(tmp, copy)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        if st is not None:
            os.utime(copy, (st[1], st[1]))
    except OSError:
        return False
    return True


def localize(catalog, files):
    """load_catalog() for the window: on another computer, each ('file', path) becomes ('file', its copy here),
    the files copied in a few goes (only new or changed ones). On this computer, the catalogue as it is."""
    if not host.is_remote():
        return catalog
    paths = {v[1] for v in catalog.values() if v and v[0] == "file"}
    copies = fetch(paths, {p: files.stat_of(p) for p in paths if files.stat_of(p)})
    return {k: ("file", copies.get(v[1], shown(v[1]))) if v and v[0] == "file" else v for k, v in catalog.items()}


# ------------------------------------------------------------------ the catalogue of the repositories

def load_catalog():
    """pkgname -> ('file', path) or ('theme', icon name)."""
    out = {}
    files = FileIndex()
    for base in CATALOG_DIRS:
        for f in catalogue_files(base / "xml"):
            try:
                _read_catalog_file(base, f, out, files)
            except (OSError, ET.ParseError, EOFError):
                continue
    return localize(out, files)


def _read_catalog_file(base, f, out, files=None):
    origin = None
    with open_catalogue(f) as fh:
        for event, el in ET.iterparse(fh, events=("start", "end")):
            if event == "start" and el.tag == "components":
                origin = el.get("origin")
                continue
            if event != "end" or el.tag != "component":
                continue
            pkg = el.findtext("pkgname")
            if pkg and pkg not in out:
                icon = _pick_icon(base, origin, el, files)
                if icon:
                    out[pkg] = icon
            el.clear()


def _pick_icon(base, origin, comp, files=None):
    """('file', path) or ('theme', name) of a component, or None. files: a FileIndex (one for many components)."""
    if files is None:
        files = FileIndex()
    cached = {}
    stock = None
    for ic in comp.findall("icon"):
        t = ic.get("type")
        if t == "cached" and ic.text:
            cached[ic.get("width") or "64"] = ic.text.strip()
        elif t == "stock" and ic.text:
            stock = ic.text.strip()
        elif t == "local" and ic.text and files.is_file(ic.text):
            return ("file", ic.text.strip())
    for size in ("64", "128", "48"):
        name = cached.get(size)
        if name and origin:
            p = base / "icons" / origin / f"{size}x{size}" / name
            if files.is_file(p):
                return ("file", str(p))
    return ("theme", stock) if stock else None


# ------------------------------------------------------------------ installed packages

def _theme_patterns(name, home=None):
    """Where _in_theme() looks for an icon name: three patterns of icon themes, and the pixmaps folder."""
    user = (os.path.expanduser(f"~/.local/share/icons/*/*/apps/{name}.*") if home is None
            else os.path.join(home, f".local/share/icons/*/*/apps/{name}.*") if home else "")
    themes = [f"/usr/share/icons/*/*/apps/{name}.*", f"/usr/share/icons/*/apps/*/{name}.*"] + ([user] if user else [])
    return themes, f"/usr/share/pixmaps/{name}.*"


def _in_theme(name):
    """The icon to use for this Icon= name: the name itself when an icon theme has it, the file when only
    /usr/share/pixmaps has it, or None. Files only: this runs in a worker thread, where Qt's icon loader must
    not be used."""
    import glob
    themes, pixmaps = _theme_patterns(name)
    for pattern in themes:
        if glob.glob(pattern):
            return name
    found = sorted(glob.glob(pixmaps))
    return found[0] if found else None


def _icon_line(text):
    for row in text.splitlines():
        if row.startswith("Icon="):
            return row[5:].strip()
    return None


def _desktop_icon(path):
    try:
        return _icon_line(Path(path).read_text(encoding="utf-8", errors="replace"))
    except OSError:
        pass
    return None


class _Here:
    """What desktop_icons() asks about the files of this computer: each question as it comes."""

    def is_file(self, path):
        return Path(path).is_file()

    def desktop_icon(self, path):
        return _desktop_icon(path)

    def in_theme(self, name):
        return _in_theme(name)

    def shown(self, icons):
        return icons


class _There:
    """The same questions about another computer, answered from what was read there in a few goes: the .desktop
    files that may matter, whether the extra ones are there, and the icon themes for every Icon= name. The files it
    finds are copied here (shown)."""

    def __init__(self, names, files):
        from .drivers import fs_many, read_many
        extras = [e for n in names for e in _extra_desktops(n)]
        try:
            self.files = {p for p, ok in zip(extras, fs_many("isfile", extras)) if ok}
        except OSError:
            self.files = set()
        desktops = {f for paths in files.values() for f in paths if "/applications/" in f and f.endswith(".desktop")}
        desktops |= self.files
        try:
            got = read_many(sorted(desktops))
        except OSError:
            got = {}
        self.icons = {p: _icon_line(data.decode("utf-8", "replace").replace("\r\n", "\n").replace("\r", "\n"))
                      for p, data in got.items() if data is not None}
        wanted = sorted({ic for ic in self.icons.values() if ic and not ic.startswith("/")})
        home = user_home()
        plans = {n: _theme_patterns(n, home) for n in wanted}
        patterns = [p for themes, pixmaps in plans.values() for p in (*themes, pixmaps)]
        try:
            hits = dict(zip(patterns, fs_many("glob", patterns)))
        except OSError:
            hits = {}
        self.themes = {}
        for n, (themes, pixmaps) in plans.items():
            if any(hits.get(p) for p in themes):
                self.themes[n] = n
            else:
                found = sorted(hits.get(pixmaps) or [])
                self.themes[n] = found[0] if found else None

    def is_file(self, path):
        return path in self.files

    def desktop_icon(self, path):
        return self.icons.get(path)

    def in_theme(self, name):
        return self.themes.get(name)

    def shown(self, icons):
        files = [v for v in icons.values() if v.startswith("/")]
        copies = fetch(files)
        return {k: copies.get(v, shown(v)) if v.startswith("/") else v for k, v in icons.items()}


def _extra_desktops(name):
    return (f"/usr/share/applications/{name}.desktop", f"/usr/local/share/applications/{name}.desktop")


def desktop_icons(names):
    """The icon of each of these installed packages: name -> an icon name of the theme or the path of a file.

    First the Icon= of a .desktop file the package ships (in any …/applications folder: programs from the web often
    use /usr/local/share), or one named after the package that its scripts wrote (someapp.desktop); when the icon
    name is not in the theme, a file of the package with that name; and for a package with no .desktop file at
    all, an icon file named after it (such as /opt/someapp/lib/SomeApp.png). Without these, many RPMs downloaded
    from the web showed no icon. On another computer the files are read there in a few goes, and the pictures
    found are copied here."""
    if not names:
        return {}
    p = host.run(["rpm", "-q", "--qf", "[%{=NAME}\t%{FILENAMES}\n]", *names], capture_output=True, text=True, errors="replace",
                 env=ENV_C)
    files = {}
    for line in p.stdout.splitlines():
        name, _, path = line.partition("\t")
        if path:
            files.setdefault(name, []).append(path)
    look = _There(names, files) if host.is_remote() else _Here()
    out = {}
    for name in names:
        paths = files.get(name, [])
        desktops = [f for f in paths if "/applications/" in f and f.endswith(".desktop")]
        for extra in _extra_desktops(name):
            if extra not in desktops and look.is_file(extra):
                desktops.append(extra)
        images = [f for f in paths if f.lower().endswith((".svg", ".png", ".xpm")) and "/doc/" not in f]
        found = None
        for d in desktops:
            ic = look.desktop_icon(d)
            if not ic:
                continue
            usable = ic if ic.startswith("/") else look.in_theme(ic)
            if usable:
                found = usable
                break
            # a name the theme does not know: a file of the package with that name
            match = [f for f in images if Path(f).stem.lower() == ic.lower()]
            if match:
                found = sorted(match, key=lambda f: (not f.endswith(".svg"), len(f)))[0]
                break
        if not found:
            match = [f for f in images if Path(f).stem.lower() == name.lower()
                     or Path(f).stem.lower().replace("-", "") == name.lower().replace("-", "")]
            if match:
                found = sorted(match, key=lambda f: (not f.endswith(".svg"), "/hicolor/" not in f, len(f)))[0]
        if found:
            out[name] = found
    return look.shown(out)


# ------------------------------------------------------------------ Flatpak apps

FLATPAK_ICON = "*/*/active/icons/64x64"


def flatpak_icon_file(app_id):
    """The Flathub catalogue icon of an app that may not be installed. The window asks it in its own thread: for
    another computer, only the copies here are looked at (fetch_flatpak_icons makes them, in a worker thread)."""
    if not host.is_remote():
        for base in FLATPAK_APPSTREAM:
            for p in base.glob(f"*/*/active/icons/64x64/{app_id}.png"):
                return str(p)
        return None
    for base in flatpak_appstream_dirs(known_home()):
        for p in Path(shown(base)).glob(f"*/*/active/icons/64x64/{app_id}.png"):
            return str(p)
    return None


def fetch_flatpak_icons(app_ids=None):
    """On another computer, copy here the Flathub catalogue icons of these apps (None: of every app), so that
    flatpak_icon_file finds them. Two or three questions, and the icons not copied yet. Nothing on this computer."""
    if not host.is_remote():
        return {}
    import glob
    wanted = None if app_ids is None else {f"{a}.png" for a in app_ids}
    files = FileIndex()
    paths = []
    for base in flatpak_appstream_dirs():
        try:
            folders = host.glob(os.path.join(glob.escape(str(base)), FLATPAK_ICON))
        except OSError:
            continue
        for folder in folders:
            listing = files._listing(folder)
            paths += [os.path.join(folder, n) for n in listing if wanted is None or n in wanted]
    return fetch(paths, {p: files.stat_of(p) for p in paths})
