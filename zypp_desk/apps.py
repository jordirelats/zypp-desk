# SPDX-License-Identifier: GPL-3.0-or-later
"""Applications: the programs installed on the computer and where each one comes from, and the
catalogues of programs to discover by theme.

Everything here only reads (files, rpm, zypper and flatpak queries) and is meant to run in a thread.

- Installed RPM applications are the visible .desktop files in /usr/share/applications; rpm says
  which package owns each one, and 'zypper search --installed-only --details' which repository the
  installed version belongs to. A package from a local folder repository (plaindir, dir:) or from
  no repository at all came from a file downloaded from the web.
- Installed Flatpak apps come from 'flatpak list'.
- The catalogues are the AppStream files that openSUSE keeps for its repositories
  (/var/cache/swcatalog) and that Flatpak keeps for each remote (Flathub).

All of it is read on the computer the window looks after (host.py): its menu, its rpm, its catalogues, and the home
folder of the user the window logs in as there. The icons are shown here: appicons copies the picture files.
"""

import configparser
import fnmatch
import os
import re
import shlex
import xml.etree.ElementTree as ET
from pathlib import Path

from . import appicons, backend, flatpak, host, websources
from .i18n import user_lang

# this computer's (desktop_dirs() gives those of the computer the window looks after)
DESKTOP_DIRS = (Path.home() / ".local/share/applications", Path("/usr/local/share/applications"),
                Path("/usr/share/applications"))
# web apps made by a browser ("install this site"): they belong to the browser package, they are not programs
WEB_APP_RE = re.compile(r"--app-id=|--app=|--profile-directory=")
XML_LANG = "{http://www.w3.org/XML/1998/namespace}lang"
MAIN_CATEGORIES = ("AudioVideo", "Development", "Education", "Game", "Graphics", "Network", "Office", "Science",
                   "Settings", "System", "Utility")
# Categories that only say which toolkit or desktop an app uses: not a theme.
# the desktops the menu shows entries for (KDE on Plasma; GNOME, XFCE… elsewhere)
CURRENT_DESKTOPS = {d for d in os.environ.get("XDG_CURRENT_DESKTOP", "KDE").split(":") if d} or {"KDE"}
FLATPAK_ARCHES = {"aarch64": "aarch64", "arm64": "aarch64", "i686": "i386", "i386": "i386"}
FLATPAK_ARCH = FLATPAK_ARCHES.get(os.uname().machine, os.uname().machine)  # this computer's: see flatpak_arch()
NOT_THEMES = {"Qt", "KDE", "GTK", "GNOME", "XFCE", "LXQt", "Java", "Motif", "ConsoleOnly", "Application",
              "X-SuSE-Core-Office", "Core"}
# this computer's (appicons.flatpak_appstream_dirs() gives those of the computer the window looks after)
FLATPAK_APPSTREAM_DIRS = (Path("/var/lib/flatpak/appstream"), Path.home() / ".local/share/flatpak/appstream")
_UNREAD = object()


def flatpak_arch():
    """Flatpak's name for the processor of the computer the window looks after."""
    m = host.machine()
    return FLATPAK_ARCHES.get(m, m)


def desktop_dirs():
    """The folders of the menu's .desktop files on the computer the window looks after, the user's own first."""
    home = appicons.user_home()
    user = [Path(home) / ".local/share/applications"] if home else []
    return tuple(user + [Path("/usr/local/share/applications"), Path("/usr/share/applications")])


def desktop_files():
    """{file name: Path} of the menu's .desktop files, the first folder winning (the user's copy hides the system
    one, as in the menu)."""
    by_name = {}
    for d in desktop_dirs():
        try:
            names = host.listdir(d)
        except (FileNotFoundError, NotADirectoryError, PermissionError):
            continue
        for n in names:  # (as Path.glob("*.desktop"): hidden names too)
            if fnmatch.fnmatchcase(n, "*.desktop"):
                by_name.setdefault(n, d / n)
    return by_name


def read_desktop_files(paths):
    """{str(path): bytes, or None when it cannot be read} of these files, in one go (a few questions on another
    computer)."""
    from .drivers import read_many
    return read_many([str(p) for p in paths])


def lang_keys():
    """'ca_ES.UTF-8' → ['ca_ES', 'ca'], the keys to look for in .desktop and AppStream files."""
    lang = user_lang().split(".")[0].split("@")[0]
    if lang in ("C", "POSIX", ""):
        return []
    keys = [lang]
    if "_" in lang:
        keys.append(lang.split("_")[0])
    return keys


# ------------------------------------------------------------------ installed applications

def _desktop_entry(path, langs, data=_UNREAD):
    """The visible entry of a .desktop file, or None. data: its bytes when they were read before (None: it could
    not be read)."""
    cp = configparser.RawConfigParser(strict=False, interpolation=None)
    cp.optionxform = str  # keep Name[ca] as it is
    if data is _UNREAD:
        try:
            data = host.read_bytes(path)
        except OSError:
            data = None  # (cp.read leaves out a file it cannot open)
    try:
        if data is not None:
            cp.read_string(data.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n"), source=str(path))
    except (configparser.Error, UnicodeDecodeError):
        return None
    if not cp.has_section("Desktop Entry"):
        return None
    e = cp["Desktop Entry"]
    if e.get("Type", "") != "Application" or not e.get("Exec"):
        return None
    if e.get("NoDisplay", "").lower() == "true" or e.get("Hidden", "").lower() == "true":
        return None
    only = [x for x in e.get("OnlyShowIn", "").split(";") if x]
    if only and not CURRENT_DESKTOPS & set(only):
        return None
    if CURRENT_DESKTOPS & set(e.get("NotShowIn", "").split(";")):
        return None

    def loc(key):
        for lg in langs:
            v = e.get(f"{key}[{lg}]")
            if v:
                return v
        return e.get(key, "")

    # what the search looks at besides the name: what kind of program it is and its search words, in the user's
    # language and as written
    words = [loc("GenericName"), e.get("GenericName", "")]
    words += [k for v in (loc("Keywords"), e.get("Keywords", "")) for k in v.split(";")]
    return {"name": loc("Name"), "summary": loc("Comment") or loc("GenericName"), "icon": e.get("Icon", ""),
            "categories": [c for c in e.get("Categories", "").split(";") if c], "desktop": path.name,
            "exec": e.get("Exec", ""), "keywords": list(dict.fromkeys(k.strip() for k in words if k.strip()))}


def _exec_program(exec_line):
    """The program a .desktop file starts, as written (a path, or a name looked for in PATH), or None."""
    try:
        words = shlex.split(exec_line)
    except ValueError:
        return None
    while words and (words[0] == "env" or "=" in words[0]):
        words.pop(0)
    if not words:
        return None
    try:
        return words[0] if words[0].startswith("/") else host.which(words[0])
    except OSError:
        return None


def _exec_path(exec_line):
    """The program a .desktop file starts, as written and with links resolved."""
    return _exec_paths({None: exec_line}).get(None)


def _exec_paths(lines):
    """{key: (program, program with links resolved)} for {key: Exec line}: the links resolved in one go."""
    from .drivers import fs_many
    progs = {k: p for k, p in ((k, _exec_program(line)) for k, line in lines.items()) if p}
    try:
        real = fs_many("realpath", list(progs.values()))
    except OSError:
        return {}
    return {k: (p, r) for (k, p), r in zip(progs.items(), real)}


def _owners(files):
    """.desktop file → (package, version-release): two rpm calls that cannot get out of step."""
    if not files:
        return {}
    p = host.run(["rpm", "-qf", "--qf", "%{NAME}\n", *map(str, files)], capture_output=True, text=True, errors="replace",
                 env=backend.ENV_C)
    # one name per line; "file … is not owned by any package" lines have spaces
    names = sorted({n.strip() for n in p.stdout.splitlines() if n.strip() and " " not in n.strip()})
    if not names:
        return {}
    p = host.run(["rpm", "-q", "--qf", "[%{=NAME}\t%{=VERSION}-%{=RELEASE}\t%{FILENAMES}\n]", *names],
                 capture_output=True, text=True, errors="replace", env=backend.ENV_C)
    wanted = {str(f) for f in files}
    out = {}
    for line in p.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) == 3 and parts[2] in wanted:
            out.setdefault(parts[2], (parts[0], parts[1]))
    return out


def _installed_repos(repo_names):
    """Installed package name → name of the repository its installed version belongs to.

    A package whose installed version no repository carries any more shows as "(System Packages)": on
    Tumbleweed that happens to every package between refreshing a new snapshot and running dup. Those
    take the repository that carries another version of them, if there is one.

    One 'zypper search --details' of every package (a few seconds), matched here: asking zypper about the
    packages without a repository by name took minutes."""
    root, _code = backend.xml(["search", "--details", "-t", "package"])
    out, elsewhere = {}, {}
    for s in root.iter("solvable"):
        name, repo = s.get("name"), s.get("repository", "")
        if s.get("status") == "installed":
            out.setdefault(name, repo)
        elif repo in repo_names:
            elsewhere.setdefault(name, repo)
    for name, repo in out.items():
        if repo not in repo_names and name in elsewhere:
            out[name] = elsewhere[name]
    return out


def installed():
    """Every installed application, RPM and Flatpak, with where it comes from.

    Returns a list of dicts: id, kind ('rpm'|'flatpak'), name, summary, icon (theme name or path),
    package (rpm name or Flatpak app ID), version, origin ('repo'|'flatpak'|'web'), origin_name
    (repository name, remote, or the web source), repo_alias, repo_url, installation, categories.
    """
    langs = lang_keys()
    by_name = desktop_files()  # the first folder wins: the user's copy hides the system one, as in the menu
    data = read_desktop_files(by_name.values())
    entries = {}
    for f in by_name.values():
        e = _desktop_entry(f, langs, data.get(str(f)))
        if e and not WEB_APP_RE.search(e["exec"]):
            entries[str(f)] = e
    owners = _owners(list(entries))
    # .desktop files copied by an install script (programs from the web) belong to no package: ask for the program
    execs = _exec_paths({path: e["exec"] for path, e in entries.items() if path not in owners})
    prog_owners = _owners(sorted({p for pair in execs.values() for p in pair}))
    for path, pair in execs.items():
        owner = prog_owners.get(pair[0]) or prog_owners.get(pair[1])
        if owner:
            owners[path] = owner
    repos = {r["name"]: r for r in backend.repos()}
    pkg_repo = _installed_repos(set(repos))
    followed = {s["package"]: s for s in websources.load()}
    out = []
    for path, e in entries.items():
        if path not in owners:
            continue  # a .desktop file no package owns (made by hand, an AppImage…)
        pkg, ver = owners[path]
        repo_name = pkg_repo.get(pkg, "")
        r = repos.get(repo_name)
        src = None
        if r is None or r["type"] == "plaindir" or r["url"].startswith("dir:"):
            origin = "web"
            src = followed.get(pkg)
            origin_name = websources.origin_text(src) if src and src.get("type", "github") != "manual" else ""
        else:
            origin, origin_name = "repo", r["name"]
        out.append(dict(id=e["desktop"], kind="rpm", name=e["name"] or pkg, summary=e["summary"], icon=e["icon"],
                        package=pkg, version=ver, origin=origin, origin_name=origin_name,
                        repo_alias=r["alias"] if r else "", repo_url=r["url"] if r else "", installation="",
                        categories=e["categories"], keywords=e["keywords"],
                        web_kind=src.get("type", "github") if src else "", web_note=src.get("note", "") if src else ""))
    if flatpak.available():
        for a in flatpak.installed():
            out.append(dict(id=a["application"], kind="flatpak", name=a["name"] or a["application"], summary="",
                            icon=a["application"], package=a["application"], version=a["version"],
                            origin="flatpak", origin_name=a["origin"], repo_alias="",
                            installation=a["installation"], categories=[], keywords=[], web_kind="",
                            web_note=""))
        _flatpak_summaries([a for a in out if a["kind"] == "flatpak"], langs)
        if host.is_remote():  # their catalogue icons, copied here for the window (appicons.flatpak_icon_file)
            try:
                appicons.fetch_flatpak_icons([a["package"] for a in out if a["kind"] == "flatpak"])
            except Exception:  # an icon is never worth a failure
                pass
    out.sort(key=lambda a: a["name"].lower())
    return out


def _flatpak_summaries(apps, langs):
    """Name and summary of installed Flatpak apps from the remote's catalogue, in the user's language."""
    if not apps:
        return
    want = {a["package"]: a for a in apps}
    for remote, path, _icons in _flatpak_catalogues():
        try:
            for comp in _components(path):
                app_id = _flatpak_id(comp)
                a = want.get(app_id)
                if a and not a["summary"]:
                    a["summary"] = _loc_text(comp, "summary", langs)
                    a["name"] = _loc_text(comp, "name", langs) or a["name"]
                    a["categories"] = [c.text for c in comp.findall("categories/category") if c.text]
                    a["keywords"] = _keywords(comp, langs)
        except (OSError, ET.ParseError, EOFError):
            continue


def updates():
    """What can be updated: {'rpm': {name: new edition}, 'flatpak': {app ID: version}}."""
    rpm = {}
    try:
        rpm = {u["name"]: u["edition"] for u in backend.list_updates()}
    except Exception:  # noqa: BLE001 (no repository is on, or zypper did not answer: Flatpak still counts)
        pass
    fp = {}
    try:
        if flatpak.available():
            fp = {u["application"]: u["version"] for u in flatpak.updates()}
    except Exception:  # noqa: BLE001 (Flatpak that does not answer: the packages still count)
        pass
    return {"rpm": rpm, "flatpak": fp}


def web_updates():
    """Programs from the web with a newer version where Web sources looks: {package: version}."""
    out = {}
    for src in websources.load():
        if src.get("type", "github") == "manual":
            continue
        try:
            found = websources.check(src)
        except Exception:  # a site that does not answer only means no news here; Web sources shows the error
            continue
        if found.get("newer") and found.get("version"):
            out[src["package"]] = found["version"]
    return out


# ------------------------------------------------------------------ catalogues (discover by theme)

def _components(path):
    """AppStream components of a catalogue file, one by one, cleared after use."""
    with appicons.open_catalogue(path) as fh:
        origin = None
        for event, el in ET.iterparse(fh, events=("start", "end")):
            if event == "start":
                if el.tag == "components":
                    origin = el.get("origin")
                continue
            if el.tag == "component":
                el.set("_origin", origin or "")
                yield el
                el.clear()


def _loc_text(comp, tag, langs):
    default = ""
    found = {}
    for el in comp.findall(tag):
        lg = el.get(XML_LANG)
        if lg is None:
            default = (el.text or "").strip()
        else:
            found[lg] = (el.text or "").strip()
    for lg in langs:
        if found.get(lg):
            return found[lg]
    return default


def _keywords(comp, langs):
    """The search words of a component (<keywords>), as written and in the user's language: the language is on
    <keywords> or on each <keyword>, depending on who made the catalogue."""
    out = []
    for group in comp.findall("keywords"):
        glang = group.get(XML_LANG)
        for k in group.findall("keyword"):
            lg = k.get(XML_LANG) or glang
            if (lg is None or lg in langs) and k.text and k.text.strip():
                out.append(k.text.strip())
    return list(dict.fromkeys(out))


def _strip_desktop(cid):
    """An AppStream id without the ".desktop" older catalogues put at its end: 'org.kde.kdenlive.desktop' →
    'org.kde.kdenlive'."""
    cid = (cid or "").strip()
    return cid[:-8] if cid.endswith(".desktop") else cid


def _release(comp):
    """The version of the first <release> of a component in a catalogue (the newest one), or ''."""
    r = comp.find("releases/release")
    return (r.get("version") or "").strip() if r is not None else ""


def _flatpak_id(comp):
    b = comp.find("bundle[@type='flatpak']")
    if b is not None and b.text and b.text.startswith("app/"):
        return b.text.split("/")[1]
    return _strip_desktop(comp.findtext("id"))


def remote_installations():
    """{remote: ['system', 'user'] or one of them}: the installations each Flatpak remote belongs to, the system's
    first. An app can only be installed where its remote is: Flathub added for the user alone is not seen by the
    system installation. {} when flatpak does not say."""
    out = {}
    try:
        for r in flatpak.remotes():
            if r.get("name") and r["installation"] not in out.setdefault(r["name"], []):
                out[r["name"]].append(r["installation"])
    except Exception:  # noqa: BLE001 (no flatpak, or it does not answer: the folder of the catalogue says it)
        pass
    return {name: sorted(insts) for name, insts in out.items()}  # ("system" before "user")


def install_where(entry):
    """'system' or 'user': where a Flatpak app of the catalogue is installed when nothing else is chosen (the system,
    unless its remote is only the user's)."""
    return next(iter(entry.get("installations") or ()), "system")


_catalogue_of = {}  # remote → 'system' or 'user': the installation whose folder has its catalogue


def _flatpak_catalogues():
    """(remote, catalogue file, icons folder) for every Flatpak remote with a catalogue on disk. It keeps in
    _catalogue_of the installation whose folder has each one."""
    from .drivers import fs_many
    seen = set()
    arch = flatpak_arch()
    for n, base in enumerate(appicons.flatpak_appstream_dirs()):  # (the system's first, then the user's)
        try:
            remotes = host.listdir(base)
        except (FileNotFoundError, NotADirectoryError):
            continue
        cands = [(name, base / name / arch / "active") for name in remotes]
        files = [active / f for _name, active in cands for f in ("appstream.xml.gz", "appstream.xml")]
        isfile = dict(zip(files, fs_many("isfile", files)))  # (one question for all of them)
        for name, active in cands:
            for f in ("appstream.xml.gz", "appstream.xml"):
                if isfile[active / f] and name not in seen:
                    seen.add(name)
                    _catalogue_of[name] = "user" if n else "system"
                    yield name, active / f, active / "icons"
                    break


def _flatpak_icon(comp, icons_dir, files=None):
    if files is None:
        files = appicons.FileIndex()
    for ic in comp.findall("icon"):
        if ic.get("type") == "cached" and ic.text:
            for size in ("64x64", "128x128"):
                p = icons_dir / size / ic.text.strip()
                if files.is_file(p):
                    return str(p)
    return ""


def pair_sources(entries):
    """One row for a program that is both in the openSUSE repositories and on a Flatpak remote (OBS Studio in
    repo-oss and on Flathub): the openSUSE entry keeps its place and the Flatpak ones go into its "alts". They are
    the same program when they have the same AppStream id (without the ".desktop" at its end), never only the same
    name. The row gets the themes of both (it shows under either), and the Flatpak summary when openSUSE has none.
    Returns the list without the Flatpak entries that went into a row."""
    by_id = {}
    for a in entries:
        if a["kind"] == "rpm" and a.get("appstream"):
            by_id.setdefault(a["appstream"], a)
    out = []
    for a in entries:
        rpm = by_id.get(a.get("appstream") or "") if a["kind"] == "flatpak" else None
        if rpm is None:
            out.append(a)
            continue
        rpm.setdefault("alts", []).append(a)
        rpm["categories"] = list(dict.fromkeys(rpm["categories"] + a["categories"]))
        if not rpm["summary"]:
            rpm["summary"] = a["summary"]
    return out


def catalogue():
    """Programs to discover: openSUSE repositories and Flatpak remotes.

    Returns a list of dicts: id, kind ('rpm'|'flatpak'), name, summary, icon (path or theme name),
    package (rpm name or app ID), remote, categories, keywords (its search words, as written and in the user's
    language), origin_name, appstream (the AppStream id without ".desktop", '' when the catalogue gives none), release
    (the version of its first <release>, or ''), and for a Flatpak app installations (the ones its remote belongs
    to: 'system', 'user' or both; see install_where()). A program in both
    places is one openSUSE entry with "alts": its Flatpak entries (pair_sources). Each catalogue is read once.
    """
    langs = lang_keys()
    out = []
    seen_rpm = set()
    files = appicons.FileIndex()  # (on another computer: one listing per folder of icons)
    pictures = set()  # the icons that are files (theme names stay as they are)
    for base in appicons.CATALOG_DIRS:
        for f in appicons.catalogue_files(base / "xml"):
            try:
                for comp in _components(f):
                    if comp.get("type") not in ("desktop", "desktop-application"):
                        continue
                    pkg = comp.findtext("pkgname")
                    if not pkg or pkg in seen_rpm:
                        continue
                    seen_rpm.add(pkg)
                    ic = appicons._pick_icon(base, comp.get("_origin"), comp, files)
                    if ic and ic[0] == "file":
                        pictures.add(ic[1])
                    out.append(dict(id=comp.findtext("id") or pkg, kind="rpm", name=_loc_text(comp, "name", langs) or pkg,
                                    summary=_loc_text(comp, "summary", langs),
                                    icon=ic[1] if ic else "", package=pkg, remote="",
                                    categories=[c.text for c in comp.findall("categories/category") if c.text],
                                    keywords=_keywords(comp, langs),
                                    origin_name="openSUSE", appstream=_strip_desktop(comp.findtext("id")),
                                    release=_release(comp)))
            except (OSError, ET.ParseError, EOFError):
                continue
    folder_of, known = _catalogue_of, None
    for remote, f, icons_dir in _flatpak_catalogues():
        seen = set()
        if known is None:
            known = remote_installations()
        installations = known.get(remote) or [folder_of.get(remote) or "system"]
        try:
            for comp in _components(f):
                if comp.get("type") not in ("desktop", "desktop-application"):
                    continue
                app_id = _flatpak_id(comp)
                if not app_id or app_id in seen:
                    continue
                seen.add(app_id)
                icon = _flatpak_icon(comp, icons_dir, files)
                if icon:
                    pictures.add(icon)
                out.append(dict(id=app_id, kind="flatpak", name=_loc_text(comp, "name", langs) or app_id,
                                summary=_loc_text(comp, "summary", langs), icon=icon,
                                package=app_id, remote=remote,
                                categories=[c.text for c in comp.findall("categories/category") if c.text],
                                keywords=_keywords(comp, langs), installations=installations,
                                origin_name=remote.capitalize() if remote == "flathub" else remote,
                                appstream=_strip_desktop(comp.findtext("id")) or app_id, release=_release(comp)))
        except (OSError, ET.ParseError, EOFError):
            continue
    if host.is_remote() and pictures:  # the pictures are copied here, where the window shows them
        copies = appicons.fetch(pictures, {p: files.stat_of(p) for p in pictures if files.stat_of(p)})
        for a in out:
            if a["icon"] in pictures:
                a["icon"] = copies.get(a["icon"]) or appicons.shown(a["icon"])
    out = pair_sources(out)  # (after the copies: the Flatpak entries of a row have theirs too)
    out.sort(key=lambda a: (a["name"].lower(), a["kind"] != "rpm"))
    return out


def installed_names():
    """Installed RPM package names and installed Flatpak app IDs, to mark the catalogue."""
    p = host.run(["rpm", "-qa", "--qf", "%{NAME}\n"], capture_output=True, text=True, errors="replace", env=backend.ENV_C)
    rpms = set(p.stdout.split())
    fps = {a["application"] for a in flatpak.installed()} if flatpak.available() else set()
    return rpms, fps


def main_categories(app):
    return [c for c in app["categories"] if c in MAIN_CATEGORIES]


def sub_categories(app):
    return [c for c in app["categories"] if c not in MAIN_CATEGORIES and c not in NOT_THEMES
            and not c.startswith("X-")]
